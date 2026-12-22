"""
Tests for the posting-derived company stats and weekly snapshots.
"""
import itertools
from datetime import datetime, timedelta

from sqlmodel import select

from pipeline import db
from pipeline.db import JobBoard, JobCompany, JobCompanyStat, JobPosting
from pipeline.jobs.company.derived import derive_all
from pipeline.jobs.company.facts import merged_profile

NOW = datetime(2026, 6, 3, 12)  # a Wednesday; the week starts 2026-06-01
_ids = itertools.count()


def _board(session, status="active") -> tuple[int, int]:
    company = JobCompany(name="Acme", source="manual", status=status)
    session.add(company)
    session.commit()
    board = JobBoard(
        company_id=company.id, ats_kind="greenhouse", board_id=f"b{next(_ids)}",
        resolved_by="manual", confidence=1.0,
    )
    session.add(board)
    session.commit()
    return company.id, board.id


def _post(session, board_id, **fields) -> JobPosting:
    number = next(_ids)
    fields.setdefault("first_seen", NOW)
    posting = JobPosting(
        board_id=board_id, external_id=str(number), title="Engineer",
        apply_url="https://x.test", content_hash="h", **fields,
    )
    session.add(posting)
    session.commit()
    return posting


def _values(session, company_id) -> dict:
    return {name: claim.value for name, claim in merged_profile(session, company_id).items()}


def test_open_postings_and_workplace_mix():
    with db.get_session() as session:
        cid, bid = _board(session)
        _post(session, bid, workplace_type="onsite", department="R&D", city="Austin", country="US")
        _post(session, bid, workplace_type="hybrid", location="Somewhere")
        _post(session, bid, remote=True)
        _post(session, bid)
        summary = derive_all(session, now=NOW)
        values = _values(session, cid)
        assert (summary.companies, summary.facts_written) == (1, len(values))
        assert values["open_postings"] == 4
        assert values["workplace_mix"] == {"remote": 1, "hybrid": 1, "onsite": 1, "unknown": 1}
        assert values["departments"] == [{"name": "R&D", "count": 1}]
        assert values["top_locations"] == [
            {"name": "Austin, US", "count": 1}, {"name": "Somewhere", "count": 1},
        ]


def test_remote_policy_needs_three_known_postings():
    with db.get_session() as session:
        cid, bid = _board(session)
        _post(session, bid, workplace_type="remote")
        _post(session, bid, workplace_type="remote")
        _post(session, bid)
        derive_all(session, now=NOW)
        assert "remote_policy" not in _values(session, cid)
        _post(session, bid, workplace_type="onsite")
        derive_all(session, now=NOW)
        assert _values(session, cid)["remote_policy"] == "remote-first"
        _post(session, bid, workplace_type="onsite")
        derive_all(session, now=NOW)
        assert _values(session, cid)["remote_policy"] == "mixed"


def test_salary_range_uses_most_common_currency():
    with db.get_session() as session:
        cid, bid = _board(session)
        _post(session, bid, salary_min=100, salary_max=150, salary_currency="USD")
        _post(session, bid, salary_min=200, salary_currency="USD")
        _post(session, bid, salary_min=1, salary_max=999, salary_currency="EUR")
        derive_all(session, now=NOW)
        assert _values(session, cid)["salary_range"] == {
            "min": 100, "max": 200, "currency": "USD", "postings": 2,
        }


def test_top_skills_counts_across_postings():
    with db.get_session() as session:
        cid, bid = _board(session)
        _post(session, bid, skills='["Python", "SQL"]')
        _post(session, bid, skills='["Python", "Go"]')
        _post(session, bid, skills="not json")
        derive_all(session, now=NOW)
        assert _values(session, cid)["top_skills"] == [
            {"name": "Python", "count": 2}, {"name": "Go", "count": 1}, {"name": "SQL", "count": 1},
        ]


def test_closed_postings_and_muted_companies_are_ignored():
    with db.get_session() as session:
        cid, bid = _board(session)
        muted, muted_bid = _board(session, status="muted")
        _post(session, bid)
        _post(session, bid, closed_at=NOW)
        _post(session, muted_bid)
        assert derive_all(session, now=NOW).companies == 1
        assert _values(session, cid)["open_postings"] == 1
        assert _values(session, muted) == {}


def test_weekly_stat_is_upserted_once_per_week():
    with db.get_session() as session:
        cid, bid = _board(session)
        _post(session, bid)
        derive_all(session, now=NOW)
        _post(session, bid)
        derive_all(session, now=NOW + timedelta(days=4))
        (stat,) = session.exec(select(JobCompanyStat)).all()
        assert (stat.company_id, stat.week_start, stat.open_postings) == (cid, "2026-06-01", 2)


