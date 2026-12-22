"""
Inventory for pipeline/jobs/: resolve_pending() (JobCompany -> JobBoard, T-011/T-012 ladder) and
poll_all() (JobBoard -> JobPosting upsert/close), the two scheduled steps behind the jobs collector.

Design decisions (docs/_research/2026-09-21_jobs-collector.md §Dedup / change detection, §Risks):

- resolve_pending() only considers active JobCompany rows with no existing JobBoard row at all —
  a company already resolved is not re-attempted here (a board that later starts 404ing is
  poll_all()'s last_error concern, not a re-resolution case; out of scope for this task). It runs
  resolve_company() (free, no network budget concern) for every pending company, and only falls
  through to research_company() (paid LLM call) on a miss, capped at
  jobs_settings().max_llm_resolves_per_run calls total for the whole run via a local counter —
  once the cap is hit, a company whose resolve_fn also misses is simply left unresolved for a
  future run (no error, no row), matching the Risks table's "LLM cost creep... per-run cap,
  following triage batch sizing" mitigation.
- Every finished attempt (hit, miss or failure) is stamped on the JobCompany, and a stamped company
  is left alone for jobs_settings().resolve_retry_days, so companies with no findable board do not
  use up the LLM cap on every run. A cap-skipped company is not stamped: it was never researched.
- Two companies can land on the same (ats_kind, board_id); the UNIQUE constraint rejects the second
  insert, which is counted as skipped. Relying on the constraint rather than a lookup first also
  covers a board inserted concurrently by the API.
- Mirrors pipeline/domains/inventory.py's per-item error isolation: one company's resolve_fn/
  research_fn raising an unexpected exception is caught, logged by exception CLASS only (never the
  message — same pipeline/redact.py reasoning: a resolver/LLM error can echo request/response
  detail) and counted as a failure, while every other company still runs.
- poll_all() processes every JobBoard row in a single, plain sequential loop — "serial per host"
  per the Risks table ("Rate limiting / IP blocks from aggressive polling... Daily cadence, serial
  per host") is satisfied by never polling two boards concurrently; no threading/async is needed
  at this volume (one run a day). Boards of muted companies are not polled.
- A board's list_postings() raising (fetch_json's RuntimeError "unavailable" contract, per
  greenhouse.py/etc.) sets JobBoard.last_error and moves on: this board's JobPosting rows are left
  completely untouched this cycle, so a transient network/5xx flake never counts toward
  missed_polls — "a failing board never fails the run" (Risks table), and a transient flake must
  never look like evidence the postings are gone.
- JobPosting is a state row like Domain, never hard-deleted: an existing, not-yet-closed posting
  missing from this poll's returned set only gets missed_polls incremented, and only crosses over
  to closed_at once missed_polls reaches jobs_settings().missed_polls_to_close — "closed means
  missing from N consecutive polls (not 1, to absorb transient errors)" (research doc). A posting
  that reappears after being closed has closed_at cleared and is counted as reopened.
- Both functions take an open session from the caller (this module has no request/CLI entrypoint of
  its own yet, matching pipeline/jobs/seeds.py's convention) but, per the task's transaction
  discipline note, commit it themselves rather than leaving that to the caller: once per company in
  resolve_pending() and once per board in poll_board(), mirroring pipeline/domains/inventory.py's
  _sync_one() (one commit per connection, covering every row touched for that connection, not
  per-row) — a later company/board's failure can't discard an earlier one's already-flushed change.
- Search fields are parsed here, once, so queries never re-read markup. Parsing reruns only when
  content_hash changes or description_text is empty, which also backfills older rows. Fields the
  adapter reports directly are not all covered by content_hash, so they are copied on every poll.
- Saved searches are matched inside store_listing(), so every path that stores a board's postings
  (daily run, catalog sweep, manual rescan) records matches the same way. It runs after the
  board's commit, so a matching failure cannot undo the poll, and it is only logged, so the board
  is not reported as failed either. The daily run's closing rematch picks up what was missed.
- Adapters pass on whatever the ATS sent, so usable_postings() checks types, the apply link's
  scheme and repeated ids before anything is parsed. A posting it drops counts as not listed, so
  a stored row whose link is no longer http(s) closes like any other missing posting.
- Parsing a large board takes seconds, and SQLite allows one writer. prepare_listing() therefore
  does all of it before store_listing() makes the first write.
- resolve_fn/research_fn/get_adapter_fn are injectable keyword args, matching sync_all's
  registrar_factory and refresh_snapshots' inspect_fn: tests exercise the real upsert/missed_polls
  logic against fakes rather than mocking pipeline.jobs.resolve/research/ats.
"""
import json
import logging
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobBoard, JobCompany, JobPosting
from pipeline.jobs import content_hash, jobs_settings
from pipeline.jobs.ats import AtsAdapter, RawPosting, get_adapter
from pipeline.jobs.geo import Place, parse_location
from pipeline.jobs.normalize import html_to_text, parse_salary, parse_seniority
from pipeline.jobs.research import research_company
from pipeline.jobs.resolve import ResolveResult, resolve_company
from pipeline.jobs.search_store import match_postings
from pipeline.jobs.skills import extract_skills

