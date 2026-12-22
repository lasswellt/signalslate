"""Company-attribute filters of saved searches."""
from datetime import datetime

import pytest
from pydantic import ValidationError

from pipeline.db import JobBoard, JobCompany, JobPosting
from pipeline.jobs.search import JobSearchFilters, PostingView, posting_matches
from pipeline.jobs.search_store import _view

NOW = datetime(2026, 1, 15, 12, 0, 0)


def _match(filters, **company):
    view = PostingView(title="Data Engineer", **company)
    return posting_matches(view, JobSearchFilters(**filters), NOW)


def test_industry_filter_is_a_case_insensitive_substring():
    industry = "Software development; Financial Services"
    assert _match({"industries_any": ["health", "FINANCIAL"]}, company_industry=industry)[0]
    assert _match({"industries_any": ["health"]}, company_industry=industry) == (
        False, "industries_any",
    )
    assert _match({"industries_any": ["  "]}, company_industry=industry)[0]


def test_headcount_range():
    bounds = {"headcount_min": 10, "headcount_max": 100}
    for inside in (10, 50, 100):
        assert _match(bounds, company_headcount=inside)[0]
    for outside in (9, 101):
        assert _match(bounds, company_headcount=outside) == (False, "headcount")
    assert not _match({"headcount_max": 0}, company_headcount=1)[0]
    assert _match({"headcount_min": 0}, company_headcount=0)[0]


@pytest.mark.parametrize("filters, name", [
    ({"industries_any": ["software"]}, "industries_any"),
    ({"headcount_min": 10}, "headcount"),
    ({"headcount_max": 10}, "headcount"),
    ({"founded_after": 2015}, "founded_after"),
    ({"company_public": True}, "company_public"),
])
def test_unknown_company_value_follows_include_unknown_company(filters, name):
    assert _match(filters) == (True, "")
    assert _match({**filters, "include_unknown_company": False}) == (False, name)


def test_public_true_needs_a_listed_company():
    assert _match({"company_public": True}, company_is_public=True)[0]
    assert _match({"company_public": True}, company_is_public=False) == (False, "company_public")


def test_public_false_only_excludes_listed_companies():
    filters = {"company_public": False, "include_unknown_company": False}
    assert _match(filters, company_is_public=False)[0]
    assert _match(filters)[0]
    assert _match(filters, company_is_public=True) == (False, "company_public")


def test_yc_only_needs_a_batch():
    assert _match({"yc_only": True}, company_yc_batch="W21")[0]
    for batch in (None, ""):
        assert _match({"yc_only": True}, company_yc_batch=batch) == (False, "yc_only")


def test_founded_after():
    assert _match({"founded_after": 2015}, company_founded_year=2020)[0]
    assert _match({"founded_after": 2015}, company_founded_year=2010) == (False, "founded_after")


def test_founded_after_is_inclusive():
    assert _match({"founded_after": 2015}, company_founded_year=2015)[0]
    assert not _match({"founded_after": 2015}, company_founded_year=2014)[0]


def test_headcount_min_above_max_is_rejected():
    with pytest.raises(ValidationError, match="headcount_min"):
        JobSearchFilters(headcount_min=11, headcount_max=10)
    assert JobSearchFilters(headcount_min=10, headcount_max=10)


def test_stored_filters_without_the_new_keys_still_load():
    filters = JobSearchFilters.model_validate({"title_any": ["engineer"], "min_fit_score": 50})
    assert filters.industries_any == []
    assert (filters.headcount_min, filters.headcount_max) == (None, None)
    assert (filters.company_public, filters.founded_after) == (None, None)
    assert (filters.yc_only, filters.include_unknown_company) == (False, True)


def test_store_view_carries_company_columns():
    posting = JobPosting(
        board_id=1, external_id="1", title="Data Engineer",
        apply_url="https://acme.example/apply", content_hash="hash",
    )
    board = JobBoard(
        company_id=1, ats_kind="greenhouse", board_id="acme", resolved_by="manual", confidence=1.0,
    )
    company = JobCompany(
        name="Acme", source="manual", industry="Software", headcount=42, founded_year=2019,
        is_public=False, yc_batch="S19",
    )
    view = _view(posting, board, company)
    assert (view.company_name, view.ats_kind, view.title) == ("Acme", "greenhouse", "Data Engineer")
    assert view.company_industry == "Software"
    assert view.company_headcount == 42
    assert view.company_founded_year == 2019
    assert view.company_is_public is False
    assert view.company_yc_batch == "S19"


def test_unpromoted_board_follows_unknown_rule():
    """The sweep judges a board that is not yet a company, so every company value is None."""
    filters = {
        "industries_any": ["software"], "headcount_min": 1, "company_public": True,
        "founded_after": 2000,
    }
    assert _match(filters) == (True, "")
    assert not _match({**filters, "include_unknown_company": False})[0]
    assert _match({"yc_only": True, "include_unknown_company": True}) == (False, "yc_only")


def test_internship_filter_matches_boards_that_say_intern():
    from datetime import datetime

    from pipeline.jobs.search import JobSearchFilters, PostingView, posting_matches

    wanted = JobSearchFilters(employment_types=["Internship"])
    now = datetime(2026, 12, 22)
    assert posting_matches(PostingView(title="Engineer", employment_type="Intern"), wanted, now)[0]
    assert not posting_matches(PostingView(title="Engineer", employment_type="FullTime"), wanted, now)[0]
