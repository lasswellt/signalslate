"""
Jobs collector routes (docs/_research/2026-09-21_jobs-collector.md), mirroring api.routers.domains.

Design decisions:

- Reads (companies/postings list) query pipeline.db.JobCompany/JobBoard/JobPosting directly with
  sqlmodel select, the same pattern api.routers.domains uses for Domain/DomainSnapshot: none of
  pipeline.jobs.seeds/inventory expose a list function of their own (they're all mutations), so
  there's nothing to call through for a plain filtered read.
- GET /jobs/postings and GET /jobs/postings/count share one filter builder (_posting_filters), so
  a page and its total cannot disagree. The total is its own route rather than a response header,
  which the web client could only read through CORS expose_headers and another request helper.
- The posting routes join JobPosting -> JobBoard -> JobCompany the same way
  pipeline.collectors.jobs._company_by_board does: two follow-up id->row queries and Python dict
  lookups, not a SQL JOIN — no SQL join appears anywhere else in this codebase, so this stays
  consistent with it rather than introducing a new query style for one endpoint.
- Every pipeline.jobs mutation module is imported by module (seeds, resolve, research, ats,
  inventory), never by name, so tests can monkeypatch it at this file's own import site
  (jobs_router.seeds.add_company, jobs_router.resolve.resolve_company, ...) instead of touching
  pipeline.jobs.* or the network/LLM directly.
- POST /jobs/companies/{id}/rescan runs the same per-company resolve step
  (pipeline.jobs.resolve.resolve_company, falling through to pipeline.jobs.research.
  research_company on a miss) and per-board poll step (pipeline.jobs.inventory.poll_board) that
  resolve_pending()/poll_all() run for every pending/resolved row, scoped to just this one
  company/its boards so a rescan reflects instantly rather than waiting for the next scheduled
  jobs_refresh run. research_company (the paid LLM
  step, with web_search/web_fetch tool calls) has no caller-side timeout of its own, so it's run in
  a worker thread with a wall-clock timeout here: one slow/hung research call must never hang this
  request forever. A timeout degrades to "no hit", the same shape research_company itself already
  returns on a call failure — it never surfaces as a 5xx.
- Errors are {code, message} (api.errors.coded), never raw exception text.
- PUT /jobs/companies/{id}/board (by company) and PUT /jobs/boards/{id} (by board) are the manual
  override: it always sets resolved_by="manual",
  confidence=1.0 and a fresh verified_at, on the theory that a human confirming a board by hand is
  the most trustworthy signal available.
"""
import concurrent.futures
import json
import logging
import re
from datetime import timedelta
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, func, select

from api.errors import coded
from api.schemas import ImportBody, ImportOut
from api.serialize import iso_z
from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobCompany, JobPosting
from pipeline.jobs import ats, inbox_seed, inventory, research, resolve, seeds

router = APIRouter(tags=["jobs"])

_log = logging.getLogger(__name__)


# Wall-clock cap on one rescan's research_company() call: web_search/web_fetch tool round-trips can
# be slow, and this endpoint must return in a bounded time even when the LLM step hangs or is slow.
_RESCAN_RESEARCH_TIMEOUT_SECONDS = 25

_rescan_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="jobs-rescan")

# How far back import-inbox scans CollectedItem for job-alert emails, each call. Wide enough to
# catch anything missed by a prior run without re-scanning a whole mailbox's history every click.
_INBOX_IMPORT_WINDOW_DAYS = 30


class BoardOut(BaseModel):
    id: int
    ats_kind: str
    board_id: str
    resolved_by: str
    confidence: float
    verified_at: Optional[str]
    last_polled_at: Optional[str]
    last_error: Optional[str]


class CompanyOut(BaseModel):
    id: int
    name: str
    domain: Optional[str]
    source: str
    status: str
    first_seen: Optional[str]
    last_seen: Optional[str]
    industry: Optional[str]
    hq: Optional[str]
    headcount: Optional[int]
    founded_year: Optional[int]
    is_public: Optional[bool]
    yc_batch: Optional[str]
    profile_match: Optional[str]
    profile_refreshed_at: Optional[str]
    boards: list[BoardOut]


class AddCompanyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    domain: Optional[str] = None


class BoardOverrideBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ats_kind: str
    board_id: str


class PostingOut(BaseModel):
    id: int
    title: str
    location: Optional[str]
    remote: Optional[bool]
    comp_text: Optional[str]
    apply_url: str
    first_seen: Optional[str]
    last_seen: Optional[str]
    closed_at: Optional[str]
    fit_score: Optional[int]
    fit_reason: Optional[str]
    company_id: int
    company_name: str
    ats_kind: str
    posted_at: Optional[str]
    department: Optional[str]
    workplace_type: Optional[str]
    seniority: Optional[str]
    salary_min: Optional[int]
    salary_max: Optional[int]
    salary_currency: Optional[str]
    city: Optional[str]
    country: Optional[str]
    skills: list[str]


class PostingDetailOut(PostingOut):
    # Only on the detail route: descriptions are too large to repeat on every row of a page.
    description_text: Optional[str]


class PostingCountOut(BaseModel):
    total: int


def _board_out(row: JobBoard) -> BoardOut:
    assert row.id is not None  # row came from a select() on the DB, so it always has a primary key
    return BoardOut(
        id=row.id,
        ats_kind=row.ats_kind,
        board_id=row.board_id,
        resolved_by=row.resolved_by,
        confidence=row.confidence,
        verified_at=iso_z(row.verified_at),
        last_polled_at=iso_z(row.last_polled_at),
        last_error=row.last_error,
    )


def _company_out(row: JobCompany, session: Any) -> CompanyOut:
    assert row.id is not None  # row came from a select() on the DB, so it always has a primary key
    boards = session.exec(
        select(JobBoard).where(JobBoard.company_id == row.id).order_by(col(JobBoard.id))
    ).all()
    return CompanyOut(
        id=row.id,
        name=row.name,
        domain=row.domain,
        source=row.source,
        status=row.status,
        first_seen=iso_z(row.first_seen),
        last_seen=iso_z(row.last_seen),
        industry=row.industry,
        hq=row.hq,
        headcount=row.headcount,
        founded_year=row.founded_year,
        is_public=row.is_public,
        yc_batch=row.yc_batch,
        profile_match=row.profile_match,
        profile_refreshed_at=iso_z(row.profile_refreshed_at),
        boards=[_board_out(b) for b in boards],
    )


def _posting_out(row: JobPosting, company_id: int, company_name: str, ats_kind: str) -> PostingOut:
    assert row.id is not None  # row came from a select() on the DB, so it always has a primary key
    return PostingOut(
        id=row.id,
        title=row.title,
        location=row.location,
        remote=row.remote,
        comp_text=row.comp_text,
        apply_url=row.apply_url,
        first_seen=iso_z(row.first_seen),
        last_seen=iso_z(row.last_seen),
        closed_at=iso_z(row.closed_at),
        fit_score=row.fit_score,
        fit_reason=row.fit_reason,
        company_id=company_id,
        company_name=company_name,
        ats_kind=ats_kind,
        posted_at=iso_z(row.posted_at),
        department=row.department,
        workplace_type=row.workplace_type,
        seniority=row.seniority,
        salary_min=row.salary_min,
        salary_max=row.salary_max,
        salary_currency=row.salary_currency,
        city=row.city,
        country=row.country,
        skills=json.loads(row.skills) if row.skills else [],
    )


def _postings_out(session: Any, postings: list[JobPosting]) -> list[PostingOut]:
    """Postings with their company name and ATS kind, looked up once for the whole batch."""
    board_ids = {posting.board_id for posting in postings}
    boards = {row.id: row for row in session.exec(select(JobBoard).where(col(JobBoard.id).in_(board_ids))).all()}
    company_ids = {board.company_id for board in boards.values()}
    companies = {
        row.id: row.name
        for row in session.exec(select(JobCompany).where(col(JobCompany.id).in_(company_ids))).all()
    }

    out: list[PostingOut] = []
    for posting in postings:
        board = boards.get(posting.board_id)
        ats_kind = board.ats_kind if board is not None else ""
        company_id = board.company_id if board is not None else 0
        company_name = companies.get(board.company_id, "") if board is not None else ""
        out.append(_posting_out(posting, company_id, company_name, ats_kind))
    return out


