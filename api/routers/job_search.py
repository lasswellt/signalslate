"""
Saved-search routes: CRUD, run now, paged results and mark-seen over pipeline.jobs.search_store,
plus what the search editor needs: filter preview, place and skill lookups, and the board catalog.

Design decisions:

- Creating or editing a search rematches it in the same request, so it lists stored postings at
  once instead of staying empty until the next daily run.
- Match and unseen counts skip closed postings, the same as the results page: search_store keeps
  their match rows so a reopened posting does not come back as new.
- A preview runs while the owner edits, so it evaluates only the newest postings, up to a fixed
  number, and says when it left some out.
- A catalog import runs on a single worker thread: two at once would collide on the catalog's
  unique key, and the request stops waiting after a fixed time while the import carries on.
  A request arriving while one runs waits on that run instead of queueing another.
"""
import concurrent.futures
import json
import logging
import threading
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Path, Query, Response
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import case, func
from sqlmodel import Session, col, select

from api.errors import coded
from api.serialize import iso_z
from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import (
    JobBoard,
    JobBoardCatalog,
    JobCompany,
    JobPosting,
    JobSavedSearch,
    JobSearchMatch,
)
from pipeline.jobs.catalog import import_catalog
from pipeline.jobs.geo import suggest_places
from pipeline.jobs.search import JobSearchFilters, posting_matches
from pipeline.jobs.search_store import (
    MAX_RESULTS_PAGE,
    _open_postings,
    _view,
    delete_search,
    mark_seen,
    rematch_search,
    search_results,
)
from pipeline.jobs.skills import _SKILLS_PATH

_log = logging.getLogger(__name__)

_PREVIEW_SIZE = 25
_PREVIEW_MAX_EVALUATED = 5000
_IMPORT_TIMEOUT_SECONDS = 60
_import_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="jobs-catalog"
)
_import_lock = threading.Lock()
_import_future: Optional[concurrent.futures.Future] = None

# A larger id overflows SQLite's integer and would surface as a 500.
SearchId = Annotated[int, Path(ge=1, le=2**63 - 1)]

router = APIRouter(tags=["job-search"])


class SavedSearchBody(BaseModel):
    """The whole editable search: PUT replaces it, so an omitted field returns to its default."""
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    filters: JobSearchFilters = JobSearchFilters()
    enabled: bool = True
    notify: bool = False


class SavedSearchOut(BaseModel):
    id: int
    name: str
    filters: dict
    enabled: bool
    notify: bool
    created_at: Optional[str]
    updated_at: Optional[str]
    last_run_at: Optional[str]
    match_count: int
    unseen_count: int


class SearchRunOut(BaseModel):
    added: int
    removed: int
    failed: int


class SearchResultOut(BaseModel):
    id: int  # the posting's id
    title: str
    company_name: str
    ats_kind: str
    location: Optional[str]
    remote: Optional[bool]
    workplace_type: Optional[str]
    employment_type: Optional[str]
    seniority: Optional[str]
    department: Optional[str]
    country: Optional[str]
    city: Optional[str]
    comp_text: Optional[str]
    salary_min: Optional[int]
    salary_max: Optional[int]
    salary_currency: Optional[str]
    salary_period: Optional[str]
    skills: list[str]
    apply_url: str
    posted_at: Optional[str]
    first_seen: Optional[str]
    fit_score: Optional[int]
    fit_reason: Optional[str]
    first_matched_at: Optional[str]
    seen_at: Optional[str]


class SearchResultsOut(BaseModel):
    items: list[SearchResultOut]
    total: int
    page: int
    page_size: int


class MarkSeenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    posting_ids: Optional[list[int]] = None  # None marks every match of the search


class MarkSeenOut(BaseModel):
    marked: int


class PreviewOut(BaseModel):
    items: list[SearchResultOut]  # newest first; first_matched_at and seen_at are always null
    total: int  # matches among the evaluated postings
    capped: bool = False  # older open postings were not evaluated, so total may be too low


class PlaceOut(BaseModel):
    city: Optional[str]
    region: Optional[str]
    country: Optional[str]
    lat: Optional[float]
    lon: Optional[float]
    geoname_id: Optional[int]


class SkillOut(BaseModel):
    name: str
    category: str


class CatalogKindOut(BaseModel):
    ats_kind: str
    total: int
    swept: int
    promoted: int
    dead: int


class CatalogOut(BaseModel):
    kinds: list[CatalogKindOut]
    last_imported_at: Optional[str]


class CatalogImportOut(BaseModel):
    added: int
    updated: int
    skipped: int
    failed_kinds: list[str]


def _require(session: Session, search_id: int) -> JobSavedSearch:
    search = session.get(JobSavedSearch, search_id)
    if search is None:
        raise coded(404, "search_not_found", "No such saved search")
    return search


