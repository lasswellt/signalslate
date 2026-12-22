"""Match bookkeeping against the per-test SQLite file that conftest.py provides."""
import json
from datetime import timedelta

import pytest
from sqlmodel import select

from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobCompany, JobPosting, JobSavedSearch, JobSearchMatch
from pipeline.jobs.search_store import (
    delete_search,
    mark_seen,
    match_postings,
    rematch_all,
    rematch_search,
    search_results,
)


@pytest.fixture
def session():
    with db.get_session() as session:
        yield session


def _add(session, row):
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@pytest.fixture
def board(session):
    company = _add(session, JobCompany(name="Acme", source="manual"))
    return _add(session, JobBoard(
        company_id=company.id, ats_kind="greenhouse", board_id="acme",
        resolved_by="manual", confidence=1.0,
    ))


def _posting(session, board, title="Data Engineer", **fields):
    number = len(session.exec(select(JobPosting)).all())
    return _add(session, JobPosting(
        board_id=board.id, external_id=str(number), title=title,
        apply_url="https://acme.example/apply", content_hash="hash", **fields,
    ))


def _search(session, enabled=True, **filters):
    return _add(session, JobSavedSearch(name="s", enabled=enabled, filters=json.dumps(filters)))


def _matched(session, search):
    statement = select(JobSearchMatch).where(JobSearchMatch.search_id == search.id)
    return {match.posting_id for match in session.exec(statement)}


def _ids(result):
    return [posting.id for _, posting, _, _ in result[0]]


def test_rematch_inserts_and_removes_matches(session, board):
    engineer = _posting(session, board, fit_score=80)
    designer = _posting(session, board, title="Designer", fit_score=80)
    search = _search(session, title_any=["engineer"], min_fit_score=50)

    assert rematch_search(session, search).added == 1
    assert _matched(session, search) == {engineer.id}
    assert search.last_run_at is not None
    first = session.exec(select(JobSearchMatch)).one().first_matched_at

    assert rematch_search(session, search).added == 0
    assert session.exec(select(JobSearchMatch)).one().first_matched_at == first

    search.filters = json.dumps({"title_any": ["designer"]})
    summary = rematch_search(session, search)
    assert (summary.added, summary.removed) == (1, 1)
    assert _matched(session, search) == {designer.id}

    search.filters = json.dumps({"min_fit_score": 90})
    rematch_search(session, search)
    assert _matched(session, search) == set()


def test_rematch_drops_match_past_posted_window(session, board):
    posting = _posting(session, board, posted_at=utcnow() - timedelta(days=2))
    search = _search(session, posted_within_days=7)
    rematch_search(session, search)
    assert _matched(session, search) == {posting.id}

    posting.posted_at = utcnow() - timedelta(days=8)
    _add(session, posting)
    assert rematch_search(session, search).removed == 1
    assert _matched(session, search) == set()


def test_match_postings_only_enabled_searches(session, board):
    first = _posting(session, board)
    other = _posting(session, board)
    closed = _posting(session, board, closed_at=utcnow())
    enabled = _search(session)
    disabled = _search(session, enabled=False)
    broken = _add(session, JobSavedSearch(name="bad", filters="not json"))

    summary = match_postings(session, [first.id, closed.id])

    assert (summary.added, summary.failed) == (1, 1)
    assert _matched(session, enabled) == {first.id}
    assert other.id not in _matched(session, enabled)
    assert _matched(session, disabled) == set()
    assert _matched(session, broken) == set()


def test_rematch_all_covers_every_enabled_search(session, board):
    posting = _posting(session, board)
    broken = _add(session, JobSavedSearch(name="bad", filters="not json"))
    searches = [_search(session), _search(session, title_any=["engineer"])]
    disabled = _search(session, enabled=False)

    summary = rematch_all(session)

    assert (summary.added, summary.failed) == (2, 1)
    for search in searches:
        session.refresh(search)
        assert _matched(session, search) == {posting.id}
        assert search.last_run_at is not None
    assert _matched(session, disabled) == set()
    assert session.get(JobSavedSearch, broken.id).last_run_at is None


