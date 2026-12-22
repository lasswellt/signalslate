"""
End to end: refresh a company from recorded source responses, filter saved searches on the result
and read the profile over the API, against the per-test database.

One fake fetch function stands in for every source. The refresh swallows exceptions, so a request
the fake does not recognize is recorded and fails the test at teardown rather than only raising.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select

from api.routers import job_companies
from api.security import install_security
from pipeline import db
from pipeline.db import (
    JobBoard, JobCompany, JobCompanyFact, JobCompanyNews, JobPosting, JobSavedSearch,
)
from pipeline.jobs import jobs_settings, search_store
from pipeline.jobs.company.refresh import refresh_profiles

NOW = datetime(2026, 3, 10, 6, 0)
QID = "Q7624104"
FIXTURE = Path(__file__).parent / "fixtures" / "jobs_company" / "wikidata_entity.json"
LABELS = {
    "Q837171": "financial services",
    "Q97466005": "payment processing",
    "Q62": "San Francisco",
    "Q30": "United States",
}
YC_ROW = {
    "name": "Stripe",
    "website": "https://stripe.com",
    "batch": "Summer 2009",
    "status": "Active",
    "stage": "Growth",
    "url": "https://www.ycombinator.com/companies/stripe",
    "one_liner": "Payments infrastructure.",
    "industry": "Fintech",
    "subindustry": "Fintech -> Payments",
    "tags": ["Payments"],
    "team_size": 7000,
    "all_locations": "South San Francisco, CA, USA; Remote",
}
STORY = {
    "title": "Stripe ships a thing",
    "url": "https://stripe.com/blog/thing",
    "created_at": "2026-03-01T00:00:00Z",
    "points": 42,
    "objectID": "123",
}
COMPANY_COLUMNS = (
    "description", "industry", "hq", "headcount", "founded_year", "is_public", "ticker", "yc_batch",
)


class RecordedWeb:
    """fetch_json-shaped; answers only the four sources' known requests."""

    def __init__(self):
        self.calls = []
        self.unexpected = []
        self.down = False
        self.entity = json.loads(FIXTURE.read_text())["entities"][QID]

    def __call__(self, url, params=None):
        params = params or {}
        source, body = self._route(url, params)
        self.calls.append(source)
        if self.down:
            return None, "error", "boom"
        return body, "ok", None

    def _route(self, url, params):
        if url == "https://query.wikidata.org/sparql":
            site = {"item": {"value": f"http://www.wikidata.org/entity/{QID}"}}
            rows = [site] if "//stripe.com>" in params["query"] else []
            return "sparql", {"results": {"bindings": rows}}
        if url == "https://www.wikidata.org/w/api.php":
            action = params.get("action")
            if action == "wbsearchentities":
                hit = {"id": QID, "label": "Stripe", "description": "payment technology company"}
                return action, {"search": [hit]}
            if action == "wbgetentities":
                if params["props"] == "labels":
                    return action, {"entities": {
                        qid: {"labels": {"en": {"value": LABELS[qid]}}}
                        for qid in params["ids"].split("|")
                    }}
                if params["ids"] == QID:
                    return action, {"entities": {QID: self.entity}}
        if url == "https://yc-oss.github.io/api/companies/all.json":
            return "yc", [YC_ROW]
        if url == "https://hn.algolia.com/api/v1/search_by_date":
            return "hn", {"hits": [STORY]}
        self.unexpected.append((url, params))
        raise AssertionError(f"unexpected request: {url} {params}")


@pytest.fixture
def web(monkeypatch):
    fake = RecordedWeb()
    monkeypatch.setattr(job_companies, "_fetch", fake)
    yield fake
    assert fake.unexpected == []


@pytest.fixture
def client(web) -> TestClient:
    app = FastAPI()
    install_security(app, allowed_origins=["https://ui.example.com"])
    app.include_router(job_companies.router, prefix="/api")
    return TestClient(app, headers={"X-Requested-With": "signalslate"})


@pytest.fixture
def session():
    with db.get_session() as open_session:
        yield open_session


def _posting(board_id, number, workplace, salary, skills, age_days=10, city="Austin"):
    low, high = salary
    return JobPosting(
        board_id=board_id, external_id=str(number), title=f"Engineer {number}",
        apply_url=f"https://stripe.com/jobs/{number}", content_hash=f"hash-{number}",
        workplace_type=workplace, salary_min=low, salary_max=high,
        salary_currency="USD" if low else None, skills=json.dumps(skills),
        city=city, country="US", department="Engineering",
        posted_at=NOW - timedelta(days=age_days),
    )