_log = logging.getLogger(__name__)


@dataclass
class ResolveSummary:
    """resolve_pending()'s outcome: how many pending companies landed in each bucket."""
    resolved: int = 0  # a JobBoard row was inserted (resolve_fn or research_fn hit)
    skipped: int = 0  # every step missed, the LLM cap was reached, or the board already exists
    llm_used: int = 0  # research_fn was actually invoked (hit or miss)
    failed: int = 0  # resolve_fn/research_fn raised an unexpected exception


@dataclass
class PollSummary:
    """How boards and their postings fared: one board (poll_board) or a whole run (poll_all)."""
    boards_polled: int = 0
    boards_failed: int = 0
    postings_upserted: int = 0
    postings_closed: int = 0
    postings_reopened: int = 0
    postings_skipped: int = 0  # unusable: a bad apply link, or no id or title


def _pending_companies(session: "db.Session") -> list[JobCompany]:
    """Active JobCompany rows with no JobBoard row and no attempt inside the retry window."""
    retry_cutoff = utcnow() - timedelta(days=jobs_settings().resolve_retry_days)
    resolved_ids = set(session.exec(select(JobBoard.company_id)).all())
    companies = session.exec(select(JobCompany).where(JobCompany.status == "active")).all()
    return [
        company for company in companies
        if company.id not in resolved_ids
        and (company.resolve_attempted_at is None or company.resolve_attempted_at <= retry_cutoff)
    ]


def _stamp_attempt(session: "db.Session", company: JobCompany) -> None:
    """Records a finished resolve attempt, committed on its own so a rejected board insert
    cannot roll it back."""
    company.resolve_attempts += 1
    company.resolve_attempted_at = utcnow()
    session.add(company)
    session.commit()


def resolve_pending(
    session: "db.Session",
    *,
    resolve_fn: Callable[[JobCompany], Optional[ResolveResult]] = resolve_company,
    research_fn: Callable[[str, Optional[str]], tuple[Optional[ResolveResult], str]] = research_company,
) -> ResolveSummary:
    """
    Resolves a JobBoard for every active, not-yet-resolved JobCompany that is due for an attempt.

    Args:
        session: An open SQLModel Session; committed per company processed.
        resolve_fn: pipeline.jobs.resolve.resolve_company-shaped callable (the free, deterministic
            ladder), tried first for every pending company. Tests inject a fake.
        research_fn: pipeline.jobs.research.research_company-shaped callable (the paid LLM step),
            tried only on a resolve_fn miss and only while under this run's LLM-resolve cap
            (jobs_settings().max_llm_resolves_per_run). Tests inject a fake.

    Returns:
        ResolveSummary counting how many pending companies were resolved, skipped (no hit, or the
        LLM cap was already reached, or the board already exists), had research_fn actually
        invoked, or failed with an unexpected exception.
    """
    settings = jobs_settings()
    summary = ResolveSummary()
    llm_calls = 0

    for company in _pending_companies(session):
        try:
            result = resolve_fn(company)
            if result is None:
                if llm_calls >= settings.max_llm_resolves_per_run:
                    summary.skipped += 1
                    continue
                llm_calls += 1
                summary.llm_used += 1
                result, _reason = research_fn(company.name, company.domain)
        except Exception as exc:  # one company's resolver failure must never stop the others
            _log.warning("jobs resolve_pending: company %s failed: %s", company.id, type(exc).__name__)
            summary.failed += 1
            _stamp_attempt(session, company)
            continue

        _stamp_attempt(session, company)
        if result is None:
            summary.skipped += 1
            continue

        assert company.id is not None  # company came from a select() on the DB, so it always has a primary key
        session.add(
            JobBoard(
                company_id=company.id,
                ats_kind=result.ats_kind,
                board_id=result.board_id,
                resolved_by=result.resolved_by,
                confidence=result.confidence,
                verified_at=utcnow(),
            )
        )
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            _log.warning("jobs resolve_pending: company %s board rejected: %s", company.id, type(exc).__name__)
            summary.skipped += 1
            continue
        summary.resolved += 1

    return summary


