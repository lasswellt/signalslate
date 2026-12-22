"""
Tests for pipeline.jobs.company.refresh against the per-test database, with a fake fetch_fn standing
in for Wikidata, the YC directory and Hacker News, and for its place in the scheduled jobs run.
"""
import json
import logging
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from api import scheduler
from pipeline import db, health
from pipeline.db import (
    JobBoard, JobCompany, JobCompanyFact, JobCompanyNews, JobPosting, JobsProfile,
)
from pipeline.jobs.company.facts import apply_profile, set_fact
from pipeline.jobs.company.refresh import refresh_profiles

NOW = datetime(2026, 3, 10, 6, 0)
FAILED = (None, "error", "HTTP 502")


class FakeWeb:
    """Answers each source's requests; every value is a (data, status, error) or an exception."""

    def __init__(self):
        self.calls = []
        self.yc = ([{"name": "Unrelated", "website": "https://unrelated.example"}], "ok", None)
        self.hn = {}  # host -> answer
        self.sites = {}  # host -> qid, or an answer
        self.names = {}  # company name -> qid, or an answer
        self.entities = {}  # qid -> entity, or an answer

    def _reply(self, answer):
        if isinstance(answer, Exception):
            raise answer
        return answer

    def __call__(self, url, params=None):
        params = params or {}
        if "yc-oss" in url:
            self.calls.append(("yc", None))
            return self._reply(self.yc)
        if "algolia" in url:
            self.calls.append(("hn", params["query"]))
            return self._reply(self.hn.get(params["query"], ({"hits": []}, "ok", None)))
        if "sparql" in url:
            self.calls.append(("site", params["query"]))
            found = next((v for host, v in self.sites.items() if f"//{host}>" in params["query"]), None)
            if found is not None and not isinstance(found, str):
                return self._reply(found)
            rows = [{"item": {"value": f"http://www.wikidata.org/entity/{found}"}}] if found else []
            return {"results": {"bindings": rows}}, "ok", None
        if params["action"] == "wbsearchentities":
            self.calls.append(("name", params["search"]))
            found = self.names.get(params["search"])
            if found is not None and not isinstance(found, str):
                return self._reply(found)
            hits = [{"id": found, "label": params["search"], "description": "software company"}]
            return {"search": hits if found else []}, "ok", None
        self.calls.append(("entity", params["ids"]))
        found = self.entities[params["ids"]]
        if not isinstance(found, dict):
            return self._reply(found)
        return {"entities": {params["ids"]: found}}, "ok", None

    def kinds(self):
        return [kind for kind, _ in self.calls]


@pytest.fixture
def web():
    return FakeWeb()


@pytest.fixture
def session():
    with db.get_session() as open_session:
        yield open_session


def _entity(description, website=None):
    claims = {}
    if website:
        claims["P856"] = [{"rank": "normal", "mainsnak": {"datavalue": {"value": website}}}]
    return {"descriptions": {"en": {"value": description}}, "claims": claims}


def _story(url):
    return {"title": "Story", "url": url, "created_at": "2026-03-01T00:00:00Z", "points": 9, "objectID": "1"}


def _add(session, name, **values):
    values.setdefault("source", "watchlist")
    company = JobCompany(name=name, **values)
    session.add(company)
    session.commit()
    return company


def _add_fact(session, company, field, value, source):
    set_fact(session, company.id, field, value, source)
    apply_profile(session, company)
    session.commit()


def _facts(session, company, source):
    rows = session.exec(
        select(JobCompanyFact).where(
            JobCompanyFact.company_id == company.id, JobCompanyFact.source == source
        )
    )
    return {row.field: json.loads(row.value) for row in rows}


