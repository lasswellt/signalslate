"""
Tests for the jobs search columns added to JobPosting and JobCompany.

The migration matters more than the model: data/ survives redeploys, so a database created by the
first jobs release must gain the new columns in place and keep its rows readable.
"""
import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from pipeline import db
from pipeline.db import JobCompany, JobPosting

POSTING_COLUMNS = (
    "description_text", "posted_at", "department", "workplace_type", "employment_type",
    "seniority", "salary_min", "salary_max", "salary_currency", "salary_period", "country",
    "region", "city", "lat", "lon", "locations_json", "skills",
)

V1_SCHEMA = (
    """CREATE TABLE jobcompany (
        id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, domain VARCHAR, source VARCHAR NOT NULL,
        status VARCHAR NOT NULL, first_seen DATETIME NOT NULL, last_seen DATETIME NOT NULL)""",
    """CREATE TABLE jobposting (
        id INTEGER PRIMARY KEY, board_id INTEGER NOT NULL, external_id VARCHAR NOT NULL,
        title VARCHAR NOT NULL, location VARCHAR, remote BOOLEAN, comp_text VARCHAR,
        apply_url VARCHAR NOT NULL, content_hash VARCHAR NOT NULL, first_seen DATETIME NOT NULL,
        last_seen DATETIME NOT NULL, closed_at DATETIME, missed_polls INTEGER NOT NULL,
        fit_score INTEGER, fit_reason VARCHAR, UNIQUE (board_id, external_id))""",
    """INSERT INTO jobcompany VALUES
        (1, 'Acme', 'acme.com', 'watchlist', 'active', '2026-01-01 00:00:00', '2026-01-01 00:00:00')""",
    """INSERT INTO jobposting VALUES
        (1, 1, 'job-1', 'Backend Engineer', 'Remote', 1, NULL, 'https://example.com/1', 'h1',
         '2026-01-01 00:00:00', '2026-01-01 00:00:00', NULL, 0, 80, 'fits')""",
)


def _columns(table):
    with db.engine.connect() as conn:
        return {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}


def test_v1_database_gains_search_columns():
    with db.engine.connect() as conn:
        for table in ("jobposting", "jobcompany"):
            conn.exec_driver_sql(f"DROP TABLE {table}")
        for statement in V1_SCHEMA:
            conn.exec_driver_sql(statement)
        conn.commit()

    db.init_db()

    assert set(POSTING_COLUMNS) <= _columns("jobposting")
    assert {"resolve_attempts", "resolve_attempted_at"} <= _columns("jobcompany")
    with Session(db.engine) as session:
        posting = session.exec(select(JobPosting)).one()
        assert (posting.title, posting.fit_score) == ("Backend Engineer", 80)
        assert all(getattr(posting, name) is None for name in POSTING_COLUMNS)
        company = session.exec(select(JobCompany)).one()
        assert (company.name, company.resolve_attempts, company.resolve_attempted_at) == ("Acme", 0, None)


def test_new_posting_columns_default_to_none():
    with Session(db.engine) as session:
        posting = JobPosting(
            board_id=1, external_id="job-1", title="Engineer",
            apply_url="https://example.com/1", content_hash="h1",
        )
        session.add(posting)
        session.commit()
        session.refresh(posting)
        assert all(getattr(posting, name) is None for name in POSTING_COLUMNS)

# --- saved-search and board-catalog tables: uniqueness guarantees ---



def _insert(row) -> int:
    with db.get_session() as session:
        session.add(row)
        session.commit()
        session.refresh(row)
        return row.id


def test_search_match_is_unique_per_search_and_posting():
    first = _insert(db.JobSavedSearch(name="python"))
    second = _insert(db.JobSavedSearch(name="remote"))
    _insert(db.JobSearchMatch(search_id=first, posting_id=1))
    _insert(db.JobSearchMatch(search_id=first, posting_id=2))
    _insert(db.JobSearchMatch(search_id=second, posting_id=1))
    with pytest.raises(IntegrityError):
        _insert(db.JobSearchMatch(search_id=first, posting_id=1))


def test_catalog_row_is_unique_per_kind_and_slug():
    _insert(db.JobBoardCatalog(ats_kind="greenhouse", slug="acme", dataset="example"))
    _insert(db.JobBoardCatalog(ats_kind="lever", slug="acme", dataset="example"))
    _insert(db.JobBoardCatalog(ats_kind="greenhouse", slug="globex", dataset="example"))
    with pytest.raises(IntegrityError):
        _insert(db.JobBoardCatalog(ats_kind="greenhouse", slug="acme", dataset="other"))