# Workday gives only an age, never a date. "30+" is the oldest it reports.
_RELATIVE_AGE = re.compile(
    r"\s*posted\s+(?:(?P<today>today)|(?P<yesterday>yesterday)|"
    r"(?P<days>\d{1,4})(?P<open_ended>\+)?\s+days?\s+ago)\s*",
    re.IGNORECASE,
)


def _parse_posted_at(value: Optional[str], now: Optional[datetime] = None) -> Optional[datetime]:
    """
    An ATS date string as naive UTC, or None when it is neither ISO 8601 nor a relative age.

    Args:
        value: An ISO 8601 date or datetime, or an age such as "Posted 5 Days Ago". An age gives
            midnight, since it carries no time of day; "30+ Days" counts as 30, its lower bound.
        now: The poll time an age counts back from; defaults to the current time.
    """
    age = _RELATIVE_AGE.fullmatch(value) if isinstance(value, str) else None
    if age:
        days = 0 if age["today"] else 1 if age["yesterday"] else int(age["days"])
        today = (now or utcnow()).replace(hour=0, minute=0, second=0, microsecond=0)
        return today - timedelta(days=days)
    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    except (AttributeError, ValueError, OverflowError):
        return None
    return parsed


def _posted_at(value: Optional[str], stored: Optional[datetime], now: datetime) -> Optional[datetime]:
    """The posting date to store. "30+ Days Ago" never moves an earlier stored date forward, or an
    old posting would look exactly 30 days old on every poll."""
    parsed = _parse_posted_at(value, now)
    age = _RELATIVE_AGE.fullmatch(value) if isinstance(value, str) else None
    if parsed and stored and age and age["open_ended"]:
        return min(parsed, stored)
    return parsed


def _workplace(value: Optional[str]) -> Optional[str]:
    """The ATS's own wording ("On-site", "OnSite") as "remote", "hybrid", "onsite" or None."""
    key = "".join(ch for ch in (value or "").lower() if ch.isalpha())
    return key if key in ("remote", "hybrid", "onsite") else None


def _usable_link(url: object) -> bool:
    """Whether url is safe to offer as a link: http(s) only, so never "javascript:" or "data:"."""
    try:
        return isinstance(url, str) and urlsplit(url).scheme in ("http", "https")
    except ValueError:  # e.g. "http://["
        return False


def usable_postings(raw_postings: list[RawPosting]) -> tuple[list[RawPosting], int]:
    """
    The postings that can be stored, first one per external_id, with wrong-typed fields cleared.

    Returns:
        (postings, skipped), where skipped counts postings without a usable id, title or http(s)
        apply link. Repeats of an id are dropped without being counted.
    """
    def text(value: Any) -> Optional[str]:
        return value if isinstance(value, str) else None

    usable: dict[str, RawPosting] = {}
    skipped = 0
    for raw in raw_postings:
        if not (text(raw.external_id) and text(raw.title) and _usable_link(raw.url)):
            skipped += 1
            continue
        usable.setdefault(raw.external_id, replace(
            raw,
            description=text(raw.description) or "",
            location=text(raw.location),
            remote=raw.remote if isinstance(raw.remote, bool) else None,
            comp_text=text(raw.comp_text),
            posted_at=text(raw.posted_at),
            department=text(raw.department),
            workplace_type=text(raw.workplace_type),
            employment_type=text(raw.employment_type),
        ))
    return list(usable.values()), skipped


