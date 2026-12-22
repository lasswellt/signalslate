"""
Company profile routes: read one company's merged profile, refresh it now, and correct which
Wikidata entity it was matched to.

Design decisions:

- A refresh runs inside the request: one company is a handful of calls. A source that is down
  leaves its stored facts alone, so the response is always the current profile, never a 5xx.
- The facts of a replaced Wikidata entity are deleted here, before the refresh. The refresh compares
  the stored id with the one it looked up, and by then the stored id is already the owner's.
- The owner's correction is committed before the refresh, which rolls back when it fails.
- Both mutations rematch every saved search, since searches filter on the company columns.
"""
import logging
import time
from datetime import datetime
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Path
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlmodel import Session, col, func, select

from api.errors import coded
from api.serialize import iso_z
from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobCompany, JobCompanyFact, JobCompanyNews, JobCompanyStat
from pipeline.jobs import jobs_settings
from pipeline.jobs.ats import fetch_json
from pipeline.jobs.company import company_host
from pipeline.jobs.company.facts import ProfileField, apply_profile, merged_profile, replace_source
from pipeline.jobs.company.refresh import _load_yc, refresh_company
from pipeline.jobs.search_store import rematch_all

_log = logging.getLogger(__name__)

# Read when a route runs, not bound as a default argument, so tests can replace it.
_fetch = fetch_json

_NEWS_LIMIT = 20
_STAT_WEEKS = 26

# A larger id overflows SQLite's integer and would surface as a 500.
CompanyId = Annotated[int, Path(ge=1, le=2**63 - 1)]

router = APIRouter(tags=["job-companies"])


class ProfileCompanyOut(BaseModel):
    id: int
    name: str
    domain: Optional[str]
    source: str
    status: str


class ProfileMatchOut(BaseModel):
    method: Optional[str]
    wikidata_id: Optional[str]


class ProfileClaimOut(BaseModel):
    value: Any
    source: str
    source_url: Optional[str]
    as_of: Optional[str]
    fetched_at: Optional[str]


class ProfileFieldOut(ProfileClaimOut):
    alternatives: list[ProfileClaimOut]


class CompanyNewsOut(BaseModel):
    title: str
    url: str
    discussion_url: Optional[str]
    source: str
    published_at: Optional[str]
    points: Optional[int]


class CompanyStatOut(BaseModel):
    week_start: str
    open_postings: int


class CompanyProfileOut(BaseModel):
    company: ProfileCompanyOut
    match: ProfileMatchOut
    refreshed_at: Optional[str]
    looked_up: bool  # the sources were asked at least once, whatever they answered
    fields: dict[str, ProfileFieldOut]
    news: list[CompanyNewsOut]
    stats: list[CompanyStatOut]


class ProfileMatchBody(BaseModel):
    """wikidata_id has no default: null deletes facts, so it has to be sent on purpose."""
    model_config = ConfigDict(extra="forbid")

    wikidata_id: Optional[Annotated[str, StringConstraints(pattern=r"^Q[1-9][0-9]{0,11}$")]]


def _get_company(session: Session, company_id: int) -> JobCompany:
    company = session.get(JobCompany, company_id)
    if company is None:
        raise coded(404, "company_not_found", "Company not found")
    return company


def _claim(claim: ProfileField) -> dict[str, Any]:
    return {
        "value": claim.value,
        "source": claim.source,
        "source_url": claim.source_url,
        "as_of": iso_z(claim.as_of),
        "fetched_at": iso_z(claim.fetched_at),
    }


def _facts_fetched_at(session: Session, company_id: int) -> Optional[datetime]:
    """When an outside source last supplied a fact. JobCompany.profile_refreshed_at is no substitute:
    it is a scheduling stamp, back-dated after a failed attempt."""
    return session.exec(
        select(func.max(JobCompanyFact.fetched_at)).where(
            JobCompanyFact.company_id == company_id, JobCompanyFact.source != "postings"
        )
    ).one()


