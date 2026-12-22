"""
Regression tests for the code review fixes to the jobs API, the assist client and the catalog
import. Real routers over conftest.py's per-test database; only the catalog download is faked.
"""
import json
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select

from api.routers import job_apply, job_search, jobs
from api.security import install_security
from pipeline import db
from pipeline.db import (
    JobApplication,
    JobBoard,
    JobBoardCatalog,
    JobCompany,
    JobPosting,
    JobSavedSearch,
)
from pipeline.jobs import ats
from pipeline.jobs.assist.client import AssistClient
from pipeline.jobs.catalog import import_catalog

WRITE = {"X-Requested-With": "signalslate"}


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    install_security(app, allowed_origins=["https://ui.example.com"])
    for module in (job_search, job_apply, jobs):
        app.include_router(module.router, prefix="/api")
    return TestClient(app, headers=WRITE)


def _add(row):
    with db.get_session() as session:
        session.add(row)
        session.commit()
        session.refresh(row)
        session.expunge(row)
        return row


def test_assist_client_finds_posting_beyond_first_page(client):
    company = _add(JobCompany(name="Acme", source="manual"))
    board = _add(JobBoard(
        company_id=company.id, ats_kind="greenhouse", board_id="acme",
        resolved_by="manual", confidence=1.0,
    ))
    postings = [
        _add(JobPosting(
            board_id=board.id, external_id=str(number), title="Engineer", content_hash="hash",
            apply_url="https://acme.example/apply",
            last_seen=datetime(2026, 1, 1) + timedelta(days=number),
        ))
        for number in range(101)
    ]
    application = _add(JobApplication(posting_id=postings[0].id))  # the least recently seen
    orphan = _add(JobApplication(posting_id=999_999))
    assist = AssistClient(base_url="http://testserver", session=client)

    found = assist.fetch_application(application.id)["posting"]

    assert (found["id"], found["ats_kind"]) == (postings[0].id, "greenhouse")
    assert assist.fetch_application(orphan.id)["posting"] is None


def test_catalog_dead_count_counts_every_dead_row(client):
    for number in range(7):
        _add(JobBoardCatalog(ats_kind="lever", slug=str(number), dataset="test", dead=number < 5))

    [kind] = client.get("/api/jobs/catalog").json()["kinds"]

    assert (kind["total"], kind["dead"]) == (7, 5)


