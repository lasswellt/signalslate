"""
Tests for the search editor's routes in api.routers.job_search: preview, places, skills and the
board catalog. Router-only app with the real write guard over conftest.py's per-test database; only
the catalog download's HTTP layer is faked.
"""
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select

from api.routers import job_search
from api.security import install_security
from pipeline import db
from pipeline.db import (
    JobBoard,
    JobBoardCatalog,
    JobCompany,
    JobPosting,
    JobSavedSearch,
    JobSearchMatch,
)
from pipeline.jobs import ats

WRITE = {"X-Requested-With": "signalslate"}


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    install_security(app, allowed_origins=["https://ui.example.com"])
    app.include_router(job_search.router, prefix="/api")
    return TestClient(app, headers=WRITE)


def _add(row):
    with db.get_session() as session:
        session.add(row)
        session.commit()
        session.refresh(row)
        session.expunge(row)
        return row


def test_preview_returns_total_and_sample_without_saving(client):
    company = _add(JobCompany(name="Acme", source="manual"))
    board = _add(JobBoard(
        company_id=company.id, ats_kind="greenhouse", board_id="acme",
        resolved_by="manual", confidence=1.0,
    ))
    titles = [(f"Data Engineer {day}", datetime(2026, 1, day), None) for day in range(1, 28)]
    titles += [("Sales Lead", datetime(2026, 2, 1), None),
               ("Data Engineer closed", datetime(2026, 2, 2), datetime(2026, 2, 3))]
    for number, (title, posted_at, closed_at) in enumerate(titles):
        _add(JobPosting(
            board_id=board.id, external_id=str(number), title=title, content_hash="hash",
            apply_url="https://acme.example/apply", posted_at=posted_at, closed_at=closed_at,
        ))

    response = client.post("/api/jobs/searches/preview", json={"title_any": ["engineer"]})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 27
    assert len(body["items"]) == 25
    assert body["items"][0]["title"] == "Data Engineer 27"
    assert body["items"][0]["company_name"] == "Acme"
    with db.get_session() as session:
        assert session.exec(select(JobSavedSearch)).all() == []
        assert session.exec(select(JobSearchMatch)).all() == []
    assert client.post("/api/jobs/searches/preview", json={"typo": 1}).status_code == 422


def test_preview_caps_how_many_postings_it_evaluates(client, monkeypatch):
    company = _add(JobCompany(name="Acme", source="manual"))
    muted = _add(JobCompany(name="Muted", source="manual", status="muted"))
    boards = {
        owner.name: _add(JobBoard(
            company_id=owner.id, ats_kind="greenhouse", board_id=owner.name,
            resolved_by="manual", confidence=1.0,
        ))
        for owner in (company, muted)
    }
    for owner, title, first_seen, posted_at, closed_at in [
        ("Acme", "Engineer oldest", datetime(2026, 1, 9), datetime(2026, 1, 1), None),
        ("Acme", "Engineer undated", datetime(2026, 1, 5), None, None),
        ("Acme", "Engineer newest", datetime(2026, 1, 2), datetime(2026, 1, 8), None),
        # Neither may take up room under the cap.
        ("Acme", "Engineer closed", datetime(2026, 2, 1), None, datetime(2026, 2, 2)),
        ("Muted", "Engineer muted", datetime(2026, 2, 1), None, None),
    ]:
        _add(JobPosting(
            board_id=boards[owner].id, external_id=title, title=title, content_hash="hash",
            apply_url="https://acme.example/apply", first_seen=first_seen, posted_at=posted_at,
            closed_at=closed_at,
        ))

    def preview():
        response = client.post("/api/jobs/searches/preview", json={"title_any": ["engineer"]})
        assert response.status_code == 200, response.text
        body = response.json()
        return [item["title"] for item in body["items"]], body["total"], body["capped"]

    assert job_search._PREVIEW_MAX_EVALUATED == 5000
    monkeypatch.setattr(job_search, "_PREVIEW_MAX_EVALUATED", 2)
    assert preview() == (["Engineer newest", "Engineer undated"], 2, True)
    monkeypatch.setattr(job_search, "_PREVIEW_MAX_EVALUATED", 3)
    assert preview() == (["Engineer newest", "Engineer undated", "Engineer oldest"], 3, False)


def test_places_suggests_cities(client):
    response = client.get("/api/jobs/places", params={"q": "san"})

    assert response.status_code == 200, response.text
    places = response.json()
    assert len(places) == 10
    assert all(place["lat"] is not None and place["country"] for place in places)
    austin = client.get("/api/jobs/places", params={"q": "austin"}).json()[0]
    assert (austin["city"], austin["region"], austin["country"]) == ("Austin", "TX", "US")
    assert client.get("/api/jobs/places").json() == []


def test_skills_lists_canonical_names(client):
    response = client.get("/api/jobs/skills")

    assert response.status_code == 200, response.text
    skills = {skill["name"]: skill["category"] for skill in response.json()}
    assert skills["Python"] == "language"
    assert "Golang" not in skills  # an alias of Go


def test_catalog_status_counts_per_kind(client):
    assert client.get("/api/jobs/catalog").json() == {"kinds": [], "last_imported_at": None}

    company = _add(JobCompany(name="Acme", source="manual"))
    board = _add(JobBoard(
        company_id=company.id, ats_kind="lever", board_id="acme",
        resolved_by="manual", confidence=1.0,
    ))
    old, new = datetime(2026, 1, 1), datetime(2026, 3, 1)
    for slug, kind, extra in [
        ("a", "lever", {"last_swept_at": old, "promoted_board_id": board.id}),
        ("b", "lever", {"last_swept_at": old, "dead": True}),
        ("c", "lever", {}),
        ("d", "ashby", {"last_seen_at": new}),
    ]:
        _add(JobBoardCatalog(
            ats_kind=kind, slug=slug, dataset="test", **{"last_seen_at": old, **extra}
        ))

    body = client.get("/api/jobs/catalog").json()

    assert body["kinds"] == [
        {"ats_kind": "ashby", "total": 1, "swept": 0, "promoted": 0, "dead": 0},
        {"ats_kind": "lever", "total": 3, "swept": 2, "promoted": 1, "dead": 1},
    ]
    assert body["last_imported_at"].startswith("2026-03-01T00:00:00")


def test_catalog_import_adds_rows(client, monkeypatch):
    csv_text = "name,slug,url\nAcme,acme,https://jobs.lever.co/acme\nNo slug,,\n"
    monkeypatch.setenv("JOBS_CATALOG_KINDS", "lever")
    monkeypatch.setattr(ats, "requests", SimpleNamespace(
        get=lambda url, **kwargs: SimpleNamespace(status_code=200, text=csv_text, headers={}),
        RequestException=ats.requests.RequestException,
    ))

    response = client.post("/api/jobs/catalog/import", json={})

    assert response.status_code == 200, response.text
    assert response.json() == {"added": 1, "updated": 0, "skipped": 1, "failed_kinds": []}
    with db.get_session() as session:
        assert [row.slug for row in session.exec(select(JobBoardCatalog))] == ["acme"]


def test_catalog_import_says_when_another_import_is_running(client, monkeypatch):
    from pipeline.jobs import catalog

    assert catalog._import_lock.acquire(blocking=False)
    try:
        response = client.post("/api/jobs/catalog/import", json={})
    finally:
        catalog._import_lock.release()

    assert response.status_code == 409
    assert "catalog_import_running" in response.text
