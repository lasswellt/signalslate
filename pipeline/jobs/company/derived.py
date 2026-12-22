"""
Company stats derived from stored job postings, plus a weekly open-job snapshot for the hiring
trend. No network: everything comes from rows the pollers already wrote.
"""
import re
import json
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import delete
from sqlmodel import Session, col, select

from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobCompany, JobCompanyFact, JobCompanyStat, JobPosting
from pipeline.jobs.company.facts import Fact, replace_source

_log = logging.getLogger(__name__)

_SOURCE = "postings"
_MIN_KNOWN_WORKPLACE = 3
_DOMINANT_SHARE = 0.6
_STALE_AFTER = timedelta(days=90)
_MIN_POSTINGS_FOR_STALE = 5
_TREND_GAP = timedelta(days=21)


@dataclass
class DerivedSummary:
    """How many companies were refreshed and how many facts they ended up with."""
    companies: int = 0
    facts_written: int = 0


def _ranked(counts: Counter, limit: int) -> list[dict[str, Any]]:
    # Name breaks ties so a rerun over the same postings writes the same value.
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [{"name": name, "count": count} for name, count in ordered[:limit]]


def _workplace(row: Any) -> str:
    key = "".join(ch for ch in (row.workplace_type or "").lower() if ch.isalpha())
    if key in ("remote", "hybrid", "onsite"):
        return key
    return "remote" if row.remote is True else "unknown"


def _remote_policy(mix: dict[str, int]) -> Optional[str]:
    known = mix["remote"] + mix["hybrid"] + mix["onsite"]
    # Postings that say nothing are mostly office jobs nobody labeled: when they are the majority,
    # the few labeled "remote" say little about the company.
    if known < _MIN_KNOWN_WORKPLACE or known < mix["unknown"]:
        return None
    for kind, policy in (("remote", "remote-first"), ("onsite", "on-site"), ("hybrid", "hybrid")):
        if mix[kind] / known >= _DOMINANT_SHARE:
            return policy
    return "mixed"


# Postings needed before the pay range is cut to the 10th-90th percentile.
_TRIM_FROM = 10