def _counts(session: Session) -> dict[int, tuple[int, int]]:
    """search id -> (open matches, unseen open matches). count(seen_at) counts only the seen ones."""
    statement = (
        select(
            JobSearchMatch.search_id,
            func.count(),
            func.count() - func.count(col(JobSearchMatch.seen_at)),
        )
        .join(JobPosting, col(JobPosting.id) == JobSearchMatch.posting_id)
        .join(JobBoard, col(JobBoard.id) == JobPosting.board_id)
        .join(JobCompany, col(JobCompany.id) == JobBoard.company_id)
        # Same visibility rule as search_store.search_results, so the badge equals the list length.
        .where(col(JobPosting.closed_at).is_(None), JobCompany.status != "muted")
        .group_by(col(JobSearchMatch.search_id))
    )
    return {search_id: (matches, unseen) for search_id, matches, unseen in session.exec(statement)}


def _search_out(search: JobSavedSearch, counts: dict[int, tuple[int, int]]) -> SavedSearchOut:
    assert search.id is not None  # loaded from the DB
    matches, unseen = counts.get(search.id, (0, 0))
    return SavedSearchOut(
        id=search.id,
        name=search.name,
        filters=json.loads(search.filters),
        enabled=search.enabled,
        notify=search.notify,
        created_at=iso_z(search.created_at),
        updated_at=iso_z(search.updated_at),
        last_run_at=iso_z(search.last_run_at),
        match_count=matches,
        unseen_count=unseen,
    )


def _result_out(
    match: Optional[JobSearchMatch], posting: JobPosting, board: JobBoard, company: JobCompany
) -> SearchResultOut:
    assert posting.id is not None  # loaded from the DB
    return SearchResultOut(
        id=posting.id,
        title=posting.title,
        company_name=company.name,
        ats_kind=board.ats_kind,
        location=posting.location,
        remote=posting.remote,
        workplace_type=posting.workplace_type,
        employment_type=posting.employment_type,
        seniority=posting.seniority,
        department=posting.department,
        country=posting.country,
        city=posting.city,
        comp_text=posting.comp_text,
        salary_min=posting.salary_min,
        salary_max=posting.salary_max,
        salary_currency=posting.salary_currency,
        salary_period=posting.salary_period,
        skills=json.loads(posting.skills) if posting.skills else [],
        apply_url=posting.apply_url,
        posted_at=iso_z(posting.posted_at),
        first_seen=iso_z(posting.first_seen),
        fit_score=posting.fit_score,
        fit_reason=posting.fit_reason,
        first_matched_at=iso_z(match.first_matched_at) if match else None,
        seen_at=iso_z(match.seen_at) if match else None,
    )


@router.get("/jobs/searches", response_model=list[SavedSearchOut])
def list_searches() -> list[SavedSearchOut]:
    with db.get_session() as session:
        counts = _counts(session)
        searches = session.exec(select(JobSavedSearch).order_by(col(JobSavedSearch.id))).all()
        return [_search_out(search, counts) for search in searches]


@router.post("/jobs/searches", status_code=201, response_model=SavedSearchOut)
def create_search(body: SavedSearchBody) -> SavedSearchOut:
    with db.get_session() as session:
        search = JobSavedSearch(
            name=body.name,
            filters=body.filters.model_dump_json(),
            enabled=body.enabled,
            notify=body.notify,
        )
        session.add(search)
        session.commit()
        rematch_search(session, search)
        return _search_out(search, _counts(session))


@router.post("/jobs/searches/preview", response_model=PreviewOut)
def preview_search(filters: JobSearchFilters) -> PreviewOut:
    now = utcnow()
    # Ids first, so sorting every open posting does not drag the descriptions along.
    newest_ids = (
        select(JobPosting.id)
        .join(JobBoard, col(JobBoard.id) == JobPosting.board_id)
        .join(JobCompany, col(JobCompany.id) == JobBoard.company_id)
        # Same visibility rule as _open_postings, so hidden postings take up no room under the cap.
        .where(col(JobPosting.closed_at).is_(None), JobCompany.status != "muted")
        .order_by(
            func.coalesce(JobPosting.posted_at, JobPosting.first_seen).desc(),
            col(JobPosting.id).desc(),
        )
        .limit(_PREVIEW_MAX_EVALUATED + 1)  # one extra shows whether any were left out
    )
    with db.get_session() as session:
        posting_ids = list(session.exec(newest_ids))
        matched = []
        for row in _open_postings(session, posting_ids[:_PREVIEW_MAX_EVALUATED]):
            try:
                if posting_matches(_view(*row), filters, now)[0]:
                    matched.append(row)
            except Exception as exc:  # noqa: BLE001 - one bad row must not stop the rest
                _log.warning("previewing a posting failed: %s", type(exc).__name__)
        # The results page's default order, so the sample is what saving would show first.
        matched.sort(key=lambda row: (row[0].posted_at or row[0].first_seen, row[0].id), reverse=True)
        return PreviewOut(
            items=[_result_out(None, *row) for row in matched[:_PREVIEW_SIZE]],
            total=len(matched),
            capped=len(posting_ids) > _PREVIEW_MAX_EVALUATED,
        )


