"""
Tests for the YC directory source: host-only matching and the facts read from a row.
"""
from pipeline.jobs.company.yc import facts_for, load_directory

PAGE = "https://www.ycombinator.com/companies/stripe"


def _row(**overrides):
    row = {
        "name": "Stripe",
        "website": "http://stripe.com",
        "one_liner": "Economic infrastructure for the internet.",
        "team_size": 7000,
        "industry": "Fintech",
        "subindustry": "Fintech -> Payments",
        "tags": ["Fintech", "SaaS"],
        "batch": "Summer 2009",
        "status": "Active",
        "stage": "Growth",
        "all_locations": "San Francisco, CA, USA; Dublin, Ireland",
        "url": PAGE,
    }
    row.update(overrides)
    return row


def _directory(*rows):
    return load_directory(fetch_fn=lambda url: (list(rows), "ok", None))


def _values(directory, host="stripe.com"):
    return {fact.field: fact.value for fact in facts_for(directory, host)}


def test_matches_by_website_host_ignoring_www_and_scheme():
    for website in ("https://www.Stripe.com/about", "stripe.com", "http://stripe.com"):
        assert _values(_directory(_row(website=website)))["yc_batch"] == "Summer 2009"


def test_no_host_gives_no_facts():
    directory = _directory(_row(), _row(name="Blank", website=""))
    assert facts_for(directory, None) == []
    assert facts_for(directory, "") == []


def test_same_name_other_host_does_not_match():
    assert facts_for(_directory(_row()), "stripe.io") == []


def test_facts_for_a_directory_row():
    facts = facts_for(_directory(_row()), "stripe.com")
    assert {fact.field: fact.value for fact in facts} == {
        "yc_batch": "Summer 2009",
        "yc_status": "Active",
        "yc_stage": "Growth",
        "yc_url": PAGE,
        "description": "Economic infrastructure for the internet.",
        "industry": ["Fintech", "Payments"],
        "tags": ["Fintech", "SaaS"],
        "hq": "San Francisco, CA, USA",
        "website": "http://stripe.com",
        "headcount": 7000,
    }
    assert all(fact.source_url == PAGE and fact.as_of is None for fact in facts)
    sparse = _values(_directory(_row(
        one_liner="", subindustry="Fintech", tags=[], all_locations="", stage=None,
    )))
    assert sparse["industry"] == ["Fintech"]
    assert not {"description", "tags", "hq", "yc_stage"} & sparse.keys()


def test_zero_team_size_gives_no_headcount():
    for team_size in (0, -1, None, "7000", True):
        assert "headcount" not in _values(_directory(_row(team_size=team_size)))


def test_directory_load_failure_returns_none():
    assert load_directory(fetch_fn=lambda url: (None, "unavailable", "Timeout")) is None
    assert load_directory(fetch_fn=lambda url: ({"message": "nope"}, "ok", None)) is None


def test_malformed_rows_are_skipped():
    directory = _directory(
        "junk", None, {"website": "http://noname.com"}, _row(name="  "),
        _row(website=None), _row(),
    )
    assert list(directory.by_host) == ["stripe.com"]
    assert _values(directory)["headcount"] == 7000


def test_inactive_company_gives_no_headcount():
    for status in ("Acquired", "Inactive", None):
        assert "headcount" not in _values(_directory(_row(status=status)))
    assert _values(_directory(_row(status="Public")))["headcount"] == 7000


def test_host_on_two_rows_is_ambiguous():
    rows = [_row(), _row(name="Other", website="https://www.stripe.com/x")]
    assert facts_for(_directory(*rows), "stripe.com") == []
    # A third claimant must not bring the host back.
    assert facts_for(_directory(*rows, _row(name="Third")), "stripe.com") == []


def test_page_on_a_shared_site_is_not_indexed_under_that_site():
    rows = [
        {"name": "Live Producer", "website": "http://facebook.com/live/producer", "status": "Active"},
        {"name": "Flexport", "website": "https://www.flexport.com/careers/jobs/", "status": "Active"},
    ]
    directory = load_directory(fetch_fn=lambda url, **kwargs: (rows, "ok", None))
    assert facts_for(directory, "facebook.com") == []
    assert facts_for(directory, "flexport.com") != []