def _posting_filters(
    min_score: Optional[int] = None,
    status: Optional[Literal["open", "closed"]] = None,
    company: Optional[str] = None,
    text: Optional[str] = None,
    remote: Optional[bool] = None,
) -> list[Any]:
    """WHERE clauses for the posting filters: min_score (fit_score >=), status (open = closed_at is
    None), company (substring match against the company name), text (substring match against
    title), remote."""
    conditions: list[Any] = []
    if min_score is not None:
        conditions.append(col(JobPosting.fit_score) >= min_score)
    if status == "open":
        conditions.append(col(JobPosting.closed_at).is_(None))
    elif status == "closed":
        conditions.append(col(JobPosting.closed_at).is_not(None))
    if remote is not None:
        conditions.append(col(JobPosting.remote) == remote)
    if text:
        conditions.append(col(JobPosting.title).contains(text))
    if company:
        company_ids = select(JobCompany.id).where(col(JobCompany.name).contains(company))
        board_ids = select(JobBoard.id).where(col(JobBoard.company_id).in_(company_ids))
        conditions.append(col(JobPosting.board_id).in_(board_ids))
    return conditions


def _research_with_timeout(name: str, domain: Optional[str]):
    """Runs research.research_company() under _RESCAN_RESEARCH_TIMEOUT_SECONDS. A timeout is
    reported the same way research_company() itself reports any other call failure: (None,
    reason)."""
    future = _rescan_executor.submit(research.research_company, name, domain)
    try:
        return future.result(timeout=_RESCAN_RESEARCH_TIMEOUT_SECONDS)
    except concurrent.futures.TimeoutError:
        return None, "timeout"


@router.get("/jobs/companies", response_model=list[CompanyOut])
def list_companies(status: Optional[Literal["active", "muted"]] = None) -> list[CompanyOut]:
    """Every watchlist company, optionally filtered by status (active|muted)."""
    with db.get_session() as session:
        statement = select(JobCompany)
        if status is not None:
            statement = statement.where(JobCompany.status == status)
        rows = session.exec(statement.order_by(col(JobCompany.name))).all()
        return [_company_out(row, session) for row in rows]


@router.post("/jobs/companies", status_code=201, response_model=CompanyOut)
def add_company(body: AddCompanyBody) -> CompanyOut:
    """Manually adds/updates a watchlist company (source="manual")."""
    with db.get_session() as session:
        try:
            row = seeds.add_company(session, body.name, body.domain, source="manual")
        except ValueError as exc:
            raise coded(422, "invalid_company", str(exc)) from None
        session.commit()
        session.refresh(row)
        return _company_out(row, session)


@router.post("/jobs/companies/import", response_model=ImportOut)
def import_companies(body: ImportBody) -> ImportOut:
    """Bulk add_company(source="watchlist") from CSV/plain text, one company (or "name,domain")
    per line."""
    with db.get_session() as session:
        result = seeds.import_csv(session, body.csv)
        session.commit()
        return ImportOut.from_result(result)


@router.post("/jobs/companies/import-yc", response_model=ImportOut)
def import_companies_yc() -> ImportOut:
    """Imports companies from yc-oss's "hiring now" list (source="yc"). Opt-in, best-effort: an
    unreachable/malformed list degrades to an empty ImportOut rather than a 5xx."""
    with db.get_session() as session:
        result = seeds.import_yc(session)
        session.commit()
        return ImportOut.from_result(result)


@router.post("/jobs/companies/import-hn", response_model=ImportOut)
def import_companies_hn() -> ImportOut:
    """Imports companies from HN's latest "Who is hiring" thread (source="hn"). Opt-in,
    best-effort: an unreachable/malformed thread degrades to an empty ImportOut rather than a
    5xx."""
    with db.get_session() as session:
        result = seeds.import_hn(session)
        session.commit()
        return ImportOut.from_result(result)


