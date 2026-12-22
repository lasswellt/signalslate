"""
Tests for the company facts store: upsert, source precedence and the denormalized columns.
"""
from datetime import datetime

from sqlmodel import select

from pipeline import db
from pipeline.db import JobCompany, JobCompanyFact
from pipeline.jobs.company import company_host
from pipeline.jobs.company.facts import (
    Fact, apply_profile, merged_profile, replace_source, set_fact,
)

OLD = datetime(2020, 1, 1)
NOW = datetime(2026, 6, 1)


def _company(session) -> JobCompany:
    company = JobCompany(name="Acme", source="manual")
    session.add(company)
    session.commit()
    return company


def _rows(session):
    return session.exec(select(JobCompanyFact)).all()


def test_set_fact_updates_in_place():
    with db.get_session() as session:
        cid = _company(session).id
        set_fact(session, cid, "hq", "Austin", "yc", now=OLD)
        set_fact(session, cid, "hq", "Boston", "yc", source_url="https://x.test", now=NOW)
        session.commit()
        (row,) = _rows(session)
        assert (row.value, row.source_url, row.fetched_at) == ('"Boston"', "https://x.test", NOW)


def test_replace_source_drops_facts_the_source_no_longer_gives():
    with db.get_session() as session:
        cid = _company(session).id
        set_fact(session, cid, "hq", "Austin", "wikidata")
        assert replace_source(session, cid, "yc", [Fact("hq", "Boston"), Fact("yc_batch", "W20")]) == 2
        assert replace_source(session, cid, "yc", [Fact("yc_batch", "S21")]) == 1
        session.commit()
        assert sorted((r.source, r.field) for r in _rows(session)) == [
            ("wikidata", "hq"), ("yc", "yc_batch"),
        ]
        assert replace_source(session, cid, "yc", []) == 0
        assert [r.source for r in _rows(session)] == ["wikidata"]


def test_wikidata_wins_over_yc_for_industry_and_hq():
    with db.get_session() as session:
        cid = _company(session).id
        for name in ("industry", "hq"):
            set_fact(session, cid, name, "from yc", "yc", now=NOW)
            set_fact(session, cid, name, "from wikidata", "wikidata", now=OLD)
        profile = merged_profile(session, cid)
        assert [profile[n].source for n in ("industry", "hq")] == ["wikidata", "wikidata"]


def test_headcount_takes_the_most_recent_value():
    with db.get_session() as session:
        cid = _company(session).id
        set_fact(session, cid, "headcount", 10, "wikidata", as_of=OLD, now=NOW)
        set_fact(session, cid, "headcount", 50, "yc", now=NOW)
        assert merged_profile(session, cid)["headcount"].value == 50
        set_fact(session, cid, "headcount", 90, "wikidata", as_of=datetime(2027, 1, 1), now=NOW)
        assert merged_profile(session, cid)["headcount"].value == 90
        set_fact(session, cid, "headcount", 70, "wikidata", as_of=NOW, now=NOW)
        assert merged_profile(session, cid)["headcount"].source == "yc"


def test_undated_wikidata_headcount_loses_to_dated():
    with db.get_session() as session:
        cid = _company(session).id
        set_fact(session, cid, "headcount", 10, "wikidata", now=NOW)
        set_fact(session, cid, "headcount", 50, "yc", as_of=OLD, now=OLD)
        assert merged_profile(session, cid)["headcount"].value == 50


def test_merged_profile_lists_alternatives_with_sources():
    with db.get_session() as session:
        cid = _company(session).id
        set_fact(session, cid, "hq", "Austin", "wikidata", source_url="https://w.test", as_of=OLD, now=NOW)
        set_fact(session, cid, "hq", "Boston", "yc", source_url="https://y.test", now=NOW)
        chosen = merged_profile(session, cid)["hq"]
        assert (chosen.value, chosen.source_url, chosen.as_of, chosen.fetched_at) == (
            "Austin", "https://w.test", OLD, NOW,
        )
        (other,) = chosen.alternatives
        assert (other.value, other.source, other.source_url) == ("Boston", "yc", "https://y.test")
        assert other.alternatives == []


def test_apply_profile_writes_and_clears_company_columns():
    values = {
        "description": "Widgets", "industry": "Software", "hq": "Austin", "headcount": 12,
        "founded_year": 2019, "is_public": False, "ticker": "ACME",
    }
    with db.get_session() as session:
        company = _company(session)
        company.wikidata_id, company.profile_match = "Q1", "domain"
        replace_source(session, company.id, "wikidata", [Fact(k, v) for k, v in values.items()])
        set_fact(session, company.id, "yc_batch", "W20", "yc")
        apply_profile(session, company)
        session.commit()
        session.refresh(company)
        assert {k: getattr(company, k) for k in values} == values
        assert company.yc_batch == "W20"

        replace_source(session, company.id, "wikidata", [])
        replace_source(session, company.id, "yc", [])
        apply_profile(session, company)
        session.commit()
        session.refresh(company)
        assert all(getattr(company, k) is None for k in (*values, "yc_batch"))
        assert (company.wikidata_id, company.profile_match) == ("Q1", "domain")


def test_industry_column_is_union_of_sources():
    with db.get_session() as session:
        company = _company(session)
        set_fact(session, company.id, "industry", ["Fintech", "B2B"], "yc")
        set_fact(session, company.id, "industry", ["financial services", "fintech"], "wikidata")
        apply_profile(session, company)
        assert company.industry == "financial services; fintech; B2B"
        assert merged_profile(session, company.id)["industry"].source == "wikidata"


def test_bad_json_in_a_fact_is_skipped_not_raised(caplog):
    with db.get_session() as session:
        cid = _company(session).id
        session.add(JobCompanyFact(company_id=cid, field="hq", value="{oops", source="wikidata"))
        set_fact(session, cid, "hq", "Boston", "yc")
        assert merged_profile(session, cid)["hq"].value == "Boston"
        assert "JSONDecodeError" in caplog.text and "oops" not in caplog.text


def test_company_host_normalizes_and_rejects():
    for value in (
        "Acme.com", "www.acme.com", "WWW.ACME.COM", "https://www.acme.com:8080/x",
        "http://acme.com/a//b?u=1", " acme.com ",
    ):
        assert company_host(value) == "acme.com", value
    for value in (None, "", "   ", "acme", "www.com", "ac me.com", "ac\nme.com", 'a".com', "http://["):
        assert company_host(value) is None, value
