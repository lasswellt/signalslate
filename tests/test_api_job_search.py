"""
Tests for api.routers.job_search: router-only app with the real write guard, against the per-test
SQLite file that conftest.py provides. No network and nothing mocked.
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select

from api.routers import job_search
from api.security import install_security
from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobCompany, JobPosting, JobSearchMatch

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


@pytest.fixture
def board() -> JobBoard:
    company = _add(JobCompany(name="Acme", source="manual"))
    return _add(JobBoard(
        company_id=company.id, ats_kind="greenhouse", board_id="acme",
        resolved_by="manual", confidence=1.0,
    ))


def _posting(board: JobBoard, external_id: str, title: str = "Data Engineer", **fields) -> JobPosting:
    return _add(JobPosting(
        board_id=board.id, external_id=external_id, title=title,
        apply_url="https://acme.example/apply", content_hash="hash", **fields,
    ))


def _create(client: TestClient, **filters) -> dict:
    response = client.post("/api/jobs/searches", json={"name": "Engineers", "filters": filters})
    assert response.status_code == 201, response.text
    return response.json()


def _titles(client: TestClient, search_id: int, **params) -> list[str]:
    response = client.get(f"/api/jobs/searches/{search_id}/results", params=params)
    assert response.status_code == 200, response.text
    return [item["title"] for item in response.json()["items"]]


def test_create_search_matches_stored_postings_immediately(client, board):
    _posting(board, "1", skills='["python"]')
    _posting(board, "2", title="Designer")
    _posting(board, "3", closed_at=utcnow())

    created = _create(client, title_any=["engineer"])

    assert (created["match_count"], created["unseen_count"]) == (1, 1)
    assert created["last_run_at"] is not None
    assert created["filters"]["title_any"] == ["engineer"]
    item = client.get(f"/api/jobs/searches/{created['id']}/results").json()["items"][0]
    assert (item["title"], item["company_name"], item["ats_kind"]) == ("Data Engineer", "Acme", "greenhouse")
    assert item["skills"] == ["python"]
    assert client.get("/api/jobs/searches").json()[0]["match_count"] == 1
    assert client.get(f"/api/jobs/searches/{created['id']}").json()["match_count"] == 1


def test_update_search_rematches(client, board):
    _posting(board, "1")
    _posting(board, "2", title="Designer")
    search_id = _create(client, title_any=["engineer"])["id"]

    response = client.put(
        f"/api/jobs/searches/{search_id}",
        json={"name": "Design", "filters": {"title_any": ["designer"]}, "notify": True},
    )

    assert response.status_code == 200
    assert (response.json()["name"], response.json()["notify"]) == ("Design", True)
    assert _titles(client, search_id) == ["Designer"]


def test_delete_search_removes_matches(client, board):
    _posting(board, "1")
    search_id = _create(client)["id"]

    assert client.delete(f"/api/jobs/searches/{search_id}").status_code == 204

    with db.get_session() as session:
        assert session.exec(select(JobSearchMatch)).all() == []
    assert client.get("/api/jobs/searches").json() == []
    assert client.get(f"/api/jobs/searches/{search_id}").status_code == 404
    assert client.get(f"/api/jobs/searches/{search_id}/results").status_code == 404
    assert client.delete(f"/api/jobs/searches/{search_id}").status_code == 404


def test_results_are_paged_with_total(client, board):
    for number in range(3):
        _posting(board, str(number), title=f"Engineer {number}", fit_score=number)
    search_id = _create(client)["id"]

    body = client.get(
        f"/api/jobs/searches/{search_id}/results", params={"page": 2, "page_size": 2, "sort": "fit"}
    ).json()

    assert (body["total"], body["page"], body["page_size"]) == (3, 2, 2)
    assert [item["title"] for item in body["items"]] == ["Engineer 0"]
    assert client.get(f"/api/jobs/searches/{search_id}/results?sort=bogus").status_code == 422


def test_invalid_filters_return_422(client, board):
    for filters in ({"titel_any": ["x"]}, {"salary_min": -1}, {"workplace": ["moon"]}):
        response = client.post("/api/jobs/searches", json={"name": "Bad", "filters": filters})
        assert response.status_code == 422, filters
    assert client.post("/api/jobs/searches", json={"name": "  "}).status_code == 422
    assert client.get("/api/jobs/searches").json() == []

    search_id = _create(client)["id"]
    response = client.put(
        f"/api/jobs/searches/{search_id}", json={"name": "Bad", "filters": {"min_fit_score": 101}}
    )
    assert response.status_code == 422
    assert client.get(f"/api/jobs/searches/{search_id}").json()["name"] == "Engineers"


def test_run_now_rematches(client, board):
    search_id = _create(client)["id"]
    _posting(board, "1")

    response = client.post(f"/api/jobs/searches/{search_id}/run")

    assert response.json() == {"added": 1, "removed": 0, "failed": 0}
    assert _titles(client, search_id) == ["Data Engineer"]
    assert client.post("/api/jobs/searches/999/run").status_code == 404


def test_mark_seen_clears_unseen_count(client, board):
    first = _posting(board, "1")
    _posting(board, "2", title="Platform Engineer")
    search_id = _create(client)["id"]
    url = f"/api/jobs/searches/{search_id}/seen"

    assert client.post(url, json={"posting_ids": [first.id]}).json() == {"marked": 1}
    assert _titles(client, search_id, unseen=True) == ["Platform Engineer"]
    assert client.post(url).json() == {"marked": 1}

    search = client.get(f"/api/jobs/searches/{search_id}").json()
    assert (search["match_count"], search["unseen_count"]) == (2, 0)


def test_mutation_without_requested_with_header_is_rejected(client):
    del client.headers["X-Requested-With"]

    response = client.post("/api/jobs/searches", json={"name": "Engineers"})

    assert response.status_code == 403
    assert client.get("/api/jobs/searches").json() == []
