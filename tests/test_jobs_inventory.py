"""
Tests for pipeline.jobs.inventory: resolve_pending() (JobCompany -> JobBoard) and poll_all()
(JobBoard -> JobPosting upsert/close). Real (in-memory) SQLite session per tests/test_job_tables.py's
pattern. resolve_fn/research_fn/get_adapter_fn are injected fakes — no real network, no real
pipeline.jobs.resolve/research/ats calls.
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.clock import utcnow  # noqa: E402
from pipeline.db import (  # noqa: E402
    JobBoard, JobCompany, JobPosting, JobSavedSearch, JobSearchMatch,
)
from pipeline.jobs import JobsSettings, inventory  # noqa: E402
from pipeline.jobs.ats import RawPosting  # noqa: E402
from pipeline.jobs.resolve import ResolveResult  # noqa: E402


@pytest.fixture
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _settings(**overrides):
    base = dict(
        refresh_cron="0 6 * * *",
        score_threshold=0.6,
        missed_polls_to_close=3,
        max_llm_resolves_per_run=10,
        max_score_per_run=50,
    )
    base.update(overrides)
    return JobsSettings(**base)


def _company(session, name="Acme Corp", domain="acme.com", status="active"):
    row = JobCompany(name=name, domain=domain, source="watchlist", status=status)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _board(session, company_id, ats_kind="greenhouse", board_id="acme"):
    row = JobBoard(company_id=company_id, ats_kind=ats_kind, board_id=board_id, resolved_by="pattern", confidence=1.0)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _posting(session, board_id, external_id="1", **overrides):
    fields = dict(
        board_id=board_id,
        external_id=external_id,
        title="Engineer",
        apply_url="https://acme.example/apply/1",
        content_hash="original-hash",
        missed_polls=0,
    )
    fields.update(overrides)
    row = JobPosting(**fields)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


# --------------------------------------------------------------------------------------------
# resolve_pending()
# --------------------------------------------------------------------------------------------


def test_resolve_pending_inserts_board_on_resolve_fn_hit(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)

    def resolve_fn(company):
        return ResolveResult(ats_kind="greenhouse", board_id="acme", resolved_by="pattern", confidence=1.0)

    def research_fn(name, domain):
        raise AssertionError("research_fn must not be called when resolve_fn hits")

    summary = inventory.resolve_pending(session, resolve_fn=resolve_fn, research_fn=research_fn)

    assert (summary.resolved, summary.skipped, summary.llm_used, summary.failed) == (1, 0, 0, 0)
    board = session.exec(select(JobBoard).where(JobBoard.company_id == company.id)).one()
    assert (board.ats_kind, board.board_id, board.resolved_by, board.confidence) == ("greenhouse", "acme", "pattern", 1.0)
    assert board.verified_at is not None


def test_resolve_pending_falls_through_to_research_fn_on_miss(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    _company(session)
    calls = []

    def resolve_fn(company):
        return None

    def research_fn(name, domain):
        calls.append((name, domain))
        return ResolveResult(ats_kind="lever", board_id="acme", resolved_by="llm", confidence=0.8), ""

    summary = inventory.resolve_pending(session, resolve_fn=resolve_fn, research_fn=research_fn)

    assert (summary.resolved, summary.skipped, summary.llm_used, summary.failed) == (1, 0, 1, 0)
    assert calls == [("Acme Corp", "acme.com")]
    board = session.exec(select(JobBoard)).one()
    assert (board.ats_kind, board.resolved_by) == ("lever", "llm")


def test_resolve_pending_both_miss_leaves_company_unresolved(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    _company(session)

    summary = inventory.resolve_pending(
        session, resolve_fn=lambda c: None, research_fn=lambda name, domain: (None, "")
    )

    assert (summary.resolved, summary.skipped, summary.llm_used, summary.failed) == (0, 1, 1, 0)
    assert session.exec(select(JobBoard)).all() == []


def test_resolve_pending_respects_llm_cap(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", lambda: _settings(max_llm_resolves_per_run=1))
    _company(session, name="Acme Corp", domain="acme.com")
    _company(session, name="Beta Inc", domain="beta.com")
    research_calls = []

    def research_fn(name, domain):
        research_calls.append(name)
        return None, ""

    summary = inventory.resolve_pending(session, resolve_fn=lambda c: None, research_fn=research_fn)

    assert summary.llm_used == 1
    assert len(research_calls) == 1
    assert summary.skipped == 2  # one research miss, one cap-skip
    assert session.exec(select(JobBoard)).all() == []


def test_resolve_pending_skips_already_resolved_companies(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    _board(session, company.id)

    def resolve_fn(company):
        raise AssertionError("resolve_fn must not be called for an already-resolved company")

    summary = inventory.resolve_pending(session, resolve_fn=resolve_fn, research_fn=lambda n, d: (None, ""))
    assert (summary.resolved, summary.skipped, summary.llm_used, summary.failed) == (0, 0, 0, 0)


def test_resolve_pending_skips_muted_companies(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    _company(session, status="muted")

    def resolve_fn(company):
        raise AssertionError("resolve_fn must not be called for a muted company")

    summary = inventory.resolve_pending(session, resolve_fn=resolve_fn, research_fn=lambda n, d: (None, ""))
    assert (summary.resolved, summary.skipped, summary.llm_used, summary.failed) == (0, 0, 0, 0)


def test_resolve_pending_isolates_resolve_fn_exception(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    _company(session, name="Acme Corp", domain="acme.com")
    good = _company(session, name="Beta Inc", domain="beta.com")

    def resolve_fn(company):
        if company.name == "Acme Corp":
            raise RuntimeError("boom")
        return ResolveResult(ats_kind="greenhouse", board_id="beta", resolved_by="pattern", confidence=1.0)

    summary = inventory.resolve_pending(session, resolve_fn=resolve_fn, research_fn=lambda n, d: (None, ""))

    assert (summary.resolved, summary.failed) == (1, 1)
    board = session.exec(select(JobBoard)).one()
    assert board.company_id == good.id


def test_resolve_pending_isolates_research_fn_exception(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    _company(session)

    def research_fn(name, domain):
        raise ValueError("boom")

    summary = inventory.resolve_pending(session, resolve_fn=lambda c: None, research_fn=research_fn)
    assert (summary.resolved, summary.failed, summary.llm_used) == (0, 1, 1)
    assert session.exec(select(JobBoard)).all() == []


def _hit(board_id):
    return ResolveResult(ats_kind="greenhouse", board_id=board_id, resolved_by="pattern", confidence=1.0)


def test_resolve_duplicate_board_does_not_abort_run(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    owner = _company(session, name="Acme Corp")
    _board(session, owner.id, board_id="acme")
    duplicate = _company(session, name="Acme Labs", domain="acmelabs.com")
    later = _company(session, name="Beta Inc", domain="beta.com")

    summary = inventory.resolve_pending(
        session,
        resolve_fn=lambda c: _hit("acme" if c.name == "Acme Labs" else "beta"),
        research_fn=lambda n, d: (None, ""),
    )

    assert (summary.resolved, summary.skipped, summary.failed) == (1, 1, 0)
    owners = {board.board_id: board.company_id for board in session.exec(select(JobBoard)).all()}
    assert owners == {"acme": owner.id, "beta": later.id}
    assert session.get(JobCompany, duplicate.id).resolve_attempts == 1


def test_resolve_skips_company_attempted_recently(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    calls = []

    def resolve_fn(company):
        calls.append(company.id)

    for _ in range(2):
        inventory.resolve_pending(session, resolve_fn=resolve_fn, research_fn=lambda n, d: (None, ""))

    assert calls == [company.id]
    refreshed = session.get(JobCompany, company.id)
    assert refreshed.resolve_attempts == 1
    assert refreshed.resolve_attempted_at is not None


def test_resolve_retries_company_after_retry_window(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", lambda: _settings(resolve_retry_days=7))
    company = _company(session)
    company.resolve_attempts = 1
    company.resolve_attempted_at = utcnow() - timedelta(days=8)
    session.add(company)
    session.commit()

    summary = inventory.resolve_pending(
        session, resolve_fn=lambda c: _hit("acme"), research_fn=lambda n, d: (None, "")
    )

    assert summary.resolved == 1
    assert session.get(JobCompany, company.id).resolve_attempts == 2


def test_cap_skipped_company_is_not_stamped(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", lambda: _settings(max_llm_resolves_per_run=1))
    _company(session, name="Acme Corp")
    _company(session, name="Beta Inc", domain="beta.com")
    researched = []

    def research_fn(name, domain):
        researched.append(name)
        return None, ""

    for _ in range(2):
        inventory.resolve_pending(session, resolve_fn=lambda c: None, research_fn=research_fn)

    assert sorted(researched) == ["Acme Corp", "Beta Inc"]
    assert [c.resolve_attempts for c in session.exec(select(JobCompany)).all()] == [1, 1]


# --------------------------------------------------------------------------------------------
# poll_all()
# --------------------------------------------------------------------------------------------


class FakeAdapter:
    def __init__(self, postings=None, raises=None):
        self.postings = postings or []
        self.raises = raises
        self.calls = []

    def list_postings(self, board_id):
        self.calls.append(board_id)
        if self.raises:
            raise self.raises
        return self.postings


def test_poll_all_inserts_new_posting(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    board = _board(session, company.id)
    raw = RawPosting(external_id="1", title="Engineer", url="https://acme.example/apply/1", description="desc")
    adapter = FakeAdapter(postings=[raw])

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    assert (summary.boards_polled, summary.boards_failed, summary.postings_upserted) == (1, 0, 1)
    posting = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).one()
    assert (posting.external_id, posting.title, posting.missed_polls, posting.closed_at) == ("1", "Engineer", 0, None)
    assert posting.first_seen == posting.last_seen
    refreshed_board = session.get(JobBoard, board.id)
    assert refreshed_board.last_error is None
    assert refreshed_board.last_polled_at is not None


def test_poll_all_updates_existing_posting_and_resets_missed_polls(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    board = _board(session, company.id)
    _posting(session, board.id, external_id="1", title="Old Title", missed_polls=2)
    raw = RawPosting(external_id="1", title="New Title", url="https://acme.example/apply/1", description="desc")
    adapter = FakeAdapter(postings=[raw])

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    assert summary.postings_upserted == 1
    posting = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).one()
    assert posting.title == "New Title"
    assert posting.missed_polls == 0
    assert posting.content_hash != "original-hash"


def test_poll_all_increments_missed_polls_when_absent(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    board = _board(session, company.id)
    _posting(session, board.id, external_id="1", missed_polls=0)
    adapter = FakeAdapter(postings=[])

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    posting = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).one()
    assert posting.missed_polls == 1
    assert posting.closed_at is None
    assert summary.postings_closed == 0


def test_poll_all_closes_posting_after_threshold(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", lambda: _settings(missed_polls_to_close=2))
    company = _company(session)
    board = _board(session, company.id)
    _posting(session, board.id, external_id="1", missed_polls=1)
    adapter = FakeAdapter(postings=[])

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    posting = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).one()
    assert posting.missed_polls == 2
    assert posting.closed_at is not None
    assert summary.postings_closed == 1


def test_poll_all_reopens_closed_posting_that_reappears(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    board = _board(session, company.id)
    _posting(session, board.id, external_id="1", missed_polls=3, closed_at=utcnow())
    raw = RawPosting(external_id="1", title="Engineer", url="https://acme.example/apply/1", description="desc")
    adapter = FakeAdapter(postings=[raw])

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    posting = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).one()
    assert posting.closed_at is None
    assert posting.missed_polls == 0
    assert summary.postings_reopened == 1


def test_poll_all_does_not_reincrement_already_closed_posting(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    board = _board(session, company.id)
    _posting(session, board.id, external_id="1", missed_polls=3, closed_at=utcnow())
    adapter = FakeAdapter(postings=[])

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    posting = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).one()
    assert posting.missed_polls == 3
    assert summary.postings_closed == 0


def test_poll_all_records_error_and_leaves_postings_untouched_on_failure(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    board = _board(session, company.id)
    _posting(session, board.id, external_id="1", missed_polls=0)
    adapter = FakeAdapter(raises=RuntimeError("unavailable"))

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    assert (summary.boards_polled, summary.boards_failed) == (0, 1)
    refreshed_board = session.get(JobBoard, board.id)
    assert refreshed_board.last_error == "RuntimeError"
    posting = session.exec(select(JobPosting).where(JobPosting.board_id == board.id)).one()
    assert posting.missed_polls == 0
    assert posting.closed_at is None


def test_poll_all_isolates_one_board_failure_from_another(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    bad_company = _company(session, name="Bad Co", domain="bad.com")
    bad_board = _board(session, bad_company.id, ats_kind="greenhouse", board_id="bad")
    good_company = _company(session, name="Good Co", domain="good.com")
    good_board = _board(session, good_company.id, ats_kind="lever", board_id="good")

    bad_adapter = FakeAdapter(raises=RuntimeError("boom"))
    good_raw = RawPosting(external_id="1", title="Engineer", url="https://good.example/apply/1")
    good_adapter = FakeAdapter(postings=[good_raw])

    def get_adapter_fn(kind):
        return bad_adapter if kind == "greenhouse" else good_adapter

    summary = inventory.poll_all(session, get_adapter_fn=get_adapter_fn)

    assert (summary.boards_polled, summary.boards_failed) == (1, 1)
    assert session.get(JobBoard, bad_board.id).last_error == "RuntimeError"
    assert session.get(JobBoard, good_board.id).last_error is None
    posting = session.exec(select(JobPosting).where(JobPosting.board_id == good_board.id)).one()
    assert posting.external_id == "1"


def test_poll_all_skips_muted_company_boards(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    muted = _company(session, name="Muted Co", status="muted")
    _board(session, muted.id, board_id="muted")
    active = _company(session, name="Good Co", domain="good.com")
    _board(session, active.id, board_id="good")
    adapter = FakeAdapter()

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    assert adapter.calls == ["good"]
    assert (summary.boards_polled, summary.boards_failed) == (1, 0)


def test_poll_board_upserts_one_board(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    board = _board(session, company.id)
    _board(session, company.id, board_id="other")
    raw = RawPosting(external_id="1", title="Engineer", url="https://acme.example/apply/1")
    adapter = FakeAdapter(postings=[raw])

    summary = inventory.poll_board(session, board, lambda kind: adapter)

    assert adapter.calls == ["acme"]
    assert (summary.boards_polled, summary.postings_upserted) == (1, 1)
    assert session.exec(select(JobPosting)).one().board_id == board.id
    assert session.get(JobBoard, board.id).last_polled_at is not None


# --------------------------------------------------------------------------------------------
# saved-search matches on poll
# --------------------------------------------------------------------------------------------


def _search(session, enabled=True):
    row = JobSavedSearch(name="Engineers", filters='{"title_any": ["engineer"]}', enabled=enabled)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_poll_all_records_match_for_enabled_search(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    _board(session, _company(session).id)
    search = _search(session)
    adapter = FakeAdapter(postings=[_raw()])

    inventory.poll_all(session, get_adapter_fn=lambda kind: adapter)

    match = session.exec(select(JobSearchMatch)).one()
    posting = session.exec(select(JobPosting)).one()
    assert (match.search_id, match.posting_id) == (search.id, posting.id)


def test_poll_board_records_no_match_for_disabled_search(session, board):
    _search(session, enabled=False)

    _poll(session, board, _raw())

    assert session.exec(select(JobSearchMatch)).all() == []


def test_matching_failure_does_not_fail_the_poll(session, board, monkeypatch):
    def broken(session, posting_ids):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(inventory, "match_postings", broken)

    summary = inventory.poll_all(session, get_adapter_fn=lambda kind: FakeAdapter(postings=[_raw()]))

    assert (summary.boards_polled, summary.boards_failed, summary.postings_upserted) == (1, 0, 1)
    assert session.exec(select(JobPosting)).one().title == "Engineer"
    stored = session.exec(select(JobBoard)).one()
    assert stored.last_error is None
    assert stored.last_polled_at is not None


def test_closed_posting_gets_no_new_match(session, board):
    _posting(session, board.id, external_id="closed", closed_at=utcnow(), missed_polls=3)
    _posting(session, board.id, external_id="closing", missed_polls=2)
    _search(session)

    summary = inventory.poll_board(session, board, lambda kind: FakeAdapter(postings=[]))

    assert summary.postings_closed == 1
    assert session.exec(select(JobSearchMatch)).all() == []


# --------------------------------------------------------------------------------------------
# normalized fields on upsert
# --------------------------------------------------------------------------------------------


def _raw(**overrides):
    fields = dict(external_id="1", title="Engineer", url="https://acme.example/apply/1", description="desc")
    fields.update(overrides)
    return RawPosting(**fields)


def _poll(session, board, raw):
    inventory.poll_board(session, board, lambda kind: FakeAdapter(postings=[raw]))
    return session.exec(select(JobPosting)).one()


@pytest.fixture
def board(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    return _board(session, _company(session).id)


def test_upsert_stores_description_text_and_posted_at(session, board):
    raw = _raw(
        description="&lt;p&gt;Build things.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Ship&lt;/li&gt;&lt;/ul&gt;",
        posted_at="2026-03-04T10:30:00-05:00",
        department="Platform",
        workplace_type="On-site",
        employment_type="Full-time",
    )

    posting = _poll(session, board, raw)

    assert posting.description_text == "Build things.\n\n- Ship"
    assert posting.posted_at == datetime(2026, 3, 4, 15, 30)
    assert (posting.department, posting.workplace_type, posting.employment_type) == (
        "Platform", "onsite", "Full-time")


def test_upsert_stores_parsed_salary_seniority_place_skills(session, board):
    raw = _raw(
        title="Senior Engineer",
        description="<p>We use Python and PostgreSQL.</p>",
        location="Austin, TX; Remote",
        comp_text="$150,000 - $180,000",
    )

    posting = _poll(session, board, raw)

    assert posting.seniority == "senior"
    assert (posting.salary_min, posting.salary_max, posting.salary_currency, posting.salary_period) == (
        150000, 180000, "USD", "year")
    assert (posting.city, posting.region, posting.country) == ("Austin", "TX", "US")
    assert posting.lat is not None and posting.lon is not None
    assert posting.workplace_type == "remote"
    assert [place["city"] for place in json.loads(posting.locations_json)] == ["Austin"]
    assert {"Python", "PostgreSQL"} <= set(json.loads(posting.skills))


def test_existing_row_without_description_is_backfilled(session, board):
    raw = _raw(title="Senior Engineer", description="<p>Python</p>")
    unchanged_hash = inventory.content_hash(raw.title, raw.description, apply_url=raw.url)
    _posting(session, board.id, title=raw.title, content_hash=unchanged_hash)

    posting = _poll(session, board, raw)

    assert posting.content_hash == unchanged_hash
    assert (posting.description_text, posting.seniority) == ("Python", "senior")


def test_unchanged_posting_is_not_renormalized(session, board, monkeypatch):
    calls = []

    def counting(value):
        calls.append(value)
        return "text"

    monkeypatch.setattr(inventory, "html_to_text", counting)

    _poll(session, board, _raw())
    posting = _poll(session, board, _raw(department="Data"))

    assert len(calls) == 1
    assert posting.department == "Data"  # not part of content_hash, so copied on every poll

    _poll(session, board, _raw(description="changed"))
    assert len(calls) == 2


def test_bad_posted_at_is_stored_as_none(session, board):
    posting = _poll(session, board, _raw(posted_at="Posted recently"))

    assert posting.posted_at is None
    assert posting.description_text == "desc"


@pytest.mark.parametrize("text, expected", [
    ("Posted Today", datetime(2026, 3, 31)),
    ("Posted Yesterday", datetime(2026, 3, 30)),
    ("Posted 1 Day Ago", datetime(2026, 3, 30)),
    ("Posted 5 Days Ago", datetime(2026, 3, 26)),
    ("Posted 30+ Days Ago", datetime(2026, 3, 1)),
    ("2026-03-04", datetime(2026, 3, 4)),
    ("2026-03-04T10:30:00-05:00", datetime(2026, 3, 4, 15, 30)),
    ("Posted Soon", None),
    (None, None),
])
def test_parse_posted_at(text, expected):
    assert inventory._parse_posted_at(text, datetime(2026, 3, 31, 17, 45)) == expected


def test_open_ended_posted_at_keeps_an_earlier_stored_date(session, board, monkeypatch):
    clock = {"now": datetime(2026, 3, 31, 6)}
    monkeypatch.setattr(inventory, "utcnow", lambda: clock["now"])
    raw = _raw(posted_at="Posted 30+ Days Ago")
    assert _poll(session, board, raw).posted_at == datetime(2026, 3, 1)

    clock["now"] = datetime(2026, 4, 20, 6)
    assert _poll(session, board, raw).posted_at == datetime(2026, 3, 1)
    # An exact age is a repost, so it replaces the stored date.
    assert _poll(session, board, _raw(posted_at="Posted Today")).posted_at == datetime(2026, 4, 20)


# --------------------------------------------------------------------------------------------
# untrusted listings
# --------------------------------------------------------------------------------------------


def test_bad_posting_does_not_stop_later_boards(session, monkeypatch):
    monkeypatch.setattr(inventory, "jobs_settings", _settings)
    company = _company(session)
    odd = _board(session, company.id, ats_kind="greenhouse", board_id="odd")
    broken = _board(session, company.id, ats_kind="lever", board_id="broken")
    good = _board(session, company.id, ats_kind="ashby", board_id="good")
    broken_ids = (broken.id, _posting(session, broken.id, external_id="kept").id)
    adapters = {
        "greenhouse": FakeAdapter(postings=[
            _raw(external_id="malformed", url="http://["),
            _raw(external_id="typed", employment_type={"a": 1}, workplace_type=5, location=["x"],
                 description=None, remote="yes"),
        ]),
        # SQLite cannot store a lone surrogate, so this one fails in the write itself.
        "lever": FakeAdapter(postings=[_raw(title="bad \ud800")]),
        "ashby": FakeAdapter(postings=[_raw()]),
    }

    summary = inventory.poll_all(session, get_adapter_fn=adapters.__getitem__)

    assert (summary.boards_polled, summary.boards_failed, summary.postings_skipped) == (2, 1, 1)
    stored = session.exec(select(JobPosting).where(JobPosting.board_id == odd.id)).one()
    assert (stored.external_id, stored.employment_type, stored.workplace_type, stored.location) == (
        "typed", None, None, None)
    assert session.get(JobBoard, broken_ids[0]).last_error == "UnicodeEncodeError"
    assert session.get(JobPosting, broken_ids[1]).missed_polls == 0
    assert session.get(JobBoard, good.id).last_error is None
    assert session.exec(select(JobPosting).where(JobPosting.board_id == good.id)).one().title == "Engineer"


def test_duplicate_external_id_in_one_listing_is_stored_once(session, board):
    adapter = FakeAdapter(postings=[_raw(title="First"), _raw(title="Second")])

    summary = inventory.poll_board(session, board, lambda kind: adapter)

    assert (summary.boards_failed, summary.postings_upserted) == (0, 1)
    assert session.exec(select(JobPosting)).one().title == "First"


def test_non_http_apply_url_is_not_stored(session, board):
    urls = ["javascript:alert(1)", "data:text/html,x", "/apply/1", "", None, "HTTPS://acme.example/1"]
    adapter = FakeAdapter(postings=[_raw(external_id=str(n), url=url) for n, url in enumerate(urls)])

    summary = inventory.poll_board(session, board, lambda kind: adapter)

    assert (summary.postings_upserted, summary.postings_skipped) == (1, 5)
    assert session.exec(select(JobPosting)).one().apply_url == "HTTPS://acme.example/1"
