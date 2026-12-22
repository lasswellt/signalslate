"""
Tests for api.routers.job_companies and the company columns on api.routers.jobs, against the
per-test database. A fake fetch function stands in for Wikidata, the YC directory and Hacker News.
"""
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select

from api.routers import job_companies, job_search, jobs
from api.security import install_security
from pipeline import db
from pipeline.db import (
    JobBoard, JobCompany, JobCompanyFact, JobCompanyNews, JobCompanyStat, JobPosting,
)
from pipeline.jobs.company.facts import apply_profile, set_fact

OLD = datetime(2026, 1, 5, 6, 0)
DOWN = (None, "error", "HTTP 502")


class FakeWeb:
    """Every source is up and knows nothing until a test says otherwise."""

    def __init__(self):
        self.calls = []
        self.down = False
        self.broken = None  # an exception that every request raises
        self.entities = {}  # qid -> description
        self.yc = [{"name": "Unrelated", "website": "https://unrelated.example"}]
        self.stories = []

    def __call__(self, url, params=None):
        self.calls.append(url)
        if self.broken is not None:
            raise self.broken
        if self.down:
            return DOWN
        if "yc-oss" in url:
            return self.yc, "ok", None
        if "algolia" in url:
            return {"hits": self.stories}, "ok", None
        if "sparql" in url:
            return {"results": {"bindings": []}}, "ok", None
        if params["action"] == "wbsearchentities":
            return {"search": []}, "ok", None
        qid = params["ids"]
        entity = {"descriptions": {"en": {"value": self.entities[qid]}}, "claims": {}}
        return {"entities": {qid: entity}}, "ok", None


@pytest.fixture
def web(monkeypatch) -> FakeWeb:
    fake = FakeWeb()
    monkeypatch.setattr(job_companies, "_fetch", fake)
    return fake


@pytest.fixture
def client(web) -> TestClient:
    app = FastAPI()
    install_security(app, allowed_origins=["https://ui.example.com"])
    for module in (job_search, job_companies, jobs):
        app.include_router(module.router, prefix="/api")
    return TestClient(app, headers={"X-Requested-With": "signalslate"})


def _add(row):
    with db.get_session() as session:
        session.add(row)
        session.commit()
        session.refresh(row)
        session.expunge(row)
        return row


def _company(facts=(), **values) -> int:
    """A company with (field, value, source) facts fetched at OLD, already on its columns."""
    company = _add(JobCompany(**{"name": "Acme", "source": "manual", **values}))
    with db.get_session() as session:
        for field, value, source in facts:
            set_fact(session, company.id, field, value, source, now=OLD)
        apply_profile(session, session.get(JobCompany, company.id))
        session.commit()
    return company.id


def _posting(company_id: int) -> int:
    board = _add(JobBoard(
        company_id=company_id, ats_kind="greenhouse", board_id=f"b{company_id}",
        resolved_by="manual", confidence=1.0,
    ))
    return _add(JobPosting(
        board_id=board.id, external_id="1", title="Data Engineer",
        apply_url="https://acme.example/apply", content_hash="hash",
    )).id


def _stored(company_id: int) -> JobCompany:
    with db.get_session() as session:
        return session.get(JobCompany, company_id)


def _fact_fields(company_id: int, source: str) -> set[str]:
    with db.get_session() as session:
        return set(session.exec(select(JobCompanyFact.field).where(
            JobCompanyFact.company_id == company_id, JobCompanyFact.source == source
        )))


def _profile(client, company_id: int) -> dict:
    response = client.get(f"/api/jobs/companies/{company_id}/profile")
    assert response.status_code == 200, response.text
    return response.json()


