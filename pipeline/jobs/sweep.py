"""
Rotating sweep over JobBoardCatalog: looks at a slice of public boards each run and follows only the
ones that have a posting matching an enabled saved search.

Design decisions:

- Never-swept rows come first, then the longest-unswept, so the whole catalog is covered over
  successive runs without keeping a cursor.
- A board with no match writes only its catalog row, so the followed company list and the postings
  table stay limited to what the owner asked for.
- Unstored postings are normalized and judged by the same code as stored ones, so a promotion and the
  later match rows cannot disagree. Fit scores do not exist yet and are ignored.
- Greenhouse, Lever and Ashby return [] for a missing board, so an empty listing is confirmed with
  probe() before it counts as a live board with no jobs.
- One commit per catalog row, before any sleep or fetch, so the SQLite write lock is never held
  across network calls. Matching and parsing also finish before the row's first write.
- Catalog names are unverified, so a promotion never adds a board to a company the owner follows;
  it gets its own catalog company, even under the same name. A muted name still blocks promotion.
"""
import logging
import math
import time
from dataclasses import dataclass
from typing import Callable, Optional

from sqlmodel import col, func, select

from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobBoardCatalog, JobCompany, JobPosting, JobSavedSearch
from pipeline.jobs import jobs_settings
from pipeline.jobs.ats import AtsAdapter, RawPosting, get_adapter
from pipeline.jobs.inventory import (
    _parse_posted_at, normalized_fields, prepare_listing, store_listing, usable_postings,
)
from pipeline.jobs.search import JobSearchFilters, _check_terms, posting_matches
from pipeline.jobs.search_store import _view

_log = logging.getLogger(__name__)

_MAX_FAILURES = 3  # consecutive failures before a row is given up on


@dataclass
class SweepSummary:
    """One sweep_catalog() run."""
    swept: int = 0  # rows whose listing succeeded
    promoted: int = 0  # rows linked to a followed JobBoard
    muted: int = 0  # matching rows left alone because the company is muted
    failed: int = 0  # rows whose listing or storage failed
    marked_dead: int = 0
    skipped_reason: Optional[str] = None  # why the run did nothing


def _enabled_filters(session: "db.Session") -> list[JobSearchFilters]:
    """The readable filters of every enabled saved search."""
    parsed = []
    searches = select(JobSavedSearch).where(col(JobSavedSearch.enabled).is_(True))
    for search in session.exec(searches):
        try:
            parsed.append(JobSearchFilters.model_validate_json(search.filters))
        except ValueError as exc:  # one broken search must not stop the sweep
            _log.warning("jobs sweep: saved search unreadable: %s", type(exc).__name__)
    return parsed


def _sweepable_kinds(session: "db.Session", get_adapter_fn: Callable[[str], AtsAdapter]) -> list[str]:
    """Catalog kinds that have an adapter. The rest are left out of the query so their rows, which
    are never stamped, cannot use up every run's budget."""
    kinds = []
    for kind in session.exec(select(JobBoardCatalog.ats_kind).distinct()):
        try:
            get_adapter_fn(kind)
        except (ValueError, ModuleNotFoundError) as exc:
            _log.warning("jobs sweep: no adapter for a catalog kind: %s", type(exc).__name__)
            continue
        kinds.append(kind)
    return kinds


def _list_board(adapter: AtsAdapter, slug: str) -> Optional[list[RawPosting]]:
    """The board's postings, or None when an empty listing turns out to be a missing board."""
    postings = adapter.list_postings(slug)
    probe = getattr(adapter, "probe", None)
    if not postings and probe is not None and probe(slug) is None:
        return None
    return postings


def _matches(row: JobBoardCatalog, raw: RawPosting, searches: list[JobSearchFilters]) -> bool:
    """Whether any search matches this posting, judged without storing it."""
    # Most postings fail on the title, which needs no parsing.
    searches = [
        filters for filters in searches
        if _check_terms("title", raw.title, filters.title_any, [], filters.title_none) is None
    ]
    if not searches:
        return False
    # Never added to the session: it only carries the parsed columns the matcher reads.
    posting = JobPosting(
        board_id=0, external_id=raw.external_id, title=raw.title, apply_url=raw.url,
        content_hash="", location=raw.location, remote=raw.remote, comp_text=raw.comp_text,
    )
    try:
        for name, value in normalized_fields(raw).items():
            setattr(posting, name, value)
        posting.posted_at = _parse_posted_at(raw.posted_at)
        posting.employment_type = raw.employment_type
        view = _view(
            posting,
            JobBoard(company_id=0, ats_kind=row.ats_kind, board_id=row.slug,
                     resolved_by="catalog", confidence=1.0),
            JobCompany(name=row.name or row.slug, source="catalog"),
        )
        now = utcnow()
        return any(posting_matches(view, filters, now, ignore_fit=True)[0] for filters in searches)
    except Exception as exc:  # one odd posting must never hide the others
        _log.warning("jobs sweep: matching a posting failed: %s", type(exc).__name__)
        return False


