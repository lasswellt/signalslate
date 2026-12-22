"""Catalog sweep against the per-test SQLite file that conftest.py provides."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import select

from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import (
    JobBoard, JobBoardCatalog, JobCompany, JobPosting, JobSavedSearch, JobSearchMatch,
)
from pipeline.jobs import inventory
from pipeline.jobs.ats import BoardInfo, RawPosting
from pipeline.jobs.sweep import sweep_catalog


class FakeAdapter:
    def __init__(self, boards):
        self.boards = boards  # slug -> titles, or an Exception; absent means missing board
        self.listed = []

    def list_postings(self, slug):
        self.listed.append(slug)
        titles = self.boards.get(slug, [])
        if isinstance(titles, Exception):
            raise titles
        return [
            RawPosting(external_id=str(n), title=title, url=f"https://x.example/{slug}/{n}")
            for n, title in enumerate(titles)
        ]

    def probe(self, slug):
        return BoardInfo(board_id=slug) if slug in self.boards else None


@pytest.fixture
def session():
    with db.get_session() as session:
        yield session


def _add(session, row):
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _row(session, slug, **fields):
    return _add(session, JobBoardCatalog(ats_kind="greenhouse", slug=slug, dataset="d", **fields))


def _search(session, enabled=True):
    return _add(session, JobSavedSearch(
        name="s", enabled=enabled, filters=json.dumps({"title_any": ["engineer"]}),
    ))


def _sweep(session, adapter, **kwargs):
    kwargs.setdefault("sleep_fn", lambda seconds: None)
    return sweep_catalog(session, get_adapter_fn=lambda kind: adapter, **kwargs)


def _all(session, model):
    return list(session.exec(select(model)))


def test_matching_board_is_promoted_with_all_postings(session):
    _search(session)
    row = _row(session, "acme", name="Acme")
    adapter = FakeAdapter({"acme": ["Data Engineer", "Designer"]})

    summary = _sweep(session, adapter)

    assert summary.promoted == 1
    company, board = session.exec(select(JobCompany, JobBoard).join(JobBoard)).one()
    assert (company.name, company.source, board.resolved_by) == ("Acme", "catalog", "catalog")
    session.refresh(row)
    assert (row.promoted_board_id, row.open_jobs) == (board.id, 2)
    assert sorted(p.title for p in _all(session, JobPosting)) == ["Data Engineer", "Designer"]
    assert len(_all(session, JobSearchMatch)) == 1
    assert adapter.listed == ["acme"]


def test_non_matching_board_writes_no_company_board_or_posting(session):
    _search(session)
    row = _row(session, "acme")

    summary = _sweep(session, FakeAdapter({"acme": ["Designer"]}))

    assert (summary.swept, summary.promoted) == (1, 0)
    assert not _all(session, JobCompany) + _all(session, JobBoard) + _all(session, JobPosting)
    session.refresh(row)
    assert row.open_jobs == 1 and row.last_swept_at is not None and row.promoted_board_id is None


def test_sweep_respects_budget_and_oldest_first(session, monkeypatch):
    monkeypatch.setenv("JOBS_SWEEP_DELAY_SECONDS", "-3")
    _search(session)
    now = utcnow()
    _row(session, "recent", last_swept_at=now)
    _row(session, "old", last_swept_at=now - timedelta(days=5))
    _row(session, "never")
    _row(session, "dead", dead=True)
    adapter = FakeAdapter({slug: ["Designer"] for slug in ("recent", "old", "never", "dead")})
    delays = []

    _sweep(session, adapter, budget=2, sleep_fn=delays.append)

    assert adapter.listed == ["never", "old"]
    assert delays == [0.0]


def test_three_failures_mark_board_dead(session):
    _search(session)
    broken = _row(session, "broken")
    missing = _row(session, "missing")
    empty = _row(session, "empty", fail_count=2)
    adapter = FakeAdapter({"broken": RuntimeError("down"), "empty": []})

    for _ in range(3):
        _sweep(session, adapter)

    for row in (broken, missing, empty):
        session.refresh(row)
    assert (broken.fail_count, broken.dead) == (3, True)
    assert (missing.fail_count, missing.dead) == (3, True)
    assert (empty.fail_count, empty.dead, empty.open_jobs) == (0, False, 0)


def test_no_enabled_search_sweeps_nothing(session):
    _search(session, enabled=False)
    row = _row(session, "acme")
    adapter = FakeAdapter({"acme": ["Data Engineer"]})

    summary = _sweep(session, adapter)

    assert summary.skipped_reason == "no enabled saved search"
    assert adapter.listed == []
    session.refresh(row)
    assert row.last_swept_at is None


def test_existing_board_is_linked_not_duplicated(session):
    _search(session)
    company = _add(session, JobCompany(name="Acme Inc", source="manual"))
    board = _add(session, JobBoard(
        company_id=company.id, ats_kind="greenhouse", board_id="acme",
        resolved_by="manual", confidence=1.0,
    ))
    row = _row(session, "acme", name="Acme")

    _sweep(session, FakeAdapter({"acme": ["Data Engineer"]}))

    session.refresh(row)
    assert row.promoted_board_id == board.id
    assert len(_all(session, JobBoard)) == 1
    assert len(_all(session, JobCompany)) == 1
    assert len(_all(session, JobPosting)) == 1


def test_muted_company_is_not_promoted(session):
    _search(session)
    _add(session, JobCompany(name="Acme", source="manual", status="muted"))
    row = _row(session, "acme", name="acme")

    summary = _sweep(session, FakeAdapter({"acme": ["Data Engineer"]}))

    assert (summary.promoted, summary.muted) == (0, 1)
    assert not _all(session, JobBoard) + _all(session, JobPosting)
    assert len(_all(session, JobCompany)) == 1
    session.refresh(row)
    assert row.last_swept_at is not None and row.promoted_board_id is None


def test_second_sweep_creates_no_duplicates(session):
    _search(session)
    row = _row(session, "acme", name="Acme")
    adapter = FakeAdapter({"acme": ["Data Engineer"]})

    _sweep(session, adapter)
    assert _sweep(session, adapter).swept == 0
    # A catalog row that lost its link must still find the board and postings it already made.
    session.refresh(row)
    row.promoted_board_id = None
    _add(session, row)
    _sweep(session, adapter)

    for model in (JobCompany, JobBoard, JobPosting, JobSearchMatch):
        assert len(_all(session, model)) == 1


def test_promotion_does_not_merge_into_followed_company(session):
    _search(session)
    followed = _add(session, JobCompany(name="Acme", source="manual"))
    _row(session, "acme", name="acme")
    _row(session, "acme-labs", name="Acme")

    summary = _sweep(session, FakeAdapter({"acme": ["Data Engineer"], "acme-labs": ["ML Engineer"]}))

    assert summary.promoted == 2
    boards = _all(session, JobBoard)
    assert len(boards) == 2
    assert followed.id not in {board.company_id for board in boards}
    # Catalog companies may still share a name among themselves.
    created = session.exec(select(JobCompany).where(JobCompany.source == "catalog")).one()
    assert {board.company_id for board in boards} == {created.id}


def test_promotion_normalizes_before_first_write(session, monkeypatch):
    _search(session)
    _row(session, "acme", name="Acme")
    events = []
    real = inventory.html_to_text

    def recording(value):
        events.append("normalize")
        return real(value)

    def on_execute(conn, cursor, statement, parameters, context, executemany):
        if not statement.lstrip().upper().startswith(("SELECT", "PRAGMA")):
            events.append("write")

    monkeypatch.setattr(inventory, "html_to_text", recording)
    event.listen(db.engine, "before_cursor_execute", on_execute)
    try:
        _sweep(session, FakeAdapter({"acme": ["Designer", "Data Engineer", "Writer"]}))
    finally:
        event.remove(db.engine, "before_cursor_execute", on_execute)

    # Once to judge the only title that fits, then once per posting stored.
    first_write = events.index("write")
    assert events[:first_write] == ["normalize"] * 4
    assert "normalize" not in events[first_write:]
    assert len(_all(session, JobPosting)) == 3