def _profile_out(session: Session, company: JobCompany) -> CompanyProfileOut:
    assert company.id is not None  # loaded from the DB, so it always has a primary key
    news = session.exec(
        select(JobCompanyNews)
        .where(JobCompanyNews.company_id == company.id)
        .order_by(col(JobCompanyNews.published_at).desc(), col(JobCompanyNews.id).desc())
        .limit(_NEWS_LIMIT)
    ).all()
    newest_weeks = session.exec(
        select(JobCompanyStat)
        .where(JobCompanyStat.company_id == company.id)
        .order_by(col(JobCompanyStat.week_start).desc())
        .limit(_STAT_WEEKS)
    ).all()
    return CompanyProfileOut(
        company=ProfileCompanyOut(
            id=company.id, name=company.name, domain=company.domain,
            source=company.source, status=company.status,
        ),
        match=ProfileMatchOut(method=company.profile_match, wikidata_id=company.wikidata_id),
        refreshed_at=iso_z(_facts_fetched_at(session, company.id)),
        looked_up=company.profile_refreshed_at is not None,
        fields={
            name: ProfileFieldOut(
                **_claim(chosen),
                alternatives=[ProfileClaimOut(**_claim(other)) for other in chosen.alternatives],
            )
            for name, chosen in merged_profile(session, company.id).items()
        },
        news=[
            CompanyNewsOut(
                title=row.title, url=row.url, discussion_url=row.discussion_url, source=row.source,
                published_at=iso_z(row.published_at), points=row.points,
            )
            for row in news
        ],
        stats=[
            CompanyStatOut(week_start=row.week_start, open_postings=row.open_postings)
            for row in reversed(newest_weeks)
        ],
    )


# The directory is one large file for every company; a click on Refresh should not download it
# again. Keyed on the fetch function so a replaced one never reads another's copy.
_YC_CACHE_SECONDS = 3600.0
_yc_cache: tuple[object, float, object] | None = None


def _yc_directory():
    global _yc_cache
    if _yc_cache is not None and _yc_cache[0] is _fetch and time.monotonic() - _yc_cache[1] < _YC_CACHE_SECONDS:
        return _yc_cache[2]
    try:
        directory = _load_yc(_fetch)
    except Exception as exc:  # the other sources do not need the directory
        _log.warning("company profile: yc directory failed: %s", type(exc).__name__)
        return None
    if directory is not None:
        _yc_cache = (_fetch, time.monotonic(), directory)
    return directory


def _refresh_and_rematch(session: Session, company: JobCompany) -> None:
    sources = jobs_settings().profile_sources
    directory = _yc_directory() if "yc" in sources else None
    refresh_company(
        session, company, sources=sources, yc_directory=directory, now=utcnow(), fetch_fn=_fetch
    )
    rematch_all(session)


@router.get("/jobs/companies/{id}/profile", response_model=CompanyProfileOut)
def get_profile(id: CompanyId) -> CompanyProfileOut:
    """One company's profile, each value with the source it came from and the claims it beat."""
    with db.get_session() as session:
        return _profile_out(session, _get_company(session, id))


@router.post("/jobs/companies/{id}/profile/refresh", response_model=CompanyProfileOut)
def refresh_profile(id: CompanyId) -> CompanyProfileOut:
    """Asks every enabled source about this company now and returns the resulting profile."""
    with db.get_session() as session:
        company = _get_company(session, id)
        _refresh_and_rematch(session, company)
        return _profile_out(session, company)


@router.put("/jobs/companies/{id}/profile/match", response_model=CompanyProfileOut)
def set_profile_match(id: CompanyId, body: ProfileMatchBody) -> CompanyProfileOut:
    """Sets the company's Wikidata entity by hand, or with null records that it has none, then
    refreshes."""
    with db.get_session() as session:
        company = _get_company(session, id)
        # Confirming the stored entity keeps its facts: the sources may be down right now.
        if body.wikidata_id is None or body.wikidata_id != company.wikidata_id:
            replace_source(session, id, "wikidata", [])
            if company_host(company.domain) is None:
                # Without a domain, the YC row was found through the old entity's website.
                replace_source(session, id, "yc", [])
        company.wikidata_id = body.wikidata_id
        company.profile_match = "manual" if body.wikidata_id else "none"
        apply_profile(session, company)
        session.commit()
        if body.wikidata_id is None:
            # A removal is final, so saved searches follow it now; the refresh can take a while.
            # A new entity waits for its facts: rematching in between would drop the company's
            # matches and bring them back as unseen.
            rematch_all(session)
        _refresh_and_rematch(session, company)
        return _profile_out(session, company)
