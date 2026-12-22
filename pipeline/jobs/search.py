"""
Saved-search filters and the one matcher that judges a posting against them.

Design decisions:

- posting_matches() takes a plain view, not an ORM row, so stored postings and not-yet-stored sweep
  results are judged by the same code.
- Unknown beats wrong (see normalize.py): a field the posting does not state never hides it.
  Location and salary have their own include_unknown_* flags because the owner cares about those.
- Every set filter must pass; the entries inside one "any" list or in `locations` are alternatives.
"""
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from pipeline.jobs import slug_candidates
from pipeline.jobs.geo import haversine_km
from pipeline.jobs.skills import _catalog, extract_skills

Workplace = Literal["remote", "hybrid", "onsite"]
Seniority = Literal[
    "intern", "junior", "mid", "senior", "staff", "principal", "manager", "director", "vp",
    "executive",
]
# Bounds on user input: every term is compiled into a regex and run against every open posting.
_Text = Annotated[str, StringConstraints(max_length=200)]
_MAX_ENTRIES = 100


class JobSearchLocation(BaseModel):
    """A place and the radius around it. `country` lets a posting that names only another country
    be ruled out even though it has no coordinates."""
    model_config = ConfigDict(extra="forbid")

    label: _Text
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(ge=-180, le=180, allow_inf_nan=False)
    # Infinity would be stored as null and break the saved row; 20040 km is half the equator.
    radius_km: float = Field(gt=0, le=20040, allow_inf_nan=False)
    country: Optional[_Text] = None  # ISO 3166 alpha-2


class JobSearchFilters(BaseModel):
    """One saved search's filters. Unknown keys are rejected so a typo cannot silently widen a
    search.

    Company filters read the stored company profile. During the sweep a catalog board that is not
    yet a company has no company data, so they see unknown values: yc_only never promotes a board,
    and the others promote only when include_unknown_company is true."""
    model_config = ConfigDict(extra="forbid")

    title_any: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    title_all: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    title_none: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    keywords_any: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    keywords_all: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    keywords_none: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    skills_any: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    skills_all: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    locations: list[JobSearchLocation] = Field(default=[], max_length=_MAX_ENTRIES)
    countries: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    workplace: list[Workplace] = Field(default=[], max_length=_MAX_ENTRIES)
    include_unknown_location: bool = True
    seniority: list[Seniority] = Field(default=[], max_length=_MAX_ENTRIES)
    salary_min: Optional[int] = Field(default=None, ge=0)
    salary_currency: _Text = "USD"
    include_unknown_salary: bool = True
    posted_within_days: Optional[int] = Field(default=None, ge=1, le=3650)
    employment_types: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    companies_none: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    ats_kinds: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    min_fit_score: Optional[int] = Field(default=None, ge=0, le=100)
    industries_any: list[_Text] = Field(default=[], max_length=_MAX_ENTRIES)
    headcount_min: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    headcount_max: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    company_public: Optional[bool] = None
    yc_only: bool = False
    founded_after: Optional[int] = Field(
        default=None, ge=1800, le=2100,
        description="Inclusive: keeps companies founded in this year or later.",
    )
    include_unknown_company: bool = True

    @model_validator(mode="after")
    def _headcount_range_is_ordered(self) -> "JobSearchFilters":
        low, high = self.headcount_min, self.headcount_max
        if low is not None and high is not None and low > high:
            raise ValueError("headcount_min must not exceed headcount_max")
        return self


@dataclass
class PostingView:
    """What the matcher reads. Names follow JobPosting's columns; ats_kind comes from the board the
    posting belongs to and the company_* fields from that board's company."""
    title: str
    company_name: Optional[str] = None
    ats_kind: Optional[str] = None
    description_text: Optional[str] = None
    skills: Union[str, list[str], None] = None  # list, or the column's JSON text
    remote: Optional[bool] = None
    workplace_type: Optional[str] = None
    employment_type: Optional[str] = None
    seniority: Optional[str] = None
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    salary_currency: Optional[str] = None
    country: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    locations_json: Optional[str] = None
    posted_at: Optional[datetime] = None
    first_seen: Optional[datetime] = None
    fit_score: Optional[int] = None
    company_industry: Optional[str] = None
    company_headcount: Optional[int] = None
    company_founded_year: Optional[int] = None
    company_is_public: Optional[bool] = None
    company_yc_batch: Optional[str] = None


def _squash(value: str) -> str:
    """"Full-time", "FullTime" and "full_time" compare equal."""
    return re.sub(r"[\W_]+", "", value.casefold())