def test_infinite_radius_is_rejected_and_nothing_is_saved(client):
    place = {"label": "Austin", "lat": 30.3, "lon": -97.7}
    for radius in (float("inf"), float("nan"), 20041):
        # json.dumps writes Infinity and NaN, which the client's own json= refuses to send.
        body = json.dumps({"name": "Near", "filters": {"locations": [{**place, "radius_km": radius}]}})
        response = client.post(
            "/api/jobs/searches", content=body, headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 422, radius

    with db.get_session() as session:
        assert session.exec(select(JobSavedSearch)).all() == []
    assert client.get("/api/jobs/searches").json() == []


def test_oversized_id_is_422(client):
    base = f"/api/jobs/searches/{2**63}"
    for method, url, body in [
        ("GET", base, None),
        ("PUT", base, {"name": "x"}),
        ("DELETE", base, None),
        ("POST", f"{base}/run", None),
        ("GET", f"{base}/results", None),
        ("POST", f"{base}/seen", None),
        ("GET", f"/api/jobs/postings/{2**63}", None),
    ]:
        assert client.request(method, url, json=body).status_code == 422, (method, url)
    assert client.get(f"/api/jobs/searches/{2**63 - 1}").status_code == 404


def test_search_name_and_term_bounds(client):
    long, place = "x" * 201, {"lat": 0, "lon": 0, "radius_km": 1}
    for body in (
        {"name": long},
        {"name": ""},
        {"name": "n", "filters": {"title_any": [long]}},
        {"name": "n", "filters": {"skills_all": [long]}},
        {"name": "n", "filters": {"companies_none": [long]}},
        {"name": "n", "filters": {"locations": [{**place, "label": long}]}},
        {"name": "n", "filters": {"keywords_none": ["a"] * 101}},
        {"name": "n", "filters": {"locations": [{**place, "label": "a"}] * 101}},
    ):
        response = client.post("/api/jobs/searches", json=body)
        assert response.status_code == 422, str(body)[:80]

    response = client.post(
        "/api/jobs/searches",
        json={"name": "n" * 200, "filters": {"title_any": ["x" * 200] * 100}},
    )
    assert response.status_code == 201, response.text


def test_second_import_request_reuses_running_import(client, monkeypatch):
    release, downloads = threading.Event(), []

    def get(url, **kwargs):
        downloads.append(url)
        release.wait(10)
        return SimpleNamespace(status_code=200, text="name,slug,url\nAcme,acme,u\n", headers={})

    monkeypatch.setenv("JOBS_CATALOG_KINDS", "lever")
    monkeypatch.setattr(ats, "requests", SimpleNamespace(
        get=get, RequestException=ats.requests.RequestException
    ))
    monkeypatch.setattr(job_search, "_IMPORT_TIMEOUT_SECONDS", 0.2)
    try:
        assert client.post("/api/jobs/catalog/import", json={}).status_code == 504
        assert client.post("/api/jobs/catalog/import", json={}).status_code == 504

        monkeypatch.setattr(job_search, "_IMPORT_TIMEOUT_SECONDS", 10)
        threading.Timer(0.2, release.set).start()
        response = client.post("/api/jobs/catalog/import", json={})
    finally:
        release.set()
        job_search._import_executor.submit(lambda: None).result(10)  # drain anything queued

    assert response.json()["added"] == 1  # a second run would report an update instead
    assert len(downloads) == 1
    assert client.post("/api/jobs/catalog/import", json={}).json()["updated"] == 1
    assert len(downloads) == 2


def test_catalog_skips_slugs_that_rewrite_the_path():
    bad = ["a/b", "a\\b", "a?b", "a#b", ".", ".."]
    good = ["monday.com", "a%20b", "..a"]
    csv_text = "name,slug,url\n" + "".join(f"n,{slug},u\n" for slug in bad + good)

    with db.get_session() as session:
        summary = import_catalog(session, ["lever"], lambda url: (csv_text, "ok", None))
        stored = [row.slug for row in session.exec(select(JobBoardCatalog))]

    assert (summary.added, summary.skipped) == (len(good), len(bad))
    assert sorted(stored) == sorted(good)


def test_muted_company_matches_leave_the_search_counts(tmp_path, monkeypatch):
    """The list badge must equal what the results page shows, and results hide muted companies."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlmodel import SQLModel, create_engine

    from api.routers import job_search
    from api.security import install_security
    from pipeline import db
    from pipeline.db import JobBoard, JobCompany, JobPosting

    engine = create_engine(f"sqlite:///{tmp_path / 'muted.db'}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(db, "engine", engine)
    SQLModel.metadata.create_all(engine)
    with db.get_session() as session:
        for n, status in enumerate(("active", "muted")):
            company = JobCompany(name=f"Co {n}", source="manual", status=status)
            session.add(company)
            session.commit()
            board = JobBoard(company_id=company.id, ats_kind="greenhouse", board_id=f"co{n}", resolved_by="manual", confidence=1.0)
            session.add(board)
            session.commit()
            session.add(JobPosting(board_id=board.id, external_id="1", title="Data Engineer",
                                   apply_url="https://co.example/apply", content_hash="h"))
            session.commit()
        muted_id = company.id
    app = FastAPI()
    install_security(app, allowed_origins=["https://ui.example.com"])
    app.include_router(job_search.router, prefix="/api")
    client = TestClient(app, headers={"X-Requested-With": "signalslate"})

    # Matched while both companies were active, then one is muted.
    with db.get_session() as session:
        company = session.get(JobCompany, muted_id)
        company.status = "active"
        session.add(company)
        session.commit()
    created = client.post("/api/jobs/searches", json={"name": "Engineers", "filters": {"title_any": ["engineer"]}}).json()
    with db.get_session() as session:
        company = session.get(JobCompany, muted_id)
        company.status = "muted"
        session.add(company)
        session.commit()

    listed = next(row for row in client.get("/api/jobs/searches").json() if row["id"] == created["id"])
    results = client.get(f"/api/jobs/searches/{created['id']}/results").json()
    assert results["total"] == 1
    counts = {key: value for key, value in listed.items() if isinstance(value, int) and key != "id"}
    assert 2 not in counts.values(), counts


def test_jsonld_relative_posting_url_is_resolved_against_the_page():
    from pipeline.jobs.ats import jsonld

    node = {"@type": "JobPosting", "title": "Engineer", "url": "/careers/1"}
    assert jsonld._posting_from_node(node, "https://acme.example/careers").url == "https://acme.example/careers/1"


def test_following_a_catalog_company_by_hand_makes_it_the_owners(tmp_path, monkeypatch):
    from sqlmodel import SQLModel, create_engine

    from pipeline import db
    from pipeline.jobs.seeds import add_company

    engine = create_engine(f"sqlite:///{tmp_path / 'seeds.db'}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(db, "engine", engine)
    SQLModel.metadata.create_all(engine)
    with db.get_session() as session:
        add_company(session, "Acme", source="catalog")
        session.commit()
        row = add_company(session, "acme", source="manual")
        session.commit()
        assert row.source == "manual"
        # The catalog never takes a company back.
        assert add_company(session, "Acme", source="catalog").source == "manual"