def normalized_fields(raw: RawPosting) -> dict[str, Any]:
    """The parsed search columns for one posting. A parser failure gives only an empty
    description_text, so the next poll tries again."""
    try:
        text = html_to_text(raw.description)
        salary = parse_salary(raw.comp_text)
        if salary.salary_min is None:
            salary = parse_salary(text)
        location = parse_location(raw.location)
        skills = extract_skills(f"{raw.title}\n{text}")
        seniority = parse_seniority(raw.title)
    except Exception as exc:  # one unparseable posting must never stop the others
        _log.warning("jobs normalize: a posting failed: %s", type(exc).__name__)
        return {"description_text": None}

    primary = location.places[0] if location.places else Place()
    return {
        "description_text": text,
        "seniority": seniority,
        "salary_min": salary.salary_min,
        "salary_max": salary.salary_max,
        "salary_currency": salary.currency,
        "salary_period": salary.period,
        "country": primary.country,
        "region": primary.region,
        "city": primary.city,
        "lat": primary.lat,
        "lon": primary.lon,
        "locations_json": json.dumps([asdict(place) for place in location.places]),
        "skills": json.dumps(skills),
        "workplace_type": _workplace(raw.workplace_type) or (
            "hybrid" if location.hybrid else "remote" if location.remote or raw.remote else None
        ),
    }


@dataclass
class PreparedListing:
    """One board's listing with all parsing done, ready for store_listing()."""
    existing: dict[str, JobPosting]  # the board's stored postings by external_id
    # (posting, content hash, parsed columns); the columns are empty when the stored ones are current
    postings: list[tuple[RawPosting, str, dict[str, Any]]]
    skipped: int


def prepare_listing(
    session: "db.Session", board: Optional[JobBoard], raw_postings: list[RawPosting]
) -> PreparedListing:
    """
    Does the slow part of storing a listing. Only reads, so call it with no pending session
    changes: its query would flush them and hold the write lock during the parsing.

    Args:
        session: An open SQLModel Session.
        board: The board the listing belongs to, or None when it is not stored yet.
        raw_postings: The adapter's listing, unchecked.
    """
    usable, skipped = usable_postings(raw_postings)
    existing = {}
    if board is not None:
        rows = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).all()
        existing = {posting.external_id: posting for posting in rows}

    prepared = []
    for raw in usable:
        new_hash = content_hash(
            raw.title, raw.description,
            location=raw.location, remote=raw.remote, comp_text=raw.comp_text, apply_url=raw.url,
        )
        posting = existing.get(raw.external_id)
        stale = posting is None or posting.content_hash != new_hash or not posting.description_text
        prepared.append((raw, new_hash, normalized_fields(raw) if stale else {}))
    return PreparedListing(existing, prepared, skipped)


def _upsert_postings(
    session: "db.Session", board: JobBoard, listing: PreparedListing, now: datetime,
) -> tuple[int, int, int]:
    """One board's postings upsert + missed-polls/close pass. Returns
    (postings_upserted, postings_closed, postings_reopened) for this board."""
    settings = jobs_settings()
    upserted = closed = reopened = 0

    assert board.id is not None  # callers pass a flushed board, so it always has a primary key
    seen_external_ids = {raw.external_id for raw, _, _ in listing.postings}

    for raw, new_hash, parsed in listing.postings:
        posting = listing.existing.get(raw.external_id)
        if posting is None:
            posting = JobPosting(
                board_id=board.id,
                external_id=raw.external_id,
                title=raw.title,
                location=raw.location,
                remote=raw.remote,
                comp_text=raw.comp_text,
                apply_url=raw.url,
                content_hash=new_hash,
                first_seen=now,
                last_seen=now,
                missed_polls=0,
            )
        else:
            posting.title = raw.title
            posting.location = raw.location
            posting.remote = raw.remote
            posting.comp_text = raw.comp_text
            posting.apply_url = raw.url
            posting.content_hash = new_hash
            posting.last_seen = now
            posting.missed_polls = 0
            if posting.closed_at is not None:
                posting.closed_at = None
                reopened += 1
        for name, value in parsed.items():
            setattr(posting, name, value)
        posting.posted_at = _posted_at(raw.posted_at, posting.posted_at, now)
        posting.department = raw.department
        posting.employment_type = raw.employment_type
        posting.workplace_type = _workplace(raw.workplace_type) or posting.workplace_type
        session.add(posting)
        upserted += 1

    for external_id, posting in listing.existing.items():
        if external_id in seen_external_ids or posting.closed_at is not None:
            continue
        posting.missed_polls += 1
        if posting.missed_polls >= settings.missed_polls_to_close:
            posting.closed_at = now
            closed += 1
        session.add(posting)

    return upserted, closed, reopened