def test_delete_search_removes_its_matches(session, board):
    posting = _posting(session, board)
    doomed, kept = _search(session), _search(session)
    rematch_all(session)
    doomed_id = doomed.id

    assert delete_search(session, doomed_id) is True
    assert delete_search(session, doomed_id) is False
    assert session.get(JobSavedSearch, doomed_id) is None
    assert [m.search_id for m in session.exec(select(JobSearchMatch))] == [kept.id]
    assert _matched(session, kept) == {posting.id}


def test_results_page_and_total(session, board):
    ids = [_posting(session, board).id for _ in range(5)]
    search = _search(session)
    rematch_search(session, search)

    pages = [search_results(session, search.id, page, 2, "first_matched", False) for page in (1, 2, 3)]

    assert [total for _, total in pages] == [5, 5, 5]
    assert [_ids(page) for page in pages] == [ids[4:2:-1], ids[2:0:-1], ids[:1]]
    _, posting, board_row, company = pages[0][0][0]
    assert (posting.title, board_row.ats_kind, company.name) == ("Data Engineer", "greenhouse", "Acme")


def test_results_sort_orders(session, board):
    now = utcnow()
    old_rich = _posting(
        session, board, posted_at=now - timedelta(days=9), fit_score=10, salary_max=300_000
    )
    new_fit = _posting(
        session, board, posted_at=now - timedelta(days=1), fit_score=90, salary_min=100_000
    )
    unknown = _posting(session, board, first_seen=now - timedelta(days=5))
    search = _search(session)
    rematch_search(session, search)
    for posting, age in ((old_rich, 1), (new_fit, 3), (unknown, 2)):
        match = session.exec(
            select(JobSearchMatch).where(JobSearchMatch.posting_id == posting.id)
        ).one()
        match.first_matched_at = now - timedelta(hours=age)
        _add(session, match)

    def order(sort):
        return _ids(search_results(session, search.id, 1, 10, sort, False))

    assert order("posted") == [new_fit.id, unknown.id, old_rich.id]
    assert order("first_matched") == [old_rich.id, unknown.id, new_fit.id]
    assert order("fit") == [new_fit.id, old_rich.id, unknown.id]
    assert order("salary") == [old_rich.id, new_fit.id, unknown.id]
    with pytest.raises(ValueError):
        order("title")


def test_results_exclude_closed_postings(session, board):
    open_posting = _posting(session, board)
    closing = _posting(session, board)
    search = _search(session)
    rematch_search(session, search)

    closing.closed_at = utcnow()
    _add(session, closing)
    result = search_results(session, search.id, 1, 10, "posted", False)

    assert _ids(result) == [open_posting.id]
    assert result[1] == 1
    # The row stays, so a reopened posting is not reported as new.
    rematch_search(session, search)
    assert closing.id in _matched(session, search)


def test_muted_company_postings_do_not_match(session, board):
    posting = _posting(session, board)
    search = _search(session)
    company = session.get(JobCompany, board.company_id)
    company.status = "muted"
    _add(session, company)

    assert match_postings(session, [posting.id]).added == 0
    assert rematch_search(session, search).added == 0

    company.status = "active"
    _add(session, company)
    assert rematch_search(session, search).added == 1

    company.status = "muted"
    _add(session, company)
    assert search_results(session, search.id) == ([], 0)
    # The row stays, so unmuting does not report the posting as new.
    assert rematch_search(session, search).removed == 0
    assert _matched(session, search) == {posting.id}


def test_mark_seen_and_unseen_only(session, board):
    one, two, three = (_posting(session, board) for _ in range(3))
    search, other = _search(session), _search(session)
    rematch_all(session)

    def unseen(of):
        result = search_results(session, of.id, 1, 10, "posted", True)
        assert result[1] == len(result[0])
        return set(_ids(result))

    assert mark_seen(session, search.id, []) == 0
    assert mark_seen(session, search.id, [one.id]) == 1
    assert unseen(search) == {two.id, three.id}
    assert mark_seen(session, search.id) == 2
    assert unseen(search) == set()
    assert unseen(other) == {one.id, two.id, three.id}
    assert search_results(session, search.id, 1, 10, "posted", False)[1] == 3