def _company_with_postings(session, domain):
    """An active company with a board and six open postings; returns it and the posting ids."""
    company = JobCompany(name="Stripe", domain=domain, source="manual")
    session.add(company)
    session.commit()
    board = JobBoard(
        company_id=company.id, ats_kind="greenhouse", board_id="stripe",
        resolved_by="manual", confidence=1.0,
    )
    session.add(board)
    session.commit()
    postings = [
        _posting(board.id, 1, "remote", (100_000, 150_000), ["Python", "SQL"]),
        _posting(board.id, 2, "remote", (120_000, 180_000), ["Python"]),
        _posting(board.id, 3, "remote", (90_000, None), ["Python", "Go"]),
        _posting(board.id, 4, "remote", (200_000, 250_000), ["Go"]),
        _posting(board.id, 5, "hybrid", (None, None), ["SQL"], city="Dublin"),
        _posting(board.id, 6, "onsite", (None, None), [], age_days=200),
    ]
    session.add_all(postings)
    session.commit()
    return company, {posting.id for posting in postings}


def _search(session, name, **filters) -> int:
    search = JobSavedSearch(name=name, filters=json.dumps(filters))
    session.add(search)
    session.commit()
    return search.id


def _matched(session, search_id) -> set[int]:
    rows, _total = search_store.search_results(session, search_id)
    return {posting.id for _match, posting, _board, _company in rows}


def _refresh(session, web, now=NOW):
    return refresh_profiles(session, now=now, fetch_fn=web, sleep_fn=lambda seconds: None)


def _facts(session, company_id):
    """Every stored claim, comparable across two reads."""
    rows = session.exec(select(JobCompanyFact).where(JobCompanyFact.company_id == company_id))
    return {
        (row.source, row.field): (json.loads(row.value), row.source_url, row.as_of, row.fetched_at)
        for row in rows
    }


def _news(session, company_id):
    rows = session.exec(select(JobCompanyNews).where(JobCompanyNews.company_id == company_id))
    return [(row.title, row.url, row.points, row.fetched_at) for row in rows]


def _columns(company):
    return {name: getattr(company, name) for name in COMPANY_COLUMNS}


def test_refresh_then_filter_then_profile_api(session, web, client):
    company, posting_ids = _company_with_postings(session, "stripe.com")
    wanted = _search(
        session, "fintech", industries_any=["Financial Services"], headcount_min=5000,
        include_unknown_company=False,
    )
    other = _search(
        session, "farming", industries_any=["agriculture"], include_unknown_company=False
    )
    search_store.rematch_all(session)
    assert _matched(session, wanted) == set()

    summary = _refresh(session, web)
    search_store.rematch_all(session)

    assert (summary.derived_companies, summary.companies_refreshed, summary.companies_failed) == (1, 1, 0)
    assert summary.news_added == 1
    session.refresh(company)
    assert company.industry == "financial services; payment processing; Fintech; Payments"
    assert company.hq == "San Francisco"
    assert company.headcount == 7000
    assert company.founded_year == 2010
    assert (company.wikidata_id, company.profile_match) == (QID, "domain")
    assert company.profile_refreshed_at == NOW
    assert _matched(session, wanted) == posting_ids
    assert _matched(session, other) == set()

    response = client.get(f"/api/jobs/companies/{company.id}/profile")

    assert response.status_code == 200, response.text
    body = response.json()
    fields = body["fields"]
    assert {name: (field["value"], field["source"]) for name, field in fields.items()} == {
        "description": ("Irish-American payment technology company", "wikidata"),
        "industry": (["financial services", "payment processing"], "wikidata"),
        "hq": ("San Francisco", "wikidata"),
        "country": ("United States", "wikidata"),
        "founded_year": (2010, "wikidata"),
        "website": ("https://stripe.com/", "wikidata"),
        "headcount": (7000, "yc"),
        "yc_batch": ("Summer 2009", "yc"),
        "yc_status": ("Active", "yc"),
        "yc_stage": ("Growth", "yc"),
        "yc_url": ("https://www.ycombinator.com/companies/stripe", "yc"),
        "tags": (["Payments"], "yc"),
        "open_postings": (6, "postings"),
        "workplace_mix": ({"remote": 4, "hybrid": 1, "onsite": 1, "unknown": 0}, "postings"),
        "remote_policy": ("remote-first", "postings"),
        "salary_range": (
            {"min": 90_000, "max": 250_000, "currency": "USD", "postings": 4}, "postings"
        ),
        "top_skills": (
            [{"name": "Python", "count": 3}, {"name": "Go", "count": 2}, {"name": "SQL", "count": 2}],
            "postings",
        ),
        "top_locations": (
            [{"name": "Austin, US", "count": 5}, {"name": "Dublin, US", "count": 1}], "postings"
        ),
        "departments": ([{"name": "Engineering", "count": 6}], "postings"),
        "stale_share": (0.17, "postings"),
    }
    assert fields["industry"]["source_url"] == f"https://www.wikidata.org/wiki/{QID}"
    assert fields["yc_batch"]["source_url"] == YC_ROW["url"]
    assert [(claim["value"], claim["source"]) for claim in fields["headcount"]["alternatives"]] == [
        (8000, "wikidata")
    ]
    assert body["match"] == {"method": "domain", "wikidata_id": QID}
    assert [(item["title"], item["url"], item["source"]) for item in body["news"]] == [
        (STORY["title"], STORY["url"], "hn")
    ]
    assert body["stats"] == [{"week_start": "2026-03-09", "open_postings": 6}]