def store_listing(session: "db.Session", board: JobBoard, listing: PreparedListing) -> PollSummary:
    """
    Writes and commits a prepared listing, then records saved-search matches for the board's open
    postings. Raises whatever the database raises while storing; the caller rolls back. A matching
    failure is only logged: the postings are already committed by then.
    """
    now = utcnow()
    board_id = board.id  # reading it off the row after a rollback would query the database again
    upserted, closed, reopened = _upsert_postings(session, board, listing, now)

    board.last_error = None
    board.last_polled_at = now
    session.add(board)
    session.commit()
    if listing.skipped:
        _log.warning("jobs store_listing: board %s: %d unusable postings", board.id, listing.skipped)

    try:
        open_ids = select(JobPosting.id).where(
            JobPosting.board_id == board_id, col(JobPosting.closed_at).is_(None)
        )
        match_postings(session, list(session.exec(open_ids)))
    except Exception as exc:  # the poll itself succeeded
        session.rollback()
        _log.warning("jobs store_listing: matching board %s failed: %s", board_id, type(exc).__name__)

    return PollSummary(
        boards_polled=1,
        postings_upserted=upserted,
        postings_closed=closed,
        postings_reopened=reopened,
        postings_skipped=listing.skipped,
    )


def poll_board(
    session: "db.Session", board: JobBoard, get_adapter_fn: Callable[[str], AtsAdapter] = get_adapter
) -> PollSummary:
    """
    Polls one JobBoard for its current postings, upserting JobPosting rows, then records
    saved-search matches for the board's open postings.

    Args:
        session: An open SQLModel Session; committed before returning.
        board: A persisted JobBoard row belonging to session.
        get_adapter_fn: pipeline.jobs.ats.get_adapter-shaped callable. Tests inject a fake adapter
            factory instead of a real ATS/network call.

    Returns:
        PollSummary for this board alone. A board whose adapter raises (an "unavailable" transient
        flake, per each adapter's own contract) or whose postings cannot be stored is recorded via
        JobBoard.last_error and reported as failed; its JobPosting rows are left completely
        untouched, never counted toward missed_polls.
    """
    try:
        adapter = get_adapter_fn(board.ats_kind)
        raw_postings = adapter.list_postings(board.board_id)
        return store_listing(session, board, prepare_listing(session, board, raw_postings))
    except Exception as exc:  # one board's failure must never stop the others
        session.rollback()
        _log.warning("jobs poll_board: board %s failed: %s", board.id, type(exc).__name__)
        board.last_error = type(exc).__name__
        session.add(board)
        session.commit()
        return PollSummary(boards_failed=1)


def poll_all(
    session: "db.Session", *, get_adapter_fn: Callable[[str], AtsAdapter] = get_adapter
) -> PollSummary:
    """
    Polls every resolved JobBoard whose company is not muted.

    Args:
        session: An open SQLModel Session; committed once per board processed.
        get_adapter_fn: pipeline.jobs.ats.get_adapter-shaped callable, passed to poll_board().

    Returns:
        PollSummary totaling poll_board()'s outcome across every polled board.
    """
    summary = PollSummary()
    muted_ids = select(JobCompany.id).where(JobCompany.status == "muted")

    for board in session.exec(select(JobBoard).where(col(JobBoard.company_id).not_in(muted_ids))).all():
        outcome = poll_board(session, board, get_adapter_fn)
        summary.boards_polled += outcome.boards_polled
        summary.boards_failed += outcome.boards_failed
        summary.postings_upserted += outcome.postings_upserted
        summary.postings_closed += outcome.postings_closed
        summary.postings_reopened += outcome.postings_reopened
        summary.postings_skipped += outcome.postings_skipped

    return summary