@router.post("/jobs/companies/import-inbox", response_model=ImportOut)
def import_companies_inbox() -> ImportOut:
    """Imports companies from job-alert emails already collected via the Gmail/M365 collectors
    (source="email"), scanning the last _INBOX_IMPORT_WINDOW_DAYS days of CollectedItem rows.
    Opt-in, best-effort: an unreachable/malformed extraction degrades to an empty ImportOut rather
    than a 5xx, matching import-yc/import-hn."""
    with db.get_session() as session:
        until = utcnow()
        result = inbox_seed.seed_from_inbox(session, until - timedelta(days=_INBOX_IMPORT_WINDOW_DAYS), until)
        session.commit()
        return ImportOut.from_result(result)


@router.post("/jobs/companies/{id}/rescan", response_model=CompanyOut)
def rescan_company(id: int) -> CompanyOut:
    """
    Resolves (when this company has no JobBoard yet) and polls this one company's board(s)
    synchronously, then returns its current resolution state. A resolved board that another company
    already holds is not added, and the company is returned still unresolved. See module docstring
    for why this mirrors resolve_pending()/poll_all() scoped to one company, and how the LLM
    research step is time-bounded.
    """
    with db.get_session() as session:
        company = session.get(JobCompany, id)
        if company is None:
            raise coded(404, "company_not_found", "Company not found")

        boards = session.exec(select(JobBoard).where(JobBoard.company_id == id)).all()
        if not boards:
            result = None
            try:
                result = resolve.resolve_company(company)
                if result is None:
                    result, _reason = _research_with_timeout(company.name, company.domain)
            except Exception as exc:  # one company's resolver failure must never 500 the request
                _log.warning("jobs rescan: resolve failed for company %s: %s", id, type(exc).__name__)
                result = None
            if result is not None:
                board = JobBoard(
                    company_id=id,
                    ats_kind=result.ats_kind,
                    board_id=result.board_id,
                    resolved_by=result.resolved_by,
                    confidence=result.confidence,
                    verified_at=utcnow(),
                )
                session.add(board)
                try:
                    session.commit()
                except IntegrityError as exc:  # UNIQUE(ats_kind, board_id), as in resolve_pending()
                    session.rollback()
                    _log.warning("jobs rescan: company %s board rejected: %s", id, type(exc).__name__)
                else:
                    session.refresh(board)
                    boards = [board]

        for board in boards:
            inventory.poll_board(session, board, ats.get_adapter)

        session.refresh(company)
        return _company_out(company, session)


def _check_override(body: BoardOverrideBody) -> tuple[str, str]:
    """The (kind, board id) to store, or a 422 when the collector could never poll it."""
    kind, board_id = body.ats_kind.strip().lower(), body.board_id.strip()
    if kind not in ats.ADAPTER_KINDS:
        raise coded(422, "unknown_ats_kind", "Not a job board system this collector reads")
    if not board_id:
        raise coded(422, "invalid_board_id", "The board id is empty")
    if kind == "workday":
        parts = [part.strip() for part in board_id.split("|")]
        if len(parts) != 3 or not all(parts) or not re.fullmatch(r"wd\d+", parts[1]):
            # Anything else would be stored, polled, and read as a board with no jobs.
            raise coded(422, "invalid_board_id", "A Workday board id has three parts: tenant|wdN|site")
        board_id = "|".join(parts)
    return kind, board_id


def _store_override(session: Any, row: JobBoard, body: BoardOverrideBody) -> BoardOut:
    kind, board_id = _check_override(body)
    holder = session.exec(
        select(JobBoard).where(JobBoard.ats_kind == kind, JobBoard.board_id == board_id)
    ).first()
    if holder is not None and holder.id != row.id:
        whose = "This company" if holder.company_id == row.company_id else "Another company"
        raise coded(409, "board_taken", f"{whose} already follows this board")
    if row.id is not None and (row.ats_kind, row.board_id) != (kind, board_id):
        # The row now points at a different board: the old one's error and jobs are not its own.
        # Without this they would stay open under the new system's name until three polls missed them.
        now = utcnow()
        row.last_error = None
        row.last_polled_at = None
        for posting in session.exec(
            select(JobPosting).where(JobPosting.board_id == row.id, col(JobPosting.closed_at).is_(None))
        ):
            posting.closed_at = now
            session.add(posting)
    row.ats_kind, row.board_id = kind, board_id
    row.resolved_by = "manual"
    row.confidence = 1.0
    row.verified_at = utcnow()
    session.add(row)
    try:
        session.commit()
    except IntegrityError:  # another request took the board between the check and the commit
        session.rollback()
        raise coded(409, "board_taken", "Another company already follows this board") from None
    session.refresh(row)
    return _board_out(row)


