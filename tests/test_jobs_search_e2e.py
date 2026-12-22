"""
Search-first flow across its real seams: catalog import, saved search, sweep, promotion, results
and digest, against the per-test SQLite file that conftest.py provides. Only the network edges are
faked: the catalog download and the ATS adapter.
"""
from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select

from api.routers import job_search
from api.security import install_security
from pipeline import db
from pipeline.clock import utcnow
from pipeline.collectors.jobs import collect_jobs
from pipeline.db import (
    JobBoard, JobBoardCatalog, JobCompany, JobPosting, JobSearchMatch,
)
from pipeline.jobs.ats import BoardInfo, RawPosting
from pipeline.jobs.catalog import import_catalog
from pipeline.jobs.sweep import sweep_catalog

CATALOG_CSV = (
    "name,slug,url\n"
    "Acme,acme,https://boards.greenhouse.io/acme\n"
    "Bistro,bistro,https://boards.greenhouse.io/bistro\n"
)


def _posting(slug, external_id, title, days_old, comp_text=None):
    return RawPosting(
        external_id=external_id,
        title=title,
        url=f"https://jobs.example/{slug}/{external_id}",
        posted_at=(utcnow() - timedelta(days=days_old)).isoformat(),
        comp_text=comp_text,
    )


class FakeAdapter:
    def __init__(self, boards):
        self.boards = boards  # slug -> list of RawPosting
        self.listed = []

    def list_postings(self, slug):
        self.listed.append(slug)
        return self.boards[slug]

    def probe(self, slug):
        return BoardInfo(board_id=slug) if slug in self.boards else None


def _client():
    app = FastAPI()
    install_security(app, allowed_origins=["https://ui.example.com"])
    app.include_router(job_search.router, prefix="/api")
    return TestClient(app, headers={"X-Requested-With": "signalslate"})


def _rows(model):
    with db.get_session() as session:
        return list(session.exec(select(model).order_by(model.id)))


def _sweep(adapter):
    with db.get_session() as session:
        return sweep_catalog(
            session, get_adapter_fn=lambda kind: adapter, sleep_fn=lambda seconds: None
        )


def test_search_first_flow_end_to_end():
    client = _client()
    since = utcnow() - timedelta(minutes=1)
    # The newer match pays less, so the posted and salary sorts must disagree.
    adapter = FakeAdapter({
        "acme": [
            _posting("acme", "1", "Data Engineer", 5, "$180,000 - $210,000"),
            _posting("acme", "2", "Platform Engineer", 1, "$120,000 - $140,000"),
            _posting("acme", "3", "Office Manager", 2),
        ],
        "bistro": [_posting("bistro", "1", "Line Cook", 1)],
    })

    with db.get_session() as session:
        imported = import_catalog(
            session, kinds=["greenhouse"], fetch_fn=lambda url: (CATALOG_CSV, "ok", None)
        )
    assert (imported.added, imported.failed_kinds) == (2, [])

    created = client.post("/api/jobs/searches", json={
        "name": "Engineering", "filters": {"title_any": ["engineer"]}, "notify": True,
    })
    assert created.status_code == 201, created.text
    search_id = created.json()["id"]
    assert created.json()["match_count"] == 0

    first = _sweep(adapter)
    assert (first.swept, first.promoted, first.failed) == (2, 1, 0)

    # Promotion: only the matching board is followed, and all of its postings are stored.
    (company,) = _rows(JobCompany)
    (board,) = _rows(JobBoard)
    assert (company.name, company.source) == ("Acme", "catalog")
    assert (board.company_id, board.board_id, board.resolved_by) == (company.id, "acme", "catalog")
    acme, bistro = _rows(JobBoardCatalog)
    assert (acme.promoted_board_id, acme.open_jobs) == (board.id, 3)
    assert (bistro.promoted_board_id, bistro.open_jobs) == (None, 1)
    assert bistro.last_swept_at is not None
    postings = _rows(JobPosting)
    assert {(p.board_id, p.title) for p in postings} == {
        (board.id, "Data Engineer"),
        (board.id, "Platform Engineer"),
        (board.id, "Office Manager"),
    }
    assert client.get("/api/jobs/catalog").json()["kinds"] == [
        {"ats_kind": "greenhouse", "total": 2, "swept": 2, "promoted": 1, "dead": 0}
    ]

    def results(**params):
        response = client.get(f"/api/jobs/searches/{search_id}/results", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    def titles(body):
        return [item["title"] for item in body["items"]]

    newest = results()
    assert (newest["total"], titles(newest)) == (2, ["Platform Engineer", "Data Engineer"])
    assert {item["company_name"] for item in newest["items"]} == {"Acme"}
    assert titles(results(sort="salary")) == ["Data Engineer", "Platform Engineer"]
    pages = [results(page=page, page_size=1) for page in (1, 2, 3)]
    assert [titles(body) for body in pages] == [["Platform Engineer"], ["Data Engineer"], []]
    assert [body["total"] for body in pages] == [2, 2, 2]

    matches_before = [(m.id, m.posting_id, m.first_matched_at) for m in _rows(JobSearchMatch)]
    second = _sweep(adapter)
    assert (second.swept, second.promoted, second.failed) == (1, 0, 0)
    assert adapter.listed.count("acme") == 1
    assert [c.id for c in _rows(JobCompany)] == [company.id]
    assert [b.id for b in _rows(JobBoard)] == [board.id]
    assert [p.id for p in _rows(JobPosting)] == [p.id for p in postings]
    assert [(m.id, m.posting_id, m.first_matched_at) for m in _rows(JobSearchMatch)] == matches_before

    digest = collect_jobs(since, utcnow() + timedelta(minutes=1))
    assert digest.status == "ok", digest.detail
    assert [
        (i.item_type, i.payload["title"], i.payload["company"], i.payload["search"],
         i.payload["apply_url"])
        for i in digest.items
    ] == [
        ("job_match", "Platform Engineer", "Acme", "Engineering",
         "https://jobs.example/acme/2"),
        ("job_match", "Data Engineer", "Acme", "Engineering",
         "https://jobs.example/acme/1"),
    ]