# Boards name the same employment type differently (Ashby says "Intern", others "Internship").
_EMPLOYMENT_ALIASES = {"intern": "internship", "temp": "temporary", "contractor": "contract"}


def _employment_key(value: str) -> str:
    key = _squash(value)
    return _EMPLOYMENT_ALIASES.get(key, key)


def _has_term(text: str, term: str) -> bool:
    """A quoted term must appear as a contiguous phrase; otherwise every word of it must appear
    somewhere, on word boundaries. A blank term matches nothing."""
    term = term.strip()
    if len(term) > 1 and term.startswith('"') and term.endswith('"'):
        parts = [r"\s+".join(re.escape(word) for word in term[1:-1].split())]
    else:
        parts = [re.escape(word) for word in term.split()]
    # "+" and "#" belong to a name, so "C" does not match "C++" or "C#".
    return any(parts) and all(
        re.search(rf"(?<!\w){part}(?![\w+#])", text, re.IGNORECASE) for part in parts
    )


def _terms(values: list[str]) -> list[str]:
    """Drops blank entries, which would otherwise make a filter nothing can satisfy."""
    return [value for value in values if value.strip().strip('"').strip()]


def _check_terms(
    name: str, text: str, any_of: list[str], all_of: list[str], none_of: list[str]
) -> Optional[str]:
    """The name of the failing filter, or None."""
    any_of = _terms(any_of)
    if any_of and not any(_has_term(text, term) for term in any_of):
        return f"{name}_any"
    if not all(_has_term(text, term) for term in _terms(all_of)):
        return f"{name}_all"
    if any(_has_term(text, term) for term in _terms(none_of)):
        return f"{name}_none"
    return None


def _check_skills(view: PostingView, filters: JobSearchFilters, text: str) -> Optional[str]:
    any_of, all_of = _terms(filters.skills_any), _terms(filters.skills_all)
    if not any_of and not all_of:
        return None
    stored = view.skills
    if isinstance(stored, str):
        stored = json.loads(stored)
    if stored is None:
        stored = extract_skills(text)
    have = {skill.casefold() for skill in stored}
    known = _catalog()[0]

    def has(term: str) -> bool:
        name = term.strip().strip('"')
        canonical = known.get(name.lower())
        if canonical:
            return canonical.casefold() in have
        # A skill outside the curated list was never extracted, so look for it as a phrase.
        return name.casefold() in have or _has_term(text, f'"{name}"')

    if any_of and not any(has(term) for term in any_of):
        return "skills_any"
    if not all(has(term) for term in all_of):
        return "skills_all"
    return None


def _workplace_options(view: PostingView) -> Optional[set[str]]:
    """The workplace types the posting may be, or None when it says nothing."""
    stated = _squash(view.workplace_type or "")
    if stated in ("remote", "hybrid", "onsite"):
        return {stated}
    if view.remote is None:
        return None
    return {"remote"} if view.remote else {"hybrid", "onsite"}


def _places(view: PostingView) -> list[dict]:
    """Every stored place; the primary columns stand in for rows without locations_json."""
    places = json.loads(view.locations_json) if view.locations_json else []
    return places or [{"country": view.country, "lat": view.lat, "lon": view.lon}]


def _in_radius(place: dict, locations: list[JobSearchLocation]) -> Optional[bool]:
    """True/False for inside/outside, None when the place is too vague to tell."""
    lat, lon, country = place.get("lat"), place.get("lon"), place.get("country")
    if lat is not None and lon is not None:
        return any(haversine_km(lat, lon, at.lat, at.lon) <= at.radius_km for at in locations)
    if country and all(at.country and at.country.upper() != country.upper() for at in locations):
        return False
    return None


def _check_location(view: PostingView, filters: JobSearchFilters) -> Optional[str]:
    options = _workplace_options(view)
    if filters.workplace:
        if options is None:
            if not filters.include_unknown_location:
                return "workplace"
        elif not options & set(filters.workplace):
            return "workplace"

    places = _places(view)
    if filters.countries:
        wanted = {code.upper() for code in filters.countries}
        verdicts = [
            place["country"].upper() in wanted if place.get("country") else None
            for place in places
        ]
        if not _passes(verdicts, filters.include_unknown_location):
            return "countries"

    # A remote job the search asked for is not tied to a radius ("near Austin, or remote").
    remote_wanted = "remote" in filters.workplace and options == {"remote"}
    if filters.locations and not remote_wanted:
        verdicts = [_in_radius(place, filters.locations) for place in places]
        if not _passes(verdicts, filters.include_unknown_location):
            return "locations"
    return None