def _put_match(client, company_id: int, wikidata_id) -> dict:
    response = client.put(
        f"/api/jobs/companies/{company_id}/profile/match", json={"wikidata_id": wikidata_id}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_profile_returns_fields_with_provenance_news_and_stats(client, web):
    company_id = _company(domain="acme.com", profile_match="domain", wikidata_id="Q1")
    with db.get_session() as session:
        set_fact(
            session, company_id, "industry", ["Robotics"], "wikidata",
            source_url="https://www.wikidata.org/wiki/Q1", as_of=datetime(2025, 1, 1), now=OLD,
        )
        set_fact(session, company_id, "industry", ["B2B"], "yc", now=OLD)
        session.commit()
    for number in range(22):
        _add(JobCompanyNews(
            company_id=company_id, title=f"Story {number}", url=f"https://acme.com/{number}",
            source="hn", published_at=OLD + timedelta(days=number), points=number,
        ))
    monday = datetime(2025, 1, 6)
    for number in range(28):
        week = (monday + timedelta(weeks=number)).date().isoformat()
        _add(JobCompanyStat(company_id=company_id, week_start=week, open_postings=number))

    body = _profile(client, company_id)

    assert body["company"] == {
        "id": company_id, "name": "Acme", "domain": "acme.com", "source": "manual", "status": "active",
    }
    assert body["match"] == {"method": "domain", "wikidata_id": "Q1"}
    assert body["fields"] == {"industry": {
        "value": ["Robotics"], "source": "wikidata", "source_url": "https://www.wikidata.org/wiki/Q1",
        "as_of": "2025-01-01T00:00:00Z", "fetched_at": "2026-01-05T06:00:00Z",
        "alternatives": [{
            "value": ["B2B"], "source": "yc", "source_url": None,
            "as_of": None, "fetched_at": "2026-01-05T06:00:00Z",
        }],
    }}
    assert len(body["news"]) == 20
    assert body["news"][0] == {
        "title": "Story 21", "url": "https://acme.com/21", "discussion_url": None, "source": "hn",
        "published_at": "2026-01-26T06:00:00Z", "points": 21,
    }
    assert [row["open_postings"] for row in body["stats"]] == list(range(2, 28))
    assert body["stats"][0]["week_start"] == "2025-01-20"
    assert web.calls == []


def test_profile_of_unknown_company_is_404(client, web):
    url = "/api/jobs/companies/999/profile"
    for response in (
        client.get(url), client.post(f"{url}/refresh"),
        client.put(f"{url}/match", json={"wikidata_id": None}),
    ):
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "company_not_found"
    assert web.calls == []


def test_refresh_runs_one_company_and_returns_profile(client, web):
    company_id = _company(domain="acme.com")
    other_id = _company(name="Other", domain="other.com")
    web.yc = [{"name": "Acme", "website": "https://acme.com", "batch": "Winter 2020"}]
    web.stories = [{
        "title": "Acme ships", "url": "https://acme.com/a", "created_at": "2026-03-01T00:00:00Z",
        "points": 9, "objectID": "1",
    }]

    response = client.post(f"/api/jobs/companies/{company_id}/profile/refresh")

    assert response.status_code == 200, response.text
    assert response.json()["fields"]["yc_batch"]["value"] == "Winter 2020"
    assert [item["title"] for item in response.json()["news"]] == ["Acme ships"]
    assert response.json() == _profile(client, company_id)
    assert _stored(company_id).profile_refreshed_at is not None
    assert _stored(other_id).profile_refreshed_at is None


def test_refresh_skips_the_yc_directory_when_yc_is_disabled(client, web, monkeypatch):
    monkeypatch.setenv("JOBS_PROFILE_SOURCES", "hn")
    company_id = _company(domain="acme.com")

    assert client.post(f"/api/jobs/companies/{company_id}/profile/refresh").status_code == 200

    assert len(web.calls) == 1 and "algolia" in web.calls[0]


def test_refresh_needs_the_write_header(client, web):
    company_id = _company(domain="acme.com")
    del client.headers["X-Requested-With"]
    url = f"/api/jobs/companies/{company_id}/profile"

    assert client.post(f"{url}/refresh").status_code == 403
    assert client.put(f"{url}/match", json={"wikidata_id": "Q1"}).status_code == 403
    assert web.calls == []
    assert _stored(company_id).profile_match is None


def test_set_match_stores_manual_entity_and_refreshes(client, web):
    company_id = _company()
    web.entities = {"Q42": "robot maker"}

    body = _put_match(client, company_id, "Q42")

    assert body["match"] == {"method": "manual", "wikidata_id": "Q42"}
    assert body["fields"]["description"]["value"] == "robot maker"
    assert body["fields"]["description"]["source_url"] == "https://www.wikidata.org/wiki/Q42"
    assert _stored(company_id).description == "robot maker"


def test_set_match_none_clears_wikidata_facts_and_columns(client, web):
    company_id = _company(
        [("description", "a river", "wikidata"), ("yc_batch", "W20", "yc"), ("open_postings", 3, "postings")],
        profile_match="name", wikidata_id="Q1",
    )

    body = _put_match(client, company_id, None)

    assert body["match"] == {"method": "none", "wikidata_id": None}
    assert set(body["fields"]) == {"open_postings"}
    row = _stored(company_id)
    assert (row.description, row.yc_batch, row.wikidata_id) == (None, None, None)


def test_bad_entity_id_is_422(client, web):
    company_id = _company(profile_match="name", wikidata_id="Q1")
    url = f"/api/jobs/companies/{company_id}/profile/match"
    bad = [{"wikidata_id": value} for value in ("", "42", "Q0", "q42", "Q42\n", "Q42|Q43", "Q1234567890123")]

    for body in [*bad, {}, {"wikidata_id": "Q42", "extra": 1}]:
        assert client.put(url, json=body).status_code == 422, body

    assert _stored(company_id).wikidata_id == "Q1"
    assert web.calls == []


def test_oversized_company_id_is_422(client):
    for company_id in (0, 2**63):
        url = f"/api/jobs/companies/{company_id}/profile"
        assert client.get(url).status_code == 422
        assert client.post(f"{url}/refresh").status_code == 422
        assert client.put(f"{url}/match", json={"wikidata_id": None}).status_code == 422


def test_company_list_carries_profile_columns(client):
    values = {
        "industry": "Robotics", "hq": "Austin", "headcount": 40, "founded_year": 2019,
        "is_public": False, "yc_batch": "W20",
    }
    _add(JobCompany(name="Acme", source="manual", profile_refreshed_at=OLD, **values))
    _add(JobCompany(name="Bare", source="manual"))

    acme, bare = client.get("/api/jobs/companies").json()

    assert {name: acme[name] for name in values} == values
    assert acme["profile_refreshed_at"] == "2026-01-05T06:00:00Z"
    assert all(bare[name] is None for name in (*values, "profile_refreshed_at"))


def test_company_list_carries_profile_match(client):
    _company(profile_match="name", wikidata_id="Q1")

    assert client.get("/api/jobs/companies").json()[0]["profile_match"] == "name"


def test_posting_rows_carry_company_id(client):
    _company(name="First")
    company_id = _company(name="Second")
    posting_id = _posting(company_id)

    assert client.get("/api/jobs/postings").json()[0]["company_id"] == company_id
    assert client.get(f"/api/jobs/postings/{posting_id}").json()["company_id"] == company_id


def test_changing_entity_drops_old_facts_even_if_fetch_fails(client, web):
    facts = [("description", "a river", "wikidata"), ("yc_batch", "W20", "yc")]
    without_domain = _company(facts, profile_match="manual", wikidata_id="Q1")
    with_domain = _company(facts, name="Beta", domain="beta.com", profile_match="domain", wikidata_id="Q1")
    web.down = True

    assert _put_match(client, without_domain, "Q2")["fields"] == {}
    # The YC row of a company with a domain was found by that domain, not through the entity.
    assert set(_put_match(client, with_domain, "Q2")["fields"]) == {"yc_batch"}

    assert _stored(without_domain).description is None
    assert _stored(with_domain).wikidata_id == "Q2"


def test_match_change_survives_a_failing_refresh(client, web):
    company_id = _company(
        [("description", "a river", "wikidata")], domain="acme.com", profile_match="name", wikidata_id="Q1"
    )
    web.broken = RuntimeError("boom")

    body = _put_match(client, company_id, "Q2")

    assert body["match"] == {"method": "manual", "wikidata_id": "Q2"}
    assert body["fields"] == {}
    row = _stored(company_id)
    assert (row.wikidata_id, row.profile_match, row.description) == ("Q2", "manual", None)


def test_confirming_the_stored_entity_keeps_facts_when_sources_are_down(client, web):
    company_id = _company(
        [("description", "robot maker", "wikidata")],
        domain="acme.com", profile_match="name", wikidata_id="Q1",
    )
    web.down = True

    body = _put_match(client, company_id, "Q1")

    assert body["match"] == {"method": "manual", "wikidata_id": "Q1"}
    assert body["fields"]["description"]["value"] == "robot maker"
    assert _fact_fields(company_id, "wikidata") == {"description"}


def test_match_change_rematches_saved_searches(client, web):
    company_id = _company(
        [("industry", ["Robotics"], "wikidata")], profile_match="name", wikidata_id="Q1"
    )
    posting_id = _posting(company_id)
    search = client.post("/api/jobs/searches", json={
        "name": "Robots", "filters": {"industries_any": ["robotics"], "include_unknown_company": False},
    }).json()
    results = f"/api/jobs/searches/{search['id']}/results"
    assert [item["id"] for item in client.get(results).json()["items"]] == [posting_id]

    _put_match(client, company_id, None)

    assert client.get(results).json()["items"] == []


def test_refreshed_at_is_the_newest_network_fact_time(client):
    company_id = _company([("open_postings", 3, "postings")], profile_refreshed_at=datetime(2026, 2, 1))
    assert _profile(client, company_id)["refreshed_at"] is None

    with db.get_session() as session:
        set_fact(session, company_id, "hq", "Austin", "wikidata", now=OLD)
        set_fact(session, company_id, "hq", "Dallas", "yc", now=OLD + timedelta(days=1))
        set_fact(session, company_id, "open_postings", 4, "postings", now=OLD + timedelta(days=9))
        session.commit()

    assert _profile(client, company_id)["refreshed_at"] == "2026-01-06T06:00:00Z"


def _rematch_points(monkeypatch, web) -> list[int]:
    """How many requests had gone out each time saved searches were rematched."""
    points = []
    real = job_companies.rematch_all
    monkeypatch.setattr(
        job_companies, "rematch_all", lambda session: (points.append(len(web.calls)), real(session))[1]
    )
    return points


def test_new_entity_rematches_only_once_its_facts_are_in(client, web, monkeypatch):
    # Rematching between clearing the old facts and fetching the new ones would drop the
    # company's matches and bring them back as unseen.
    company_id = _company([("industry", ["Robotics"], "wikidata")], profile_match="name", wikidata_id="Q1")
    web.entities = {"Q2": "Another robot maker"}
    points = _rematch_points(monkeypatch, web)

    _put_match(client, company_id, "Q2")

    assert len(points) == 1 and points[0] > 0


def test_removed_match_rematches_before_the_refresh(client, web, monkeypatch):
    company_id = _company([("industry", ["Robotics"], "wikidata")], profile_match="name", wikidata_id="Q1")
    points = _rematch_points(monkeypatch, web)

    _put_match(client, company_id, None)

    assert points[0] == 0


def test_profile_says_whether_the_sources_were_ever_asked(client, web):
    company_id = _company()
    assert _profile(client, company_id)["looked_up"] is False

    response = client.post(f"/api/jobs/companies/{company_id}/profile/refresh")

    assert response.json()["looked_up"] is True
    assert response.json()["refreshed_at"] is None  # asked, and nothing was found


def test_yc_directory_is_downloaded_once_for_several_refreshes(client, web):
    company_id = _company(domain="acme.example")

    for _ in range(3):
        client.post(f"/api/jobs/companies/{company_id}/profile/refresh")

    assert sum("yc-oss" in url for url in web.calls) == 1
