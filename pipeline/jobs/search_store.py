"""
Match bookkeeping for saved searches: which stored postings each search matches, and paging them.

Design decisions:

- Matches are materialized in JobSearchMatch by search.posting_matches, so results page in SQL.
- A row that still matches is never rewritten: first_matched_at and seen_at survive every rematch.
- Only open postings are evaluated. A closed posting keeps its row, so one that reopens does not
  come back as new and unseen; search_results() hides it meanwhile.
- Postings of muted companies are treated the same way: not evaluated, hidden from results, rows
  kept in case the company is unmuted.
- One posting or search that cannot be evaluated is logged and counted, and its existing rows are
  left alone: a failure is no evidence that the posting stopped matching.
- The caller passes a session; these functions commit it, like inventory.py.
"""
import logging
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session, col, select

from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobCompany, JobPosting, JobSavedSearch, JobSearchMatch
from pipeline.jobs.search import JobSearchFilters, PostingView, posting_matches

_log = logging.getLogger(__name__)

MAX_RESULTS_PAGE = 200
_ID_CHUNK = 500  # keeps IN (...) lists well under SQLite's bound-parameter limit

_SORTS = {
    # Same fallback as the matcher's posting age.
    "posted": func.coalesce(JobPosting.posted_at, JobPosting.first_seen),
    "first_matched": col(JobSearchMatch.first_matched_at),
    "fit": col(JobPosting.fit_score),
    "salary": func.coalesce(JobPosting.salary_max, JobPosting.salary_min),
}


@dataclass
class JobMatchSummary:
    """Counts from one matching pass. `failed` is postings or searches that raised."""
    added: int = 0
    removed: int = 0
    failed: int = 0


def _open_postings(session: Session, posting_ids: Optional[list[int]] = None):
    """(posting, board, company) for every open posting of a company that is not muted, or for
    those among posting_ids."""
    statement = (
        select(JobPosting, JobBoard, JobCompany)
        .join(JobBoard, col(JobBoard.id) == JobPosting.board_id)
        .join(JobCompany, col(JobCompany.id) == JobBoard.company_id)
        .where(col(JobPosting.closed_at).is_(None), JobCompany.status != "muted")
    )
    if posting_ids is None:
        return list(session.exec(statement))
    rows = []
    for start in range(0, len(posting_ids), _ID_CHUNK):
        chunk = posting_ids[start:start + _ID_CHUNK]
        rows.extend(session.exec(statement.where(col(JobPosting.id).in_(chunk))))
    return rows


def _view(posting: JobPosting, board: JobBoard, company: JobCompany) -> PostingView:
    values = {
        field.name: getattr(posting, field.name)
        for field in fields(PostingView)
        if field.name != "ats_kind" and not field.name.startswith("company_")
    }
    return PostingView(
        company_name=company.name,
        ats_kind=board.ats_kind,
        company_industry=company.industry,
        company_headcount=company.headcount,
        company_founded_year=company.founded_year,
        company_is_public=company.is_public,
        company_yc_batch=company.yc_batch,
        **values,
    )


def _sync(session: Session, search: JobSavedSearch, rows, now: datetime, summary: JobMatchSummary):
    """Brings one search's match rows in line with the given open postings. Does not commit."""
    filters = JobSearchFilters.model_validate_json(search.filters)
    existing = {
        match.posting_id: match
        for match in session.exec(
            select(JobSearchMatch).where(JobSearchMatch.search_id == search.id)
        )
    }
    for posting, board, company in rows:
        try:
            matched, _ = posting_matches(_view(posting, board, company), filters, now)
        except Exception as exc:  # noqa: BLE001 - one bad row must not stop the rest
            _log.warning("matching a posting failed: %s", type(exc).__name__)
            summary.failed += 1
            continue
        match = existing.get(posting.id)
        if matched and match is None:
            session.add(
                JobSearchMatch(search_id=search.id, posting_id=posting.id, first_matched_at=now)
            )
            summary.added += 1
        elif not matched and match is not None:
            session.delete(match)
            summary.removed += 1


def _sync_searches(
    session: Session, searches: list[JobSavedSearch], rows_for, mark_run: bool
) -> JobMatchSummary:
    """Syncs and commits one search at a time, so a broken one cannot undo or block the others."""
    total = JobMatchSummary()
    now = utcnow()
    # Ids first: a commit or rollback expires every loaded row.
    for search_id in [search.id for search in searches]:
        summary = JobMatchSummary()
        try:
            search = session.get(JobSavedSearch, search_id)
            if search is None:
                continue
            _sync(session, search, rows_for(), now, summary)
            if mark_run:
                search.last_run_at = now
                session.add(search)
            session.commit()
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            _log.warning("matching a saved search failed: %s", type(exc).__name__)
            total.failed += 1
            continue
        total.added += summary.added
        total.removed += summary.removed
        total.failed += summary.failed
    return total


