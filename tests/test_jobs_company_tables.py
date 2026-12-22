"""
Tests for the company profile tables, the profile columns on JobCompany and their settings.

As with the search columns, the migration matters more than the model: data/ survives redeploys.
"""
from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from pipeline import db
from pipeline.db import JobCompany, JobCompanyFact, JobCompanyNews, JobCompanyStat
from pipeline.jobs import jobs_settings

PROFILE_COLUMNS = (
    "description", "industry", "hq", "headcount", "founded_year", "is_public", "ticker",
    "yc_batch", "wikidata_id", "profile_match", "profile_refreshed_at",
)

PRE_PROFILE_SCHEMA = (
    """CREATE TABLE jobcompany (
        id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, domain VARCHAR, source VARCHAR NOT NULL,
        status VARCHAR NOT NULL, first_seen DATETIME NOT NULL, last_seen DATETIME NOT NULL,
        resolve_attempts INTEGER NOT NULL, resolve_attempted_at DATETIME)""",
    """INSERT INTO jobcompany VALUES
        (1, 'Acme', 'acme.com', 'watchlist', 'active', '2026-01-01 00:00:00', '2026-01-01 00:00:00',
         2, NULL)""",
)


def _insert(row) -> None:
    with db.get_session() as session:
        session.add(row)
        session.commit()


def test_fact_is_unique_per_company_field_source():
    def fact(company_id=1, field="hq", source="yc"):
        return JobCompanyFact(company_id=company_id, field=field, value='"x"', source=source)

    _insert(fact())
    _insert(fact(company_id=2))
    _insert(fact(field="headcount"))
    _insert(fact(source="wikidata"))
    with pytest.raises(IntegrityError):
        _insert(fact())


def test_news_is_unique_per_company_url():
    def news(company_id=1, url="https://example.com/a"):
        return JobCompanyNews(
            company_id=company_id, title="t", url=url, source="hn",
            published_at=datetime(2026, 1, 1),
        )

    _insert(news())
    _insert(news(company_id=2))
    _insert(news(url="https://example.com/b"))
    with pytest.raises(IntegrityError):
        _insert(news())


def test_stat_is_unique_per_company_week():
    def stat(company_id=1, week_start="2026-01-05"):
        return JobCompanyStat(company_id=company_id, week_start=week_start, open_postings=3)

    _insert(stat())
    _insert(stat(company_id=2))
    _insert(stat(week_start="2026-01-12"))
    with pytest.raises(IntegrityError):
        _insert(stat())


def test_existing_database_gains_company_profile_columns():
    with db.engine.connect() as conn:
        conn.exec_driver_sql("DROP TABLE jobcompany")
        for statement in PRE_PROFILE_SCHEMA:
            conn.exec_driver_sql(statement)
        conn.commit()

    db.init_db()

    with db.engine.connect() as conn:
        on_disk = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(jobcompany)")}
    assert set(PROFILE_COLUMNS) <= on_disk
    with Session(db.engine) as session:
        company = session.exec(select(JobCompany)).one()
        assert (company.name, company.resolve_attempts) == ("Acme", 2)
        assert all(getattr(company, name) is None for name in PROFILE_COLUMNS)


def test_profile_settings_defaults_and_bounds(monkeypatch, tmp_path):
    from pipeline import health

    # A developer's real .env must not leak into the defaults.
    monkeypatch.setattr(health, "ROOT", tmp_path)

    def read(**values):
        for key, value in values.items():
            monkeypatch.setenv(f"JOBS_PROFILE_{key}", value)
        s = jobs_settings()
        return (s.profile_companies_per_run, s.profile_refresh_days,
                s.profile_delay_seconds, s.profile_sources)

    defaults = (40, 7, 1.0, ("wikidata", "yc", "hn"))
    assert read() == defaults
    assert read(COMPANIES_PER_RUN="0", REFRESH_DAYS="1", DELAY_SECONDS="0", SOURCES=" YC , hn,") == (
        0, 1, 0.0, ("yc", "hn"))
    assert read(COMPANIES_PER_RUN="-1", REFRESH_DAYS="0", DELAY_SECONDS="-1", SOURCES=" , ") == defaults