def _salary_range(rows: list[Any]) -> Optional[dict[str, Any]]:
    # Amounts in different currencies cannot be compared, and one without a currency means nothing.
    paid = [row for row in rows if row.salary_min is not None and row.salary_currency]
    if not paid:
        return None
    currencies = Counter(row.salary_currency for row in paid)
    currency = _ranked(currencies, 1)[0]["name"]
    chosen = [row for row in paid if row.salary_currency == currency]
    lows = sorted(row.salary_min for row in chosen)
    highs = sorted(
        row.salary_max if row.salary_max is not None else row.salary_min for row in chosen
    )
    # With enough postings, drop the extremes: one mis-parsed amount (a bonus read as pay, a
    # monthly figure) would otherwise set the whole company's range.
    trimmed = len(chosen) >= _TRIM_FROM
    return {
        "min": lows[len(lows) // 10] if trimmed else lows[0],
        "max": highs[len(highs) - 1 - len(highs) // 10] if trimmed else highs[-1],
        "currency": currency,
        "postings": len(chosen),
    }


def _skills(text: Optional[str]) -> set[str]:
    try:
        items = json.loads(text) if text else []
    except ValueError:
        return set()
    if not isinstance(items, list):
        return set()
    return {item.strip() for item in items if isinstance(item, str) and item.strip()}


def _place(row: Any) -> str:
    parts = [part.strip() for part in (row.city, row.country) if part and part.strip()]
    return ", ".join(parts) or (row.location or "").strip()


def _names(values: Iterable[Optional[str]]) -> Counter:
    return Counter(value.strip() for value in values if value and value.strip())


_NUMBERED = re.compile(r"^\d{3,}\s*[-:]?\s+(?=\S)")


def _departments(names: Iterable[Optional[str]]) -> Counter:
    """Department counts. Some boards put a cost-center number in front of every name ("1185
    Account Executives"); it is dropped only when most of the company's departments carry one, so
    a lone "2024 Interns" keeps its year."""
    counted = _names(names)
    numbered = [name for name in counted if _NUMBERED.match(name)]
    if len(numbered) < 3 or len(numbered) * 2 < len(counted):
        return counted
    cleaned: Counter = Counter()
    for name, count in counted.items():
        cleaned[_NUMBERED.sub("", name)] += count
    return cleaned


def _posting_facts(rows: list[Any], now: datetime) -> list[Fact]:
    if not rows:
        return [Fact("open_postings", 0)]
    mix = {"remote": 0, "hybrid": 0, "onsite": 0, "unknown": 0}
    for row in rows:
        mix[_workplace(row)] += 1
    skills: Counter = Counter()
    for row in rows:
        skills.update(_skills(row.skills))

    values: dict[str, Any] = {
        "open_postings": len(rows),
        "workplace_mix": mix,
        "remote_policy": _remote_policy(mix),
        "salary_range": _salary_range(rows),
        "top_skills": _ranked(skills, 15),
        "top_locations": _ranked(_names(_place(row) for row in rows), 10),
        "departments": _ranked(_departments(row.department for row in rows), 10),
    }
    if len(rows) >= _MIN_POSTINGS_FOR_STALE:
        stale = sum(1 for row in rows if now - (row.posted_at or row.first_seen) > _STALE_AFTER)
        values["stale_share"] = round(stale / len(rows), 2)
    # An absent fact reads as "not known"; None or an empty list would read as a claim.
    return [Fact(name, value) for name, value in values.items() if value is not None and value != []]


_STAT_RETENTION = timedelta(weeks=52)


def _snapshot(session: Session, company_id: int, week: str, open_postings: int) -> None:
    stat = session.exec(
        select(JobCompanyStat).where(
            JobCompanyStat.company_id == company_id, JobCompanyStat.week_start == week
        )
    ).first()
    if stat is None:
        stat = JobCompanyStat(company_id=company_id, week_start=week, open_postings=open_postings)
    stat.open_postings = open_postings
    session.add(stat)


def _trend(session: Session, company_id: int, monday: datetime, current: int) -> Optional[Fact]:
    cutoff = (monday - _TREND_GAP).date().isoformat()
    previous = session.exec(
        select(JobCompanyStat)
        .where(JobCompanyStat.company_id == company_id, JobCompanyStat.week_start <= cutoff)
        .order_by(col(JobCompanyStat.week_start).desc())
    ).first()
    if previous is None:
        return None
    return Fact("hiring_trend", {
        "current": current,
        "previous": previous.open_postings,
        "previous_week": previous.week_start,
        "delta": current - previous.open_postings,
    })


def derive_all(
    session: Session, now: Optional[datetime] = None, commit_every: Optional[int] = None
) -> DerivedSummary:
    """
    Rewrites every unmuted company's posting-derived facts and this week's open-job snapshot.

    A company that had such facts but has no open posting left is recorded as having zero, so old
    skills and salaries do not linger.

    Args:
        session: An open Session; the caller commits.
        now: Reference time; defaults to utcnow().

    Returns:
        The companies refreshed and facts written. With commit_every set, the session is
        committed after every that many companies, so the write lock is not held for the whole
        run. A company whose postings cannot be summarized is logged, skipped and not counted.
    """
    now = now or utcnow()
    monday = now - timedelta(days=now.weekday())
    week = monday.date().isoformat()

    had_facts = session.exec(
        select(JobCompanyFact.company_id)
        .join(JobCompany, col(JobCompany.id) == col(JobCompanyFact.company_id))
        .where(JobCompanyFact.source == _SOURCE, JobCompany.status != "muted")
        .distinct()
    ).all()
    grouped: dict[int, list[Any]] = {company_id: [] for company_id in had_facts}

    # Named columns only: descriptions are large and unused here.
    rows = session.exec(
        select(
            JobBoard.company_id, JobPosting.workplace_type, JobPosting.remote,
            JobPosting.salary_min, JobPosting.salary_max, JobPosting.salary_currency,
            JobPosting.skills, JobPosting.city, JobPosting.country, JobPosting.location,
            JobPosting.department, JobPosting.posted_at, JobPosting.first_seen,
        )
        .join(JobBoard, col(JobBoard.id) == col(JobPosting.board_id))
        .join(JobCompany, col(JobCompany.id) == col(JobBoard.company_id))
        .where(col(JobPosting.closed_at).is_(None), JobCompany.status != "muted")
    ).all()
    for row in rows:
        grouped.setdefault(row.company_id, []).append(row)

    # The profile shows half a year of weekly counts and the trend looks back weeks, not years.
    oldest = (monday - _STAT_RETENTION).date().isoformat()
    session.execute(delete(JobCompanyStat).where(col(JobCompanyStat.week_start) < oldest))

    summary = DerivedSummary()
    for company_id, postings in grouped.items():
        try:
            facts = _posting_facts(postings, now)
        except Exception as exc:  # one company's bad data must not stop the rest
            _log.warning("company stats: a company failed: %s", type(exc).__name__)
            continue
        _snapshot(session, company_id, week, len(postings))
        trend = _trend(session, company_id, monday, len(postings)) if postings else None
        if trend is not None:
            facts.append(trend)
        summary.facts_written += replace_source(session, company_id, _SOURCE, facts, now=now)
        summary.companies += 1
        if commit_every and summary.companies % commit_every == 0:
            # Releases SQLite's write lock: thousands of companies in one transaction would keep
            # every other writer waiting past its busy timeout.
            session.commit()
    return summary
