"""
The company facts store: one JobCompanyFact row per (company, field, source), merged on read.

Sources disagree, so nothing is overwritten across sources: each keeps its own claim, one is chosen
by precedence, and the rest stay visible as alternatives. Every function takes an open Session and
never commits, so a caller can apply one company's refresh atomically.
"""
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from sqlmodel import Session, select

from pipeline.clock import utcnow
from pipeline.db import JobCompany, JobCompanyFact

_log = logging.getLogger(__name__)

_DIRECTORY_FIELDS = ("description", "industry", "hq", "country", "founded_year", "website")
_LISTING_FIELDS = ("is_public", "ticker", "exchange")
_YC_FIELDS = ("yc_batch", "yc_stage", "yc_status", "yc_url", "tags")
_POSTING_FIELDS = (
    "open_postings", "workplace_mix", "remote_policy", "salary_range", "top_skills",
    "top_locations", "departments", "stale_share", "hiring_trend",
)

# Best source first. headcount is ranked by date instead; its order only settles equal dates.
FIELD_SOURCES: dict[str, tuple[str, ...]] = {
    **{name: ("wikidata", "yc") for name in _DIRECTORY_FIELDS},
    **{name: ("wikidata",) for name in _LISTING_FIELDS},
    **{name: ("yc",) for name in _YC_FIELDS},
    **{name: ("postings",) for name in _POSTING_FIELDS},
    "headcount": ("yc", "wikidata"),
}


@dataclass
class Fact:
    """One claim a source makes. value is anything JSON-serializable; as_of is the date the claim
    describes, when the source says."""
    field: str
    value: Any
    source_url: Optional[str] = None
    as_of: Optional[datetime] = None


@dataclass
class ProfileField:
    """The chosen claim for one field. alternatives holds the losing claims, best first."""
    value: Any
    source: str
    source_url: Optional[str]
    as_of: Optional[datetime]
    fetched_at: datetime
    alternatives: list["ProfileField"] = field(default_factory=list)


def set_fact(
    session: Session,
    company_id: int,
    field: str,
    value: Any,
    source: str,
    source_url: Optional[str] = None,
    as_of: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> None:
    """
    Inserts or replaces one source's claim about one company field.

    Args:
        session: An open Session; the caller commits.
        company_id: JobCompany.id.
        field: Profile field name.
        value: Any JSON-serializable value.
        source: Which source claims it.
        source_url: Where the claim can be checked.
        as_of: Date the claim describes.
        now: Fetch time; defaults to utcnow().

    Raises:
        TypeError: value is not JSON-serializable.
    """
    encoded = json.dumps(value)
    row = session.exec(
        select(JobCompanyFact).where(
            JobCompanyFact.company_id == company_id,
            JobCompanyFact.field == field,
            JobCompanyFact.source == source,
        )
    ).first()
    if row is None:
        row = JobCompanyFact(company_id=company_id, field=field, source=source, value=encoded)
    row.value = encoded
    row.source_url = source_url
    row.as_of = as_of
    row.fetched_at = now or utcnow()
    session.add(row)


def replace_source(
    session: Session, company_id: int, source: str, facts: list[Fact], now: Optional[datetime] = None
) -> int:
    """
    Makes facts the whole of what source says about a company. Claims it no longer makes are
    deleted, so a value it stopped stating does not linger.

    Args:
        session: An open Session; the caller commits.
        company_id: JobCompany.id.
        source: Which source is being replaced.
        facts: Everything the source states now; empty removes all of its facts.
        now: Fetch time; defaults to utcnow().

    Returns:
        The number of facts written.

    Raises:
        TypeError: a value is not JSON-serializable.
    """
    now = now or utcnow()
    latest = {fact.field: fact for fact in facts}
    for fact in latest.values():
        set_fact(
            session, company_id, fact.field, fact.value, source,
            source_url=fact.source_url, as_of=fact.as_of, now=now,
        )
    rows = session.exec(
        select(JobCompanyFact).where(
            JobCompanyFact.company_id == company_id, JobCompanyFact.source == source
        )
    ).all()
    for row in rows:
        if row.field not in latest:
            session.delete(row)
    return len(latest)


def _source_rank(name: str, source: str) -> tuple[int, str]:
    order = FIELD_SOURCES.get(name, ())
    return (order.index(source) if source in order else len(order), source)


def _headcount_recency(claim: ProfileField) -> tuple[bool, datetime]:
    # The YC directory is current even though undated; any other undated count may be years old.
    dated = claim.as_of is not None or claim.source == "yc"
    return (dated, datetime.combine((claim.as_of or claim.fetched_at).date(), datetime.min.time()))


def merged_profile(session: Session, company_id: int) -> dict[str, ProfileField]:
    """
    Picks one claim per field for a company.

    Args:
        session: An open Session.
        company_id: JobCompany.id.

    Returns:
        Field name to the winning claim, with the other sources' claims as its alternatives.
        A claim whose stored value is not valid JSON is logged and left out.
    """
    claims: dict[str, list[ProfileField]] = {}
    rows = session.exec(select(JobCompanyFact).where(JobCompanyFact.company_id == company_id)).all()
    for row in rows:
        try:
            value = json.loads(row.value)
        except ValueError as exc:
            _log.warning("company facts: unreadable value skipped: %s", type(exc).__name__)
            continue
        claims.setdefault(row.field, []).append(
            ProfileField(value, row.source, row.source_url, row.as_of, row.fetched_at)
        )

    profile: dict[str, ProfileField] = {}
    for name, found in claims.items():
        found.sort(key=lambda claim: _source_rank(name, claim.source))
        if name == "headcount":
            # Stable, so equal dates keep the source order.
            found.sort(key=_headcount_recency, reverse=True)
        winner = found[0]
        winner.alternatives = found[1:]
        profile[name] = winner
    return profile


def _industry_union(chosen: Optional[ProfileField]) -> Optional[str]:
    """Every source's industry names, so a filter matches whichever wording a source used."""
    if chosen is None:
        return None
    names: dict[str, str] = {}
    for claim in (chosen, *chosen.alternatives):
        for item in claim.value if isinstance(claim.value, list) else [claim.value]:
            if isinstance(item, str) and item.strip():
                names.setdefault(item.strip().casefold(), item.strip())
    return "; ".join(names.values()) or None


def apply_profile(session: Session, company: JobCompany) -> None:
    """
    Copies the merged profile onto the JobCompany columns that lists and filters read.

    Args:
        session: An open Session; the caller commits.
        company: The row to update. A column with no fact is cleared, so removing a wrong match
            also removes what it put there.
    """
    profile = merged_profile(session, company.id)
    for name in ("description", "hq", "headcount", "founded_year", "is_public", "ticker", "yc_batch"):
        setattr(company, name, profile[name].value if name in profile else None)
    company.industry = _industry_union(profile.get("industry"))
    session.add(company)