def test_hiring_trend_compares_with_a_snapshot_at_least_three_weeks_old():
    with db.get_session() as session:
        cid, bid = _board(session)
        _post(session, bid)
        for week, count in (("2026-05-04", 9), ("2026-05-11", 5), ("2026-05-18", 7)):
            session.add(JobCompanyStat(company_id=cid, week_start=week, open_postings=count))
        derive_all(session, now=NOW)
        assert _values(session, cid)["hiring_trend"] == {
            "current": 1, "previous": 5, "previous_week": "2026-05-11", "delta": -4,
        }


def test_company_with_no_open_postings_drops_derived_facts():
    with db.get_session() as session:
        cid, bid = _board(session)
        posting = _post(session, bid, skills='["Python"]', workplace_type="remote")
        derive_all(session, now=NOW)
        posting.closed_at = NOW
        session.add(posting)
        derive_all(session, now=NOW)
        assert _values(session, cid) == {"open_postings": 0}
        (stat,) = session.exec(select(JobCompanyStat)).all()
        assert stat.open_postings == 0


def test_stale_share_needs_five_open_postings():
    old = NOW - timedelta(days=91)
    with db.get_session() as session:
        cid, bid = _board(session)
        _post(session, bid, posted_at=old)
        _post(session, bid, first_seen=old)
        _post(session, bid, first_seen=old, posted_at=NOW)
        _post(session, bid)
        derive_all(session, now=NOW)
        assert "stale_share" not in _values(session, cid)
        _post(session, bid)
        _post(session, bid)
        derive_all(session, now=NOW)
        assert _values(session, cid)["stale_share"] == 0.33


def test_salary_range_ignores_extremes_once_there_are_ten_postings():
    from types import SimpleNamespace

    from pipeline.jobs.company import derived

    def row(low, high):
        return SimpleNamespace(salary_min=low, salary_max=high, salary_currency="USD")

    rows = [row(100_000 + i * 1_000, 150_000 + i * 1_000) for i in range(18)]
    rows += [row(10_000, 12_000), row(200_000, 900_000)]
    found = derived._salary_range(rows)
    assert (found["min"], found["max"], found["postings"]) == (101_000, 166_000, 20)
    # Too few postings to call anything an outlier: the plain minimum and maximum stand.
    few = derived._salary_range(rows[:3] + [row(10_000, 12_000)])
    assert (few["min"], few["max"]) == (10_000, 152_000)


def test_commit_every_releases_the_write_lock_between_batches(monkeypatch):
    from pipeline import db
    from pipeline.db import JobBoard, JobCompany, JobPosting
    from pipeline.jobs.company import derived

    with db.get_session() as session:
        for n in range(5):
            company = JobCompany(name=f"Co {n}", source="manual")
            session.add(company)
            session.commit()
            board = JobBoard(company_id=company.id, ats_kind="greenhouse", board_id=f"co{n}",
                             resolved_by="manual", confidence=1.0)
            session.add(board)
            session.commit()
            session.add(JobPosting(board_id=board.id, external_id="1", title="Engineer",
                                   apply_url="https://co.example/1", content_hash="h"))
            session.commit()
        commits = []
        real = session.commit
        monkeypatch.setattr(session, "commit", lambda: (commits.append(1), real())[1])
        assert derived.derive_all(session, commit_every=2).companies == 5
        assert len(commits) == 2


def test_weekly_counts_older_than_a_year_are_dropped():
    from datetime import datetime

    from sqlmodel import select

    from pipeline import db
    from pipeline.db import JobCompany, JobCompanyStat
    from pipeline.jobs.company import derived

    with db.get_session() as session:
        company = JobCompany(name="Acme", source="manual")
        session.add(company)
        session.commit()
        for week in ("2024-01-01", "2026-06-01"):
            session.add(JobCompanyStat(company_id=company.id, week_start=week, open_postings=3))
        session.commit()

        derived.derive_all(session, now=datetime(2026, 12, 22))
        session.commit()

        assert session.exec(select(JobCompanyStat.week_start)).all() == ["2026-06-01"]


def test_remote_policy_needs_most_postings_to_state_a_workplace():
    from pipeline.jobs.company.derived import _remote_policy

    assert _remote_policy({"remote": 112, "hybrid": 2, "onsite": 0, "unknown": 614}) is None
    assert _remote_policy({"remote": 112, "hybrid": 2, "onsite": 0, "unknown": 20}) == "remote-first"


def test_department_names_lose_a_cost_center_prefix_only_when_most_have_one():
    from pipeline.jobs.company.derived import _departments

    numbered = _departments(["1185 Sales (EMEA)", "1195 Sales (APAC)", "8811 Product Design", "Legal"])
    assert set(numbered) == {"Sales (EMEA)", "Sales (APAC)", "Product Design", "Legal"}

    assert set(_departments(["2024 Interns", "Engineering", "Sales"])) == {"2024 Interns", "Engineering", "Sales"}