def test_wrong_name_match_can_be_removed_and_filter_stops_matching(session, web, client):
    company, posting_ids = _company_with_postings(session, None)
    search_id = _search(
        session, "fintech", industries_any=["financial services"], include_unknown_company=False
    )
    _refresh(session, web)
    search_store.rematch_all(session)
    session.refresh(company)
    assert (company.wikidata_id, company.profile_match) == (QID, "name")
    assert company.industry == "financial services; payment processing"
    assert _matched(session, search_id) == posting_ids

    response = client.put(
        f"/api/jobs/companies/{company.id}/profile/match", json={"wikidata_id": None}
    )

    assert response.status_code == 200, response.text
    assert response.json()["match"] == {"method": "none", "wikidata_id": None}
    assert {field["source"] for field in response.json()["fields"].values()} == {"postings"}
    session.expire_all()
    assert {source for source, _field in _facts(session, company.id)} == {"postings"}
    assert _columns(company) == dict.fromkeys(COMPANY_COLUMNS)
    assert (company.wikidata_id, company.profile_match) == (None, "none")
    assert _matched(session, search_id) == set()


def test_all_sources_down_leaves_derived_stats_and_no_crash(session, web):
    company, _posting_ids = _company_with_postings(session, "stripe.com")
    web.down = True

    summary = _refresh(session, web)

    assert {"sparql", "yc", "hn"} <= set(web.calls)
    assert (summary.derived_companies, summary.companies_refreshed, summary.companies_failed) == (1, 0, 1)
    assert (summary.facts_written, summary.news_added) == (0, 0)
    facts = _facts(session, company.id)
    assert {source for source, _field in facts} == {"postings"}
    assert facts[("postings", "open_postings")][0] == 6
    assert facts[("postings", "remote_policy")][0] == "remote-first"
    assert _news(session, company.id) == []
    session.refresh(company)
    assert _columns(company) == dict.fromkeys(COMPANY_COLUMNS)
    assert (company.wikidata_id, company.profile_match) == (None, None)
    # Back-dated so that the company falls due again the next day.
    retry_offset = timedelta(days=jobs_settings().profile_refresh_days - 1)
    assert company.profile_refreshed_at == NOW - retry_offset


def test_outage_after_success_keeps_the_profile(session, web):
    company, _posting_ids = _company_with_postings(session, "stripe.com")
    assert _refresh(session, web).companies_refreshed == 1
    session.refresh(company)
    columns = _columns(company)
    assert columns["industry"] and columns["headcount"] == 7000 and columns["yc_batch"]
    outside = {key: claim for key, claim in _facts(session, company.id).items() if key[0] != "postings"}
    assert {source for source, _field in outside} == {"wikidata", "yc"}
    news = _news(session, company.id)
    assert len(news) == 1
    company.profile_refreshed_at = NOW - timedelta(days=365)
    session.add(company)
    session.commit()
    web.down = True
    web.calls.clear()

    summary = _refresh(session, web, now=NOW + timedelta(days=1))

    assert {"sparql", "yc", "hn"} <= set(web.calls)
    assert (summary.companies_refreshed, summary.companies_failed) == (0, 1)
    session.refresh(company)
    assert (company.wikidata_id, company.profile_match) == (QID, "domain")
    assert _columns(company) == columns
    after = {key: claim for key, claim in _facts(session, company.id).items() if key[0] != "postings"}
    assert after == outside
    assert _news(session, company.id) == news
