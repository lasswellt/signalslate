"""
The profile refresh run: posting stats for every company, then outside sources for a bounded number
of companies, followed ones first and the longest-unrefreshed first within each group.

Sources fail one at a time and companies fail one at a time. A failed request never clears what is
already stored, and a company with a failed request comes up again on the next daily run.
"""
import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy import update
from sqlmodel import Session, col, or_, select

from pipeline.clock import utcnow
from pipeline.db import JobCompany
from pipeline.jobs import jobs_settings
from pipeline.jobs.ats import fetch_json
from pipeline.jobs.company import company_host, derived, news, wikidata, yc
from pipeline.jobs.company.facts import apply_profile, merged_profile, replace_source

_log = logging.getLogger(__name__)

# What a source's parser raises on a 200 response whose body is not the documented shape.
_BAD_BODY = (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError)

_FAILED_LOOKUP = wikidata.EntityLookup("failed")
# Companies whose posting stats are written per transaction.
_DERIVE_BATCH = 100


@dataclass
class ProfileRefreshSummary:
    """One run's counts. A company counts as either refreshed or failed (some source did not
    answer); facts_written covers the outside sources, not the posting stats."""
    derived_companies: int = 0
    companies_refreshed: int = 0
    companies_failed: int = 0
    facts_written: int = 0
    news_added: int = 0


@dataclass
class CompanyRefreshResult:
    """What one company's refresh stored. failed means at least one source did not answer."""
    facts_written: int = 0
    news_added: int = 0
    failed: bool = False


def _answer(source: str, request: Callable[[], Any], failed: Any = None) -> Any:
    """The request's result, or failed when the source's answer could not be parsed."""
    try:
        return request()
    except _BAD_BODY as exc:
        _log.warning("company profiles: unusable %s response: %s", source, type(exc).__name__)
        return failed


def _is_manual(company: JobCompany) -> bool:
    return company.profile_match == "manual" and bool(company.wikidata_id)


def _look_up(
    company: JobCompany, now: datetime, fetch_fn: Callable
) -> tuple[wikidata.EntityLookup, Any]:
    """The company's Wikidata entity and, for a match, what fetch_facts returned for it."""
    if _is_manual(company):
        lookup = wikidata.EntityLookup("match", company.wikidata_id, "manual")
    else:
        lookup = _answer(
            "wikidata",
            lambda: wikidata.find_entity(company.name, company.domain, fetch_fn=fetch_fn),
            _FAILED_LOOKUP,
        )
    if lookup.status != "match":
        return lookup, None
    found = _answer(
        "wikidata", lambda: wikidata.fetch_facts(lookup, company.domain, fetch_fn=fetch_fn, now=now)
    )
    return lookup, found


def _store_wikidata(
    session: Session, company: JobCompany, lookup: wikidata.EntityLookup, found: Any, now: datetime
) -> int:
    if lookup.status == "failed":
        return 0
    if lookup.status == "none" or found is wikidata.REJECTED:
        company.wikidata_id = None
        company.profile_match = None
        return replace_source(session, company.id, "wikidata", [], now=now)
    if company.wikidata_id != lookup.qid:
        # Even when the new entity's facts could not be fetched, the old one's describe another company.
        replace_source(session, company.id, "wikidata", [], now=now)
    company.wikidata_id = lookup.qid
    company.profile_match = lookup.method
    return 0 if found is None else replace_source(session, company.id, "wikidata", found, now=now)


def _yc_host(session: Session, company: JobCompany) -> Optional[str]:
    """The host to look up in the YC directory. A website from an automatic match is not used: it
    would let one wrong name match bring in a second source's wrong facts."""
    host = company_host(company.domain)
    if host is None and _is_manual(company):
        website = merged_profile(session, company.id).get("website")
        if website is not None and website.source == "wikidata":
            host = company_host(website.value)
    return host


def _refresh(
    session: Session,
    company: JobCompany,
    sources: tuple[str, ...],
    yc_directory: Optional[yc.YcDirectory],
    now: datetime,
    fetch_fn: Callable,
) -> CompanyRefreshResult:
    result = CompanyRefreshResult()

    # All requests come before the first write, so SQLite's write lock is never held across one.
    lookup, found = None, None
    if "wikidata" in sources and company.profile_match != "none":
        lookup, found = _look_up(company, now, fetch_fn)
        result.failed = lookup.status == "failed" or (lookup.status == "match" and found is None)
    stories = None
    if "hn" in sources:
        stories = _answer("hn", lambda: news.fetch_news(company.domain, fetch_fn=fetch_fn))
        result.failed = result.failed or stories is None

    # The owner may have corrected the match while the requests ran. Take the write lock with a
    # no-op update, then re-read: from here to the commit nobody else can change the row, and an
    # answer that was asked about the old match is dropped instead of undoing the correction.
    asked_about = (company.wikidata_id, company.profile_match)
    session.execute(
        update(JobCompany)
        .where(col(JobCompany.id) == company.id)
        .values(last_seen=col(JobCompany.last_seen))
    )
    session.refresh(company)
    if (company.wikidata_id, company.profile_match) != asked_about:
        lookup, found = None, None
        # The corrected match was never asked about here, so the company is due again tomorrow.
        result.failed = result.failed or company.profile_match != "none"
    if company.profile_match == "none":
        # The owner said this company has no entity: nothing from Wikidata may remain, whatever
        # an earlier run left behind.
        replace_source(session, company.id, "wikidata", [], now=now)

    if lookup is not None:
        result.facts_written += _store_wikidata(session, company, lookup, found, now)

    host = _yc_host(session, company)
    if host is None:
        # Nothing ties the company to a directory row any more, whether or not YC can be asked.
        replace_source(session, company.id, "yc", [], now=now)
    elif "yc" in sources:
        if yc_directory is None:
            result.failed = True
        else:
            facts = yc.facts_for(yc_directory, host)
            result.facts_written += replace_source(session, company.id, "yc", facts, now=now)

    if stories is not None:
        result.news_added = news.store_news(session, company.id, stories, now=now)
    apply_profile(session, company)
    return result


