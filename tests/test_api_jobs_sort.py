"""
Postings are sorted by the API, not the browser: the web list holds one page at a time, so only a
server-side order can put the best fits on the first page.
"""
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, create_engine

from api.routers import jobs as jobs_router
from api.security import install_security
from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobCompany, JobPosting


@pytest.fixture
def client(monkeypatch, tmp_path) -> TestClient:
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(db, "engine", engine)
    SQLModel.metadata.create_all(engine)
    app = FastAPI()
    install_security(app, allowed_origins=["https://ui.example.com"])
    app.include_router(jobs_router.router, prefix="/api")
    return TestClient(app, headers={"X-Requested-With": "signalslate"})


def _seed(rows: list[tuple[str, int | None, int]]) -> None:
    """rows: (title, fit_score, days since first seen)."""
    now = utcnow()
    with db.get_session() as session:
        company = JobCompany(name="Acme", source="manual")
        session.add(company)
        session.commit()
        board = JobBoard(company_id=company.id, ats_kind="greenhouse", board_id="acme", resolved_by="pattern", confidence=1.0)
        session.add(board)
        session.commit()
        for n, (title, fit, age) in enumerate(rows):
            session.add(JobPosting(
                board_id=board.id, external_id=str(n), title=title, apply_url=f"https://acme.com/{n}",
                content_hash=f"h{n}", first_seen=now - timedelta(days=age), last_seen=now, fit_score=fit,
            ))
        session.commit()


def _titles(client: TestClient, **params) -> list[str]:
    response = client.get("/api/jobs/postings", params=params)
    assert response.status_code == 200, response.text
    return [row["title"] for row in response.json()]


def test_fit_sort_spans_pages_and_puts_unscored_last(client):
    _seed([("low", 10, 1), ("none", None, 0), ("high", 90, 5), ("mid-old", 50, 9), ("mid-new", 50, 2)])

    first = _titles(client, sort="fit", limit=2, offset=0)
    rest = _titles(client, sort="fit", limit=5, offset=2)

    assert first + rest == ["high", "mid-new", "mid-old", "low", "none"]
    assert _titles(client, sort="fit", descending=False) == ["low", "mid-new", "mid-old", "high", "none"]


def test_first_seen_sort_both_directions(client):
    _seed([("old", 1, 9), ("new", 2, 0), ("middle", 3, 4)])

    assert _titles(client, sort="first_seen") == ["new", "middle", "old"]
    assert _titles(client, sort="first_seen", descending=False) == ["old", "middle", "new"]


def test_unknown_sort_is_rejected(client):
    assert client.get("/api/jobs/postings", params={"sort": "title"}).status_code == 422