def _run(session, web, **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("sleep_fn", lambda seconds: None)
    return refresh_profiles(session, fetch_fn=web, **kwargs)


def _hosts(web):
    return [value for kind, value in web.calls if kind == "hn"]


def test_never_refreshed_then_oldest_within_a_group(session, web):
    for name, days in (("newer", 10), ("oldest", 30), ("never-a", None), ("never-b", None)):
        stamp = NOW - timedelta(days=days) if days else None
        _add(session, name, domain=f"{name}.com", profile_refreshed_at=stamp)
    pauses = []

    summary = _run(session, web, limit=3, sleep_fn=pauses.append)

    assert _hosts(web) == ["never-a.com", "never-b.com", "oldest.com"]
    assert summary.companies_refreshed == 3
    assert pauses == [1.0, 1.0]


def test_followed_companies_always_before_catalog_companies(session, web):
    _add(session, "Catalog", domain="catalog.com", source="catalog")
    _add(session, "Followed", domain="followed.com", profile_refreshed_at=NOW - timedelta(days=8))
    _add(session, "Muted", domain="muted.com", status="muted")

    _run(session, web)

    assert _hosts(web) == ["followed.com", "catalog.com"]


def test_limit_zero_still_derives_but_makes_no_request(session, web):
    company = _add(session, "Acme", domain="acme.com")
    board = JobBoard(company_id=company.id, ats_kind="lever", board_id="acme", resolved_by="manual", confidence=1)
    session.add(board)
    session.commit()
    session.add(JobPosting(board_id=board.id, external_id="1", title="Dev", apply_url="u", content_hash="h"))
    session.commit()

    summary = _run(session, web, limit=0)

    session.rollback()  # only what was committed counts
    assert web.calls == []
    assert summary.derived_companies == 1
    assert _facts(session, company, "postings")["open_postings"] == 1
    assert company.profile_refreshed_at is None


def test_recently_refreshed_company_is_skipped(session, web):
    _add(session, "Acme", domain="acme.com", profile_refreshed_at=NOW - timedelta(days=6))

    summary = _run(session, web)

    assert web.calls == []  # not even the directory
    assert summary.companies_refreshed == 0


def test_one_failing_company_does_not_stop_the_next(session, web, caplog):
    broken = _add(session, "Broken", domain="broken.com")
    fine = _add(session, "Fine", domain="fine.com")
    web.sites = {"broken.com": "Q1"}
    web.entities = {"Q1": _entity("A company")}
    web.hn = {
        "broken.com": RuntimeError("secret detail"),
        "fine.com": ({"hits": [_story("https://fine.com/a")]}, "ok", None),
    }

    with caplog.at_level(logging.WARNING):
        summary = _run(session, web)

    assert (summary.companies_failed, summary.companies_refreshed, summary.news_added) == (1, 1, 1)
    assert broken.wikidata_id is None and _facts(session, broken, "wikidata") == {}
    assert broken.profile_refreshed_at is not None
    assert fine.profile_refreshed_at == NOW
    assert session.exec(select(JobCompanyNews.company_id)).all() == [fine.id]
    assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text


@pytest.mark.parametrize("answer", [FAILED, RuntimeError("boom")], ids=["request", "exception"])
def test_failed_company_is_retried_next_day_not_next_week(session, web, answer):
    _add(session, "Acme", domain="acme.com")
    web.hn = {"acme.com": answer}

    assert _run(session, web).companies_failed == 1
    web.calls.clear()
    _run(session, web, now=NOW + timedelta(hours=3))
    assert web.calls == []
    assert _run(session, web, now=NOW + timedelta(days=1)).companies_failed == 1


def test_failed_company_is_due_next_day_even_if_the_job_starts_earlier(session, web):
    _add(session, "Acme", domain="acme.com")
    web.hn = {"acme.com": FAILED}
    _run(session, web)
    web.hn = {}

    earlier = NOW + timedelta(days=1, hours=-5)

    assert _run(session, web, now=earlier).companies_refreshed == 1
    assert _run(session, web, now=earlier + timedelta(days=6)).companies_refreshed == 0
    assert _run(session, web, now=earlier + timedelta(days=7, minutes=-30)).companies_refreshed == 1


def test_manual_match_uses_the_stored_entity(session, web):
    company = _add(session, "Acme", domain="acme.com", wikidata_id="Q7", profile_match="manual")
    web.entities = {"Q7": _entity("Chosen by hand", website="https://elsewhere.com")}

    _run(session, web)

    assert "site" not in web.kinds() and "name" not in web.kinds()
    assert (company.wikidata_id, company.profile_match) == ("Q7", "manual")
    assert company.description == "Chosen by hand"


def test_match_none_skips_wikidata_but_keeps_other_sources(session, web):
    company = _add(session, "Acme", domain="acme.com", profile_match="none")
    web.yc = ([{"name": "Acme", "website": "acme.com", "batch": "W20"}], "ok", None)

    _run(session, web)

    assert sorted(web.kinds()) == ["hn", "yc"]
    assert (company.profile_match, company.yc_batch) == ("none", "W20")


def test_yc_directory_is_loaded_once_per_run(session, web):
    for name in ("a", "b", "c"):
        _add(session, name, domain=f"{name}.com")

    _run(session, web)

    assert web.kinds().count("yc") == 1


@pytest.mark.parametrize("answer", [FAILED, ([], "ok", None), ({"error": "x"}, "ok", None), RuntimeError("x")])
def test_unusable_yc_directory_keeps_yc_facts_and_other_sources(session, web, answer):
    company = _add(session, "Acme", domain="acme.com")
    _add_fact(session, company, "yc_batch", "W20", "yc")
    web.sites = {"acme.com": "Q1"}
    web.entities = {"Q1": _entity("A company")}
    web.yc = answer

    summary = _run(session, web)

    assert (company.yc_batch, company.description) == ("W20", "A company")
    assert summary.companies_failed == 1  # so YC is asked again tomorrow


@pytest.mark.parametrize("source, kinds", [
    ("wikidata", {"site", "name"}), ("yc", {"yc"}), ("hn", {"hn"}),
])
def test_disabled_source_is_not_called(session, web, source, kinds):
    company = _add(session, "Acme", domain="acme.com")
    _add_fact(session, company, "yc_batch", "W20", "yc")
    enabled = [name for name in ("wikidata", "yc", "hn") if name != source]

    with health.env_override({"JOBS_PROFILE_SOURCES": ",".join(enabled)}):
        summary = _run(session, web)

    assert set(web.kinds()) == {"site", "name", "yc", "hn"} - kinds
    assert summary.companies_refreshed == 1
    assert (company.yc_batch == "W20") is (source == "yc")


def test_columns_are_applied_after_refresh(session, web):
    company = _add(session, "Acme", domain="acme.com")
    web.sites = {"acme.com": "Q1"}
    web.entities = {"Q1": _entity("Makes anvils", website="https://acme.com")}
    web.yc = ([{"name": "Acme", "website": "acme.com", "batch": "W20", "industry": "B2B"}], "ok", None)

    summary = _run(session, web)

    session.expire_all()
    assert (company.description, company.yc_batch, company.industry) == ("Makes anvils", "W20", "B2B")
    assert (company.wikidata_id, company.profile_match) == ("Q1", "domain")
    assert company.profile_refreshed_at == NOW
    assert summary.facts_written == 2 + 3


@pytest.mark.parametrize("answer", [FAILED, ("<html>", "ok", None)], ids=["error", "not-json"])
def test_lookup_failure_keeps_existing_match_and_facts(session, web, answer):
    company = _add(session, "Acme", domain="acme.com", wikidata_id="Q1", profile_match="domain")
    _add_fact(session, company, "description", "Stored", "wikidata")
    web.sites = {"acme.com": answer}

    summary = _run(session, web)

    assert (company.wikidata_id, company.profile_match, company.description) == ("Q1", "domain", "Stored")
    assert summary.companies_failed == 1


def test_malformed_entity_counts_as_a_failed_wikidata_request_only(session, web):
    company = _add(session, "Acme", domain="acme.com", wikidata_id="Q1", profile_match="domain")
    _add_fact(session, company, "description", "Stored", "wikidata")
    web.sites = {"acme.com": "Q1"}
    web.entities = {"Q1": {"claims": ["unexpected"]}}
    web.hn = {"acme.com": ({"hits": [_story("https://acme.com/a")]}, "ok", None)}

    summary = _run(session, web)

    assert company.description == "Stored"
    assert (summary.companies_failed, summary.news_added) == (1, 1)


def test_changed_entity_drops_old_facts_even_if_fetch_fails(session, web):
    company = _add(session, "Acme", domain="acme.com", wikidata_id="Q1", profile_match="name")
    _add_fact(session, company, "description", "Old entity", "wikidata")
    web.sites = {"acme.com": "Q2"}
    web.entities = {"Q2": FAILED}

    summary = _run(session, web)

    assert (company.wikidata_id, company.profile_match) == ("Q2", "domain")
    assert company.description is None and _facts(session, company, "wikidata") == {}
    assert summary.companies_failed == 1


def test_rejected_name_match_is_cleared(session, web):
    company = _add(session, "Acme", domain="acme.com", wikidata_id="Q1", profile_match="name")
    _add_fact(session, company, "description", "Someone else", "wikidata")
    web.names = {"Acme": "Q1"}
    web.entities = {"Q1": _entity("Someone else", website="https://other.com")}

    summary = _run(session, web)

    assert (company.wikidata_id, company.profile_match, company.description) == (None, None, None)
    assert _facts(session, company, "wikidata") == {}
    assert summary.companies_refreshed == 1


def test_yc_uses_company_host_and_never_a_name_matched_website(session, web):
    own = _add(session, "Own", domain="https://www.own.com/jobs")
    by_name = _add(session, "Named")
    by_hand = _add(session, "Handmade", wikidata_id="Q3", profile_match="manual")
    web.names = {"Named": "Q2"}
    web.entities = {
        "Q2": _entity("Named", website="https://named.com"),
        "Q3": _entity("Handmade", website="https://handmade.com"),
    }
    web.yc = ([
        {"name": name, "website": f"https://{name}.com", "batch": name}
        for name in ("own", "named", "handmade")
    ], "ok", None)

    _run(session, web)

    assert by_name.profile_match == "name"
    assert (own.yc_batch, by_name.yc_batch, by_hand.yc_batch) == ("own", None, "handmade")


def test_no_match_clears_wikidata_facts_and_columns(session, web):
    company = _add(session, "Acme", domain="acme.com", wikidata_id="Q1", profile_match="domain")
    _add_fact(session, company, "description", "Stored", "wikidata")

    _run(session, web)

    assert (company.wikidata_id, company.profile_match, company.description) == (None, None, None)
    assert _facts(session, company, "wikidata") == {}


@pytest.mark.parametrize("disabled", [False, True], ids=["failed", "disabled"])
def test_removed_manual_match_drops_yc_facts_even_when_yc_is_down(session, web, disabled):
    company = _add(session, "Acme", profile_match="none")
    _add_fact(session, company, "yc_batch", "W20", "yc")
    web.yc = FAILED

    with health.env_override({"JOBS_PROFILE_SOURCES": "wikidata,hn" if disabled else "wikidata,yc,hn"}):
        summary = _run(session, web)

    assert company.yc_batch is None and _facts(session, company, "yc") == {}
    assert summary.companies_refreshed == 1


def test_scheduled_run_refreshes_profiles_before_rematch(monkeypatch):
    calls = []
    with db.get_session() as session:
        session.add(JobsProfile())
        session.commit()
    for name in (
        "resolve_pending", "poll_all", "import_catalog", "sweep_catalog", "score_new",
        "refresh_profiles", "rematch_all",
    ):
        monkeypatch.setattr(scheduler, name, lambda session, *args, name=name: calls.append(name))

    scheduler._run_jobs_scheduled()

    assert calls[-3:] == ["score_new", "refresh_profiles", "rematch_all"]


class _CorrectsDuring:
    """A fetch function that lets the owner correct the match while the entity request is out."""

    def __init__(self, web, company_id, wikidata_id, profile_match):
        self.web, self.company_id = web, company_id
        self.correction = (wikidata_id, profile_match)
        self.done = False

    def __call__(self, url, params=None):
        if not self.done and (params or {}).get("action") == "wbgetentities":
            self.done = True
            with db.get_session() as other:
                row = other.get(JobCompany, self.company_id)
                row.wikidata_id, row.profile_match = self.correction
                for fact in other.exec(select(JobCompanyFact).where(
                    JobCompanyFact.company_id == self.company_id, JobCompanyFact.source == "wikidata"
                )):
                    other.delete(fact)
                apply_profile(other, row)
                other.add(row)
                other.commit()
        return self.web(url, params)


def test_match_removed_during_a_refresh_stays_removed(session, web):
    company = _add(session, "Acme", wikidata_id="Q1", profile_match="name")
    _add_fact(session, company, "hq", "Dublin", "wikidata")
    web.names = {"Acme": "Q1"}
    web.entities = {"Q1": _entity("Some other Acme")}

    refresh_profiles(
        session, fetch_fn=_CorrectsDuring(web, company.id, None, "none"),
        now=NOW, sleep_fn=lambda seconds: None,
    )
    session.refresh(company)
    assert (company.wikidata_id, company.profile_match, company.hq) == (None, "none", None)
    assert _facts(session, company, "wikidata") == {}

    # Later runs leave it removed too.
    _run(session, web, now=NOW + timedelta(days=30))
    session.refresh(company)
    assert (company.profile_match, company.description) == ("none", None)


def test_manual_entity_set_during_a_first_lookup_is_kept(session, web):
    company = _add(session, "Acme")
    web.names = {"Acme": "Q2"}
    web.entities = {"Q2": _entity("The wrong Acme"), "Q1": _entity("The right Acme")}

    refresh_profiles(
        session, fetch_fn=_CorrectsDuring(web, company.id, "Q1", "manual"),
        now=NOW, sleep_fn=lambda seconds: None,
    )
    session.refresh(company)
    assert (company.wikidata_id, company.profile_match) == ("Q1", "manual")
    assert company.description != "The wrong Acme"

    # Nothing was asked about the corrected entity yet, so the company is due again the next day.
    _run(session, web, now=NOW + timedelta(days=1))
    session.refresh(company)
    assert company.description == "The right Acme"


def test_leftover_facts_of_a_removed_match_are_cleared_on_the_next_refresh(session, web):
    company = _add(session, "Acme", domain="acme.com", profile_match="none")
    _add_fact(session, company, "hq", "Dublin", "wikidata")

    _run(session, web)

    session.refresh(company)
    assert company.hq is None
    assert _facts(session, company, "wikidata") == {}