def _passes(verdicts: list[Optional[bool]], include_unknown: bool) -> bool:
    """One place inside is enough; failing that, an unplaceable one defers to the flag."""
    return True in verdicts or (include_unknown and None in verdicts)


def _check_salary(view: PostingView, filters: JobSearchFilters) -> Optional[str]:
    if filters.salary_min is None:
        return None
    top = view.salary_max if view.salary_max is not None else view.salary_min
    # No exchange rates: another currency is as unknown as no figure.
    if top is None or (view.salary_currency or "").upper() != filters.salary_currency.upper():
        return None if filters.include_unknown_salary else "unknown_salary"
    return None if top >= filters.salary_min else "salary_min"


def _check_company(view: PostingView, filters: JobSearchFilters) -> Optional[str]:
    """The name of the first failing company filter, or None."""
    unknown_ok = filters.include_unknown_company

    industries = [term.strip().casefold() for term in _terms(filters.industries_any)]
    if industries:
        industry = view.company_industry
        if industry is None:
            if not unknown_ok:
                return "industries_any"
        elif not any(term in industry.casefold() for term in industries):
            return "industries_any"

    low, high = filters.headcount_min, filters.headcount_max
    if low is not None or high is not None:
        count = view.company_headcount
        if count is None:
            if not unknown_ok:
                return "headcount"
        elif (low is not None and count < low) or (high is not None and count > high):
            return "headcount"

    listed = view.company_is_public
    # Listed companies are the well-documented ones, so for "not public" unknown means not listed.
    if filters.company_public is False and listed is True:
        return "company_public"
    if filters.company_public is True and not (listed or (listed is None and unknown_ok)):
        return "company_public"

    # A YC batch is positive evidence; its absence is the answer, not an unknown.
    if filters.yc_only and not view.company_yc_batch:
        return "yc_only"

    if filters.founded_after is not None:
        year = view.company_founded_year
        if year is None:
            if not unknown_ok:
                return "founded_after"
        elif year < filters.founded_after:
            return "founded_after"
    return None


def _naive_utc(value: datetime) -> datetime:
    """SQLite returns naive UTC while fresh ATS results may carry an offset."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def posting_matches(
    view: PostingView, filters: JobSearchFilters, now: datetime, ignore_fit: bool = False
) -> tuple[bool, str]:
    """
    Judges one posting against one search.

    Args:
        view: A PostingView, or any object with the same attributes.
        filters: The search's filters; unset filters pass everything.
        now: The current time, for posting age.
        ignore_fit: Skip min_fit_score, for postings that are not stored and so never scored.

    Returns:
        (True, "") on a match, else (False, name of the first filter that rejected it).
    """
    text = f"{view.title}\n{view.description_text or ''}"
    failed = (
        _check_terms("title", view.title, filters.title_any, filters.title_all, filters.title_none)
        or _check_terms(
            "keywords", text,
            filters.keywords_any, filters.keywords_all, filters.keywords_none,
        )
        or _check_skills(view, filters, text)
        or _check_location(view, filters)
        or _check_salary(view, filters)
    )
    if failed:
        return False, failed

    if filters.seniority and view.seniority and view.seniority not in filters.seniority:
        return False, "seniority"

    if filters.posted_within_days is not None:
        # first_seen bounds the age from below when the ATS gives no posting date.
        posted = view.posted_at or view.first_seen
        cutoff = _naive_utc(now) - timedelta(days=filters.posted_within_days)
        if posted and _naive_utc(posted) < cutoff:
            return False, "posted_within_days"

    wanted_types = {_employment_key(kind) for kind in _terms(filters.employment_types)}
    if wanted_types and view.employment_type and _employment_key(view.employment_type) not in wanted_types:
        return False, "employment_types"

    if view.company_name:
        # The first slug candidate drops legal suffixes, so "Acme" also excludes "Acme Inc".
        def company_key(name: str) -> str:
            return next(iter(slug_candidates(name)), name.casefold())

        if company_key(view.company_name) in {company_key(n) for n in filters.companies_none}:
            return False, "companies_none"

    failed = _check_company(view, filters)
    if failed:
        return False, failed

    if filters.ats_kinds and (view.ats_kind or "").lower() not in {
        kind.lower() for kind in filters.ats_kinds
    }:
        return False, "ats_kinds"

    if filters.min_fit_score is not None and not ignore_fit:
        if view.fit_score is None or view.fit_score < filters.min_fit_score:
            return False, "min_fit_score"

    return True, ""