def _stamp_swept(session: "db.Session", row: JobBoardCatalog, postings: list[RawPosting]) -> None:
    row.fail_count = 0
    row.open_jobs = len(postings)
    row.last_swept_at = utcnow()
    session.add(row)


def _promote(
    session: "db.Session", row: JobBoardCatalog, postings: list[RawPosting], summary: SweepSummary
) -> None:
    """Follows a matching board, stores its postings and commits, all in one transaction."""
    board = session.exec(
        select(JobBoard).where(JobBoard.ats_kind == row.ats_kind, JobBoard.board_id == row.slug)
    ).first()
    name = (row.name or "").strip() or row.slug
    if board is not None:
        # An existing board already has its company, whatever the catalog calls it.
        candidates = [session.get(JobCompany, board.company_id)]
    else:
        candidates = list(session.exec(
            select(JobCompany).where(func.lower(JobCompany.name) == name.lower())
        ))
    if any(company is not None and company.status == "muted" for company in candidates):
        summary.muted += 1
        _stamp_swept(session, row, postings)
        session.commit()
        return

    listing = prepare_listing(session, board, postings)

    if board is None:
        company = next((c for c in candidates if c.source == "catalog"), None)
        if company is None:
            company = JobCompany(name=name, source="catalog")
        company.last_seen = utcnow()
        session.add(company)
        session.flush()
        board = JobBoard(
            company_id=company.id, ats_kind=row.ats_kind, board_id=row.slug,
            resolved_by="catalog", confidence=1.0, verified_at=utcnow(),
        )
        session.add(board)
        session.flush()
    _stamp_swept(session, row, postings)
    row.promoted_board_id = board.id
    store_listing(session, board, listing)
    summary.promoted += 1


def _record_failure(session: "db.Session", row: JobBoardCatalog, summary: SweepSummary) -> None:
    row.fail_count += 1
    row.last_swept_at = utcnow()
    summary.failed += 1
    if row.fail_count >= _MAX_FAILURES:
        row.dead = True
        summary.marked_dead += 1
    session.add(row)
    session.commit()


def _sweep_row(
    session: "db.Session", row_id: int, searches: list[JobSearchFilters],
    get_adapter_fn: Callable[[str], AtsAdapter], summary: SweepSummary,
) -> None:
    row = session.get(JobBoardCatalog, row_id)
    try:
        postings = _list_board(get_adapter_fn(row.ats_kind), row.slug)
    except Exception as exc:  # one board's adapter failure must never stop the others
        _log.warning("jobs sweep: catalog row %s failed: %s", row_id, type(exc).__name__)
        _record_failure(session, row, summary)
        return
    if postings is None:
        _record_failure(session, row, summary)
        return

    summary.swept += 1
    # Judged first: a change to the row now would be written, and locked, during the parsing.
    if any(_matches(row, raw, searches) for raw in usable_postings(postings)[0]):
        _promote(session, row, postings, summary)
    else:
        _stamp_swept(session, row, postings)
        session.commit()


def sweep_catalog(
    session: "db.Session",
    budget: Optional[int] = None,
    get_adapter_fn: Callable[[str], AtsAdapter] = get_adapter,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> SweepSummary:
    """
    Sweeps the next slice of the board catalog and promotes boards matching a saved search.

    Args:
        session: An open SQLModel Session; committed once per catalog row.
        budget: Most boards to look at; defaults to JOBS_SWEEP_BOARDS_PER_RUN.
        get_adapter_fn: pipeline.jobs.ats.get_adapter-shaped callable. Tests inject a fake.
        sleep_fn: Called between boards with JOBS_SWEEP_DELAY_SECONDS.

    Returns:
        SweepSummary. With no enabled saved search nothing is swept and skipped_reason says so.
    """
    settings = jobs_settings()
    summary = SweepSummary()
    searches = _enabled_filters(session)
    if not searches:
        summary.skipped_reason = "no enabled saved search"
        return summary

    limit = settings.sweep_boards_per_run if budget is None else budget
    delay = settings.sweep_delay_seconds
    if not math.isfinite(delay) or delay < 0:
        delay = 0.0

    row_ids = list(session.exec(
        select(JobBoardCatalog.id)
        .where(
            col(JobBoardCatalog.dead).is_(False),
            col(JobBoardCatalog.promoted_board_id).is_(None),
            col(JobBoardCatalog.ats_kind).in_(_sweepable_kinds(session, get_adapter_fn)),
        )
        .order_by(col(JobBoardCatalog.last_swept_at).asc().nulls_first(), col(JobBoardCatalog.id))
        .limit(max(0, limit))
    ))

    for index, row_id in enumerate(row_ids):
        if index:
            sleep_fn(delay)
        try:
            _sweep_row(session, row_id, searches, get_adapter_fn, summary)
        except Exception as exc:  # a storage failure on one row must never stop the others
            session.rollback()
            _log.warning("jobs sweep: storing catalog row %s failed: %s", row_id, type(exc).__name__)
            # Stamped so the same row is not first in line again next run.
            row = session.get(JobBoardCatalog, row_id)
            row.last_swept_at = utcnow()
            session.add(row)
            session.commit()
            summary.failed += 1

    return summary