def _stamp(company: JobCompany, now: datetime, failed: bool) -> None:
    # A failure is back-dated to fall due tomorrow: not parked for a whole period, and not first
    # in line again today.
    back = timedelta(days=jobs_settings().profile_refresh_days - 1) if failed else timedelta(0)
    company.profile_refreshed_at = now - back


def refresh_company(
    session: Session,
    company: JobCompany,
    *,
    sources: tuple[str, ...],
    yc_directory: Optional[yc.YcDirectory],
    now: datetime,
    fetch_fn: Callable = fetch_json,
) -> CompanyRefreshResult:
    """
    Refreshes one company from the outside sources and commits.

    Args:
        session: An open Session. Committed; rolled back first when anything raises.
        company: The company to refresh.
        sources: Enabled sources, out of 'wikidata', 'yc' and 'hn'.
        yc_directory: The loaded YC directory, or None when it is disabled or did not load.
        now: Naive UTC time recorded on facts, news and the company.
        fetch_fn: fetch_json-shaped callable.

    Returns:
        What was stored. An unexpected error is logged and reported as failed, with nothing stored
        but the retry stamp.
    """
    company_id = company.id
    try:
        result = _refresh(session, company, sources, yc_directory, now, fetch_fn)
        _stamp(company, now, result.failed)
        session.add(company)
        session.commit()
        return result
    except Exception as exc:  # one broken company must never stop the others
        session.rollback()
        _log.warning("company profiles: company %s failed: %s", company_id, type(exc).__name__)
    row = session.get(JobCompany, company_id)
    if row is not None:
        _stamp(row, now, failed=True)
        session.add(row)
        session.commit()
    return CompanyRefreshResult(failed=True)


def _due_company_ids(session: Session, limit: int, refresh_days: int, now: datetime) -> list[int]:
    # Whole UTC days, so a job that starts a little earlier than yesterday's still finds them due.
    today = datetime.combine(now.date(), datetime.min.time())
    due_before = today - timedelta(days=refresh_days - 1)
    stamp = col(JobCompany.profile_refreshed_at)
    return list(session.exec(
        select(JobCompany.id)
        .where(JobCompany.status == "active", or_(stamp.is_(None), stamp < due_before))
        .order_by(
            (col(JobCompany.source) == "catalog").asc(), stamp.asc().nulls_first(), col(JobCompany.id)
        )
        .limit(limit)
    ))


def _load_yc(fetch_fn: Callable) -> Optional[yc.YcDirectory]:
    directory = _answer("yc", lambda: yc.load_directory(fetch_fn=fetch_fn))
    # A list without one usable row is a broken download; reading it as "nobody is listed" would
    # delete every company's YC facts.
    return directory if directory is not None and directory.by_host else None


def refresh_profiles(
    session: Session,
    *,
    limit: Optional[int] = None,
    now: Optional[datetime] = None,
    fetch_fn: Callable = fetch_json,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ProfileRefreshSummary:
    """
    Recomputes every company's posting stats, then refreshes the companies that are due.

    Args:
        session: An open Session; committed after the stats and after each company.
        limit: Most companies to look up; defaults to JOBS_PROFILE_COMPANIES_PER_RUN. 0 makes no
            request at all.
        now: Naive UTC time of the run; defaults to utcnow().
        fetch_fn: fetch_json-shaped callable. Tests inject a fake.
        sleep_fn: Called between companies with JOBS_PROFILE_DELAY_SECONDS.

    Returns:
        A ProfileRefreshSummary.
    """
    settings = jobs_settings()
    now = now or utcnow()
    summary = ProfileRefreshSummary(derived_companies=derived.derive_all(session, now=now, commit_every=_DERIVE_BATCH).companies)
    session.commit()

    budget = settings.profile_companies_per_run if limit is None else limit
    if budget <= 0:
        return summary
    company_ids = _due_company_ids(session, budget, settings.profile_refresh_days, now)
    if not company_ids:
        return summary

    sources = settings.profile_sources
    delay = settings.profile_delay_seconds if math.isfinite(settings.profile_delay_seconds) else 0.0
    directory = None
    if "yc" in sources:
        try:
            directory = _load_yc(fetch_fn)
        except Exception as exc:  # the other sources do not need the directory
            _log.warning("company profiles: yc directory failed: %s", type(exc).__name__)

    for index, company_id in enumerate(company_ids):
        if index:
            sleep_fn(delay)
        company = session.get(JobCompany, company_id)
        if company is None:  # deleted since the run started
            continue
        result = refresh_company(
            session, company, sources=sources, yc_directory=directory, now=now, fetch_fn=fetch_fn
        )
        if result.failed:
            summary.companies_failed += 1
        else:
            summary.companies_refreshed += 1
        summary.facts_written += result.facts_written
        summary.news_added += result.news_added
    return summary