def _enabled_searches(session: Session) -> list[JobSavedSearch]:
    return list(session.exec(select(JobSavedSearch).where(col(JobSavedSearch.enabled).is_(True))))


def rematch_search(session: Session, search: JobSavedSearch) -> JobMatchSummary:
    """
    Re-evaluates every open posting against one search, enabled or not, and sets last_run_at.

    Raises whatever invalid stored filters or the database raise: the caller asked for this one
    search, so a silent no-op would look like "no matches".
    """
    summary = JobMatchSummary()
    now = utcnow()
    _sync(session, search, _open_postings(session), now, summary)
    search.last_run_at = now
    session.add(search)
    session.commit()
    return summary


def rematch_all(session: Session) -> JobMatchSummary:
    """rematch_search for every enabled search, isolating failures."""
    return _sync_searches(
        session, _enabled_searches(session), lambda: _open_postings(session), mark_run=True
    )


def match_postings(session: Session, posting_ids: list[int]) -> JobMatchSummary:
    """
    Evaluates the given postings against every enabled search, adding and removing match rows.
    Leaves last_run_at alone: this is not a full run of any search.
    """
    if not posting_ids:
        return JobMatchSummary()
    return _sync_searches(
        session,
        _enabled_searches(session),
        lambda: _open_postings(session, posting_ids),
        mark_run=False,
    )


def delete_search(session: Session, search_id: int) -> bool:
    """
    Removes a search and its match rows; SQLite does not enforce the foreign key and can reuse the
    id, so leftover rows would surface under the next search. False when there is no such search.
    """
    search = session.get(JobSavedSearch, search_id)
    if search is None:
        return False
    for match in session.exec(
        select(JobSearchMatch).where(JobSearchMatch.search_id == search_id)
    ):
        session.delete(match)
    session.delete(search)
    session.commit()
    return True


def search_results(
    session: Session,
    search_id: int,
    page: int = 1,
    page_size: int = 50,
    sort: str = "posted",
    unseen_only: bool = False,
) -> tuple[list[tuple[JobSearchMatch, JobPosting, JobBoard, JobCompany]], int]:
    """
    One page of a search's open matches, highest or newest first, unknown values last.

    Args:
        page: 1-based; page_size is clamped to 1..MAX_RESULTS_PAGE.
        sort: posted, first_matched, fit or salary. Salary ignores currency.
        unseen_only: Only matches not yet marked seen.

    Returns:
        (rows, total), where total counts every match the filters allow, not just this page.

    Raises:
        ValueError: for an unknown sort.
    """
    if sort not in _SORTS:
        raise ValueError(f"unknown sort: {sort}")
    page_size = max(1, min(page_size, MAX_RESULTS_PAGE))
    conditions = [
        JobSearchMatch.search_id == search_id,
        col(JobPosting.closed_at).is_(None),
        JobCompany.status != "muted",
    ]
    if unseen_only:
        conditions.append(col(JobSearchMatch.seen_at).is_(None))
    statement = (
        select(JobSearchMatch, JobPosting, JobBoard, JobCompany)
        .join(JobPosting, col(JobPosting.id) == JobSearchMatch.posting_id)
        .join(JobBoard, col(JobBoard.id) == JobPosting.board_id)
        .join(JobCompany, col(JobCompany.id) == JobBoard.company_id)
        .where(*conditions)
    )
    total = session.exec(select(func.count()).select_from(statement.subquery())).one()
    # The id tie-break keeps pages from overlapping when sort values are equal.
    statement = (
        statement.order_by(_SORTS[sort].desc().nulls_last(), col(JobPosting.id).desc())
        .offset((max(1, page) - 1) * page_size)
        .limit(page_size)
    )
    return [tuple(row) for row in session.exec(statement)], total


def mark_seen(session: Session, search_id: int, posting_ids: Optional[list[int]] = None) -> int:
    """
    Marks a search's unseen matches as seen: all of them when posting_ids is None, else only those
    postings (an empty list marks nothing). Returns how many changed.
    """
    statement = select(JobSearchMatch).where(
        JobSearchMatch.search_id == search_id, col(JobSearchMatch.seen_at).is_(None)
    )
    matches = list(session.exec(statement))
    if posting_ids is not None:
        wanted = set(posting_ids)
        matches = [match for match in matches if match.posting_id in wanted]
    now = utcnow()
    for match in matches:
        match.seen_at = now
        session.add(match)
    session.commit()
    return len(matches)