@router.get("/jobs/places", response_model=list[PlaceOut])
def list_places(q: str = Query("", max_length=100)) -> list[PlaceOut]:
    return [PlaceOut.model_validate(place, from_attributes=True) for place in suggest_places(q, 10)]


@router.get("/jobs/skills", response_model=list[SkillOut])
def list_skills() -> list[SkillOut]:
    return [SkillOut(**skill) for skill in json.loads(_SKILLS_PATH.read_text(encoding="utf-8"))]


@router.get("/jobs/catalog", response_model=CatalogOut)
def catalog_status() -> CatalogOut:
    statement = (
        select(
            JobBoardCatalog.ats_kind,
            func.count(),
            func.count(col(JobBoardCatalog.last_swept_at)),
            func.count(col(JobBoardCatalog.promoted_board_id)),
            func.sum(case((col(JobBoardCatalog.dead), 1), else_=0)),
        )
        .group_by(col(JobBoardCatalog.ats_kind))
        .order_by(col(JobBoardCatalog.ats_kind))
    )
    with db.get_session() as session:
        kinds = [
            CatalogKindOut(ats_kind=kind, total=total, swept=swept, promoted=promoted, dead=dead)
            for kind, total, swept, promoted, dead in session.exec(statement)
        ]
        last = session.exec(select(func.max(JobBoardCatalog.last_seen_at))).one()
        return CatalogOut(kinds=kinds, last_imported_at=iso_z(last))


def _run_import():
    # The session is opened here because it must not cross threads.
    with db.get_session() as session:
        return import_catalog(session)


def _current_import() -> concurrent.futures.Future:
    """The running import, starting one only when none is."""
    global _import_future
    with _import_lock:
        if _import_future is None or _import_future.done():
            _import_future = _import_executor.submit(_run_import)
        return _import_future


@router.post("/jobs/catalog/import", response_model=CatalogImportOut)
def import_board_catalog() -> CatalogImportOut:
    future = _current_import()
    try:
        summary = future.result(timeout=_IMPORT_TIMEOUT_SECONDS)
    except concurrent.futures.TimeoutError:
        raise coded(
            504, "catalog_import_timeout", "Import is still running; check the catalog later"
        )
    if summary.skipped_reason:
        raise coded(409, "catalog_import_running", "The daily run is importing the catalog now; try again shortly")
    return CatalogImportOut.model_validate(summary, from_attributes=True)


@router.get("/jobs/searches/{id}", response_model=SavedSearchOut)
def get_search(id: SearchId) -> SavedSearchOut:
    with db.get_session() as session:
        return _search_out(_require(session, id), _counts(session))


@router.put("/jobs/searches/{id}", response_model=SavedSearchOut)
def update_search(id: SearchId, body: SavedSearchBody) -> SavedSearchOut:
    with db.get_session() as session:
        search = _require(session, id)
        search.name = body.name
        search.filters = body.filters.model_dump_json()
        search.enabled = body.enabled
        search.notify = body.notify
        search.updated_at = utcnow()
        session.add(search)
        session.commit()
        rematch_search(session, search)
        return _search_out(search, _counts(session))


@router.delete("/jobs/searches/{id}", status_code=204, response_class=Response)
def remove_search(id: SearchId) -> None:
    with db.get_session() as session:
        if not delete_search(session, id):
            raise coded(404, "search_not_found", "No such saved search")


@router.post("/jobs/searches/{id}/run", response_model=SearchRunOut)
def run_search(id: SearchId) -> SearchRunOut:
    with db.get_session() as session:
        summary = rematch_search(session, _require(session, id))
        return SearchRunOut(added=summary.added, removed=summary.removed, failed=summary.failed)


@router.get("/jobs/searches/{id}/results", response_model=SearchResultsOut)
def list_results(
    id: SearchId,
    page: int = Query(1, ge=1, le=1_000_000),  # bounded so the SQL OFFSET cannot overflow
    page_size: int = Query(50, ge=1, le=MAX_RESULTS_PAGE),
    sort: Literal["posted", "first_matched", "fit", "salary"] = "posted",
    unseen: bool = False,
) -> SearchResultsOut:
    with db.get_session() as session:
        _require(session, id)
        rows, total = search_results(session, id, page, page_size, sort, unseen)
        return SearchResultsOut(
            items=[_result_out(*row) for row in rows], total=total, page=page, page_size=page_size
        )


@router.post("/jobs/searches/{id}/seen", response_model=MarkSeenOut)
def mark_search_seen(id: SearchId, body: Optional[MarkSeenBody] = None) -> MarkSeenOut:
    with db.get_session() as session:
        _require(session, id)
        return MarkSeenOut(marked=mark_seen(session, id, body.posting_ids if body else None))