@router.put("/jobs/boards/{id}", response_model=BoardOut)
def override_board(id: int, body: BoardOverrideBody) -> BoardOut:
    """Manual override of a resolved board's ats_kind/board_id, always stamped
    resolved_by="manual", confidence=1.0 and a fresh verified_at. `id` is a board's id; to set a
    company's board without knowing it, use PUT /jobs/companies/{id}/board."""
    with db.get_session() as session:
        row = session.get(JobBoard, id)
        if row is None:
            raise coded(404, "board_not_found", "Board not found")
        return _store_override(session, row, body)


@router.put("/jobs/companies/{id}/board", response_model=BoardOut)
def set_company_board(id: int, body: BoardOverrideBody) -> BoardOut:
    """Sets the company's job board by hand: its first board is changed, or one is created when it
    has none. Stamped resolved_by="manual", confidence=1.0."""
    with db.get_session() as session:
        if session.get(JobCompany, id) is None:
            raise coded(404, "company_not_found", "Company not found")
        row = session.exec(
            select(JobBoard).where(JobBoard.company_id == id).order_by(col(JobBoard.id))
        ).first()
        if row is None:
            _check_override(body)  # before a row with placeholder values exists
            row = JobBoard(
                company_id=id, ats_kind=body.ats_kind, board_id=body.board_id,
                resolved_by="manual", confidence=1.0,
            )
        return _store_override(session, row, body)


@router.get("/jobs/postings", response_model=list[PostingOut])
def list_postings(
    conditions: list[Any] = Depends(_posting_filters),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    sort: Literal["last_seen", "first_seen", "fit"] = "last_seen",
    descending: bool = True,
) -> list[PostingOut]:
    """One page of postings matching the filters (see _posting_filters), most recently seen first.

    Sorting happens here, not in the client: the client holds one page, so a client-side sort would
    order that page only and the best fits could sit on a page the user never opens.
    """
    with db.get_session() as session:
        key = {
            "last_seen": col(JobPosting.last_seen),
            "first_seen": col(JobPosting.first_seen),
            "fit": col(JobPosting.fit_score),
        }[sort]
        order = [key.desc() if descending else key.asc()]
        if sort == "fit":
            # Unscored postings go last in either direction; equal scores list the newest first.
            order = [col(JobPosting.fit_score).is_(None), *order, col(JobPosting.first_seen).desc()]
        # id breaks ties (a whole poll shares one timestamp), keeping pages stable.
        statement = select(JobPosting).where(*conditions).order_by(*order, col(JobPosting.id).desc())
        postings = session.exec(statement.offset(offset).limit(limit)).all()
        return _postings_out(session, list(postings))


@router.get("/jobs/postings/count", response_model=PostingCountOut)
def count_postings(conditions: list[Any] = Depends(_posting_filters)) -> PostingCountOut:
    """How many postings match the same filters as GET /jobs/postings, across all pages."""
    with db.get_session() as session:
        total = session.exec(select(func.count()).select_from(JobPosting).where(*conditions)).one()
        return PostingCountOut(total=total)


@router.get("/jobs/postings/{id}", response_model=PostingDetailOut)
def get_posting(id: Annotated[int, Path(ge=1, le=2**63 - 1)]) -> PostingDetailOut:
    """One posting with its plain-text description."""
    with db.get_session() as session:
        row = session.get(JobPosting, id)
        if row is None:
            raise coded(404, "posting_not_found", "Posting not found")
        [out] = _postings_out(session, [row])
        return PostingDetailOut(**out.model_dump(), description_text=row.description_text)
