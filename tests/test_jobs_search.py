"""The saved-search matcher: pure functions, so plain views and a fixed clock are enough."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from pipeline.jobs.search import JobSearchFilters, PostingView, posting_matches

NOW = datetime(2026, 12, 22, 12, 0)
AUSTIN = {"label": "Austin", "lat": 30.2672, "lon": -97.7431, "radius_km": 50, "country": "US"}


def _view(**fields):
    fields.setdefault("title", "Senior Data Engineer")
    return PostingView(**fields)


def _match(view, ignore_fit=False, **filters):
    return posting_matches(view, JobSearchFilters(**filters), NOW, ignore_fit=ignore_fit)


def _places(*places):
    return json.dumps([{"country": c, "lat": lat, "lon": lon} for c, lat, lon in places])


def test_empty_filters_match_everything():
    assert _match(_view()) == (True, "")
    assert _match(PostingView(title="")) == (True, "")


def test_title_any_all_none():
    view = _view()
    assert _match(view, title_any=["designer", "engineer"])[0]
    assert _match(view, title_any=["designer"]) == (False, "title_any")
    assert _match(view, title_all=["data", "senior"])[0]
    assert _match(view, title_all=["data", "manager"]) == (False, "title_all")
    assert _match(view, title_none=["manager"])[0]
    assert _match(view, title_none=["senior"]) == (False, "title_none")
    assert not _match(view, title_any=["engine"])[0]
    assert not _match(_view(title="C++ Developer"), title_any=["C"])[0]
    described = _view(description_text="We use Airflow daily.", skills='["Python"]')
    assert _match(described, keywords_all=["airflow"], skills_any=["python"])[0]
    assert _match(described, keywords_none=["airflow"]) == (False, "keywords_none")
    assert _match(described, skills_all=["Python", "Rust"]) == (False, "skills_all")


def test_quoted_phrase_matches_as_phrase():
    split = _view(title="Engineer, Data Platform")
    assert _match(split, title_any=["data engineer"])[0]
    assert not _match(split, title_any=['"data engineer"'])[0]
    assert _match(_view(), title_any=['"data engineer"'])[0]


def test_location_inside_and_outside_radius():
    round_rock = _view(country="US", lat=30.5083, lon=-97.6789)
    dallas = _view(country="US", lat=32.7767, lon=-96.797)
    assert _match(round_rock, locations=[AUSTIN])[0]
    assert _match(dallas, locations=[AUSTIN]) == (False, "locations")
    second = _view(locations_json=_places(("US", 32.7767, -96.797), ("US", 30.2672, -97.7431)))
    assert _match(second, locations=[AUSTIN])[0]
    assert _match(dallas, countries=["us"])[0]
    assert _match(dallas, countries=["CA"]) == (False, "countries")


def test_unknown_location_follows_include_flag():
    assert _match(_view(), locations=[AUSTIN])[0]
    assert _match(_view(), locations=[AUSTIN], include_unknown_location=False) == (
        False, "locations")
    assert not _match(_view(), countries=["US"], include_unknown_location=False)[0]
    # A country-only place elsewhere is known to be outside, not unknown.
    assert not _match(_view(country="DE"), locations=[AUSTIN])[0]


def test_remote_workplace_filter():
    remote = _view(remote=True, country="US")
    assert _match(remote, workplace=["remote"])[0]
    assert _match(_view(workplace_type="OnSite"), workplace=["remote"]) == (False, "workplace")
    assert _match(_view(workplace_type="hybrid", remote=True), workplace=["remote"])[0] is False
    assert _match(_view(remote=False), workplace=["remote"])[0] is False
    assert _match(_view(), workplace=["remote"])[0]
    assert not _match(_view(), workplace=["remote"], include_unknown_location=False)[0]
    assert _match(remote, workplace=["remote", "onsite"], locations=[AUSTIN],
                  include_unknown_location=False)[0]


def test_salary_floor_and_unknown_salary_flag():
    paid = _view(salary_min=120_000, salary_max=160_000, salary_currency="USD")
    assert _match(paid, salary_min=150_000)[0]
    assert _match(paid, salary_min=170_000) == (False, "salary_min")
    for unknown in (_view(), _view(salary_max=90_000, salary_currency="EUR")):
        assert _match(unknown, salary_min=150_000)[0]
        assert _match(unknown, salary_min=150_000, include_unknown_salary=False) == (
            False, "unknown_salary")


def test_posted_within_days():
    fresh = _view(posted_at=NOW - timedelta(days=2))
    old = _view(posted_at=(NOW - timedelta(days=9)).replace(tzinfo=timezone.utc))
    assert _match(fresh, posted_within_days=7)[0]
    assert _match(old, posted_within_days=7) == (False, "posted_within_days")
    assert not _match(_view(first_seen=NOW - timedelta(days=9)), posted_within_days=7)[0]
    assert _match(_view(), posted_within_days=7)[0]


def test_min_fit_score_excludes_unscored_unless_ignored():
    assert _match(_view(), min_fit_score=60) == (False, "min_fit_score")
    assert _match(_view(), ignore_fit=True, min_fit_score=60)[0]
    assert _match(_view(fit_score=60), min_fit_score=60)[0]
    assert not _match(_view(fit_score=59), min_fit_score=60)[0]
    other = _view(seniority="senior", employment_type="FullTime", company_name="Acme Inc",
                  ats_kind="lever")
    assert _match(other, seniority=["senior"], employment_types=["Full-time"],
                  ats_kinds=["lever"])[0]
    assert _match(other, seniority=["junior"]) == (False, "seniority")
    assert _match(other, employment_types=["contract"]) == (False, "employment_types")
    assert _match(other, companies_none=["acme"]) == (False, "companies_none")
    assert _match(other, ats_kinds=["ashby"]) == (False, "ats_kinds")


def test_unknown_filter_key_is_rejected():
    with pytest.raises(ValidationError):
        JobSearchFilters(title_anyy=["x"])
    with pytest.raises(ValidationError):
        JobSearchFilters(locations=[{**AUSTIN, "radius": 1}])
