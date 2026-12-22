"""
Tests for the Wikidata source: entity lookup and fact extraction, all against a fake fetch_fn.
"""
import json
from datetime import datetime
from pathlib import Path

from pipeline.jobs.company.wikidata import (
    REJECTED, SPARQL_URL, EntityLookup, fetch_facts, find_entity,
)

FIXTURE = Path(__file__).parent / "fixtures" / "jobs_company" / "wikidata_entity.json"
STRIPE = "Q7624104"
NOW = datetime(2026, 6, 1)
LABELS = {
    "Q837171": "financial services", "Q97466005": "payment services", "Q62": "San Francisco",
    "Q30": "United States", "Q13677": "New York Stock Exchange", "Q82059": "Nasdaq",
    "Q1": "Oldtown", "Q2": "Newtown",
}


class FakeWikidata:
    """Answers the three request kinds from canned data and records every call."""

    def __init__(self, sites=(), search=(), entities=None, fail=()):
        self.sites, self.search, self.fail = list(sites), list(search), set(fail)
        self.entities = entities or {}
        self.calls = []

    def __call__(self, url, params=None):
        kind = "sparql" if url == SPARQL_URL else params["action"]
        if kind == "wbgetentities":
            kind = params["props"]
        self.calls.append((kind, params))
        if kind in self.fail:
            return None, "unavailable", "HTTP429"
        if kind == "sparql":
            bindings = [{"item": {"value": f"http://www.wikidata.org/entity/{q}"}} for q in self.sites]
            return {"results": {"bindings": bindings}}, "ok", None
        if kind == "wbsearchentities":
            return {"search": self.search}, "ok", None
        ids = params["ids"].split("|")
        if kind == "labels":
            found = {q: {"labels": {"en": {"value": LABELS[q]}}} if q in LABELS else {"labels": {}}
                     for q in ids}
        else:
            found = {q: self.entities.get(q, {"id": q, "missing": ""}) for q in ids}
        return {"entities": found}, "ok", None

    def kinds(self):
        return [kind for kind, _ in self.calls]


def _hit(qid, label, description):
    return {"id": qid, "label": label, "description": description}


def _described(label, description):
    return {"labels": {"en": {"value": label}}, "descriptions": {"en": {"value": description}}}


def _fixture_entity():
    return json.loads(FIXTURE.read_text())["entities"][STRIPE]


def _statement(value, rank="normal", **qualifiers):
    return {
        "rank": rank,
        "mainsnak": {"datavalue": {"value": value}},
        "qualifiers": {p: [{"datavalue": {"value": v}}] for p, v in qualifiers.items()},
    }


def _time(text):
    return {"time": f"+{text}T00:00:00Z"}


def _facts(claims, method="domain", domain="acme.com"):
    fake = FakeWikidata(entities={"Q9": {"claims": claims}})
    found = fetch_facts(EntityLookup("match", "Q9", method), domain, fetch_fn=fake, now=NOW)
    return found if found is REJECTED else {f.field: f for f in found}


def _values(facts):
    return {name: fact.value for name, fact in facts.items()}


def test_domain_match_queries_all_url_variants():
    fake = FakeWikidata(sites=[STRIPE])
    result = find_entity("Stripe", "https://WWW.Stripe.com/jobs", fetch_fn=fake)
    assert result == EntityLookup("match", STRIPE, "domain")
    query = fake.calls[0][1]["query"]
    for url in ("http://stripe.com", "https://stripe.com", "http://www.stripe.com",
                "https://www.stripe.com"):
        assert f"<{url}>" in query and f"<{url}/>" in query
    assert fake.kinds() == ["sparql"]


def test_unsafe_domain_is_never_queried():
    fake = FakeWikidata()
    find_entity("Acme", 'a.com>}#"', fetch_fn=fake)
    assert fake.kinds() == ["wbsearchentities"]


def test_several_domain_hits_pick_the_single_business_entity():
    fake = FakeWikidata(sites=["Q1", "Q2"], entities={
        "Q1": _described("Apple Inc.", "American technology company"),
        "Q2": _described("Apple", "mobile app"),
    })
    assert find_entity("Apple", "apple.com", fetch_fn=fake) == EntityLookup("match", "Q1", "domain")


def test_name_match_needs_exact_label_and_business_description():
    fake = FakeWikidata(search=[
        _hit("Q1", "Stripe, Inc.", "payment technology company"),
        _hit("Q2", "Stripe Press", "publishing company"),
        _hit("Q3", "Stripe", "color band"),
    ])
    assert find_entity("Stripe", None, fetch_fn=fake) == EntityLookup("match", "Q1", "name")


def test_ambiguous_name_is_no_match():
    fake = FakeWikidata(search=[
        _hit("Q1", "Acme", "software company"), _hit("Q2", "Acme Corp", "manufacturer"),
    ])
    assert find_entity("Acme", None, fetch_fn=fake) == EntityLookup("none")


def test_facts_from_entity_fixture():
    fake = FakeWikidata(entities={STRIPE: _fixture_entity()})
    facts = fetch_facts(EntityLookup("match", STRIPE, "name"), "stripe.com", fetch_fn=fake, now=NOW)
    by_field = {f.field: f.value for f in facts}
    assert by_field == {
        "description": "Irish-American payment technology company",
        "industry": ["financial services", "payment services"],
        "hq": "San Francisco",
        "country": "United States",
        "founded_year": 2010,
        "headcount": 8000,
        "website": "https://stripe.com/",
    }
    assert {f.source_url for f in facts} == {f"https://www.wikidata.org/wiki/{STRIPE}"}


def test_headcount_uses_latest_dated_statement():
    facts = _facts({"P1128": [
        _statement({"amount": "+9999"}),
        _statement({"amount": "+8000"}, P585=_time("2022-00-00")),
        _statement({"amount": "+2500"}, P585=_time("2020-05-01")),
    ]})
    assert (facts["headcount"].value, facts["headcount"].as_of) == (8000, datetime(2022, 1, 1))


def test_deprecated_statements_are_ignored():
    facts = _facts({
        "P571": [_statement(_time("1999-00-00"), rank="deprecated"), _statement(_time("2004-00-00"))],
        "P856": [_statement("https://wrong.test", rank="deprecated")],
    })
    assert _values(facts) == {"founded_year": 2004}


def test_listed_company_is_public_with_ticker():
    facts = _facts({"P414": [
        _statement({"id": "Q13677"}, P249="OLD"),
        _statement({"id": "Q82059"}, rank="preferred", P249="ACME"),
    ]})
    assert _values(facts) == {"is_public": True, "ticker": "ACME", "exchange": "Nasdaq"}


def test_lookup_failure_is_not_no_match():
    failed = EntityLookup("failed")
    assert find_entity("Acme", None, fetch_fn=FakeWikidata(fail={"wbsearchentities"})) == failed
    labels_down = FakeWikidata(sites=["Q1", "Q2"], fail={"labels|descriptions"})
    assert find_entity("Acme", "acme.com", fetch_fn=labels_down) == failed
    error_body = lambda url, params=None: ({"error": {"code": "x"}}, "ok", None)
    assert find_entity("Acme", None, fetch_fn=error_body) == failed


def test_failed_domain_lookup_does_not_try_name():
    fake = FakeWikidata(fail={"sparql"}, search=[_hit("Q1", "Acme", "company")])
    assert find_entity("Acme", "acme.com", fetch_fn=fake) == EntityLookup("failed")
    assert fake.kinds() == ["sparql"]


def test_several_business_entities_for_one_domain_is_none():
    fake = FakeWikidata(
        sites=["Q1", "Q2"], search=[_hit("Q3", "Acme", "company")],
        entities={q: _described("Acme", "software company") for q in ("Q1", "Q2")},
    )
    assert find_entity("Acme", "acme.com", fetch_fn=fake) == EntityLookup("none")
    assert "wbsearchentities" not in fake.kinds()


def test_any_website_value_can_confirm_a_name_match():
    facts = _facts({"P856": [
        _statement("https://acme.de", rank="preferred"), _statement("http://www.acme.com/"),
    ]}, method="name")
    assert _values(facts) == {"website": "http://www.acme.com/"}


def test_name_match_with_other_website_is_rejected_sentinel():
    assert _facts({"P856": [_statement("https://other.test")]}, method="name") is REJECTED
    assert _facts({}, method="name") is REJECTED


def test_ended_listing_is_not_public():
    ended = _statement({"id": "Q13677"}, P249="WORK", P582=_time("2021-07-20"))
    assert _facts({"P414": [ended]}) == {}


def test_ended_headquarters_is_skipped():
    facts = _facts({"P159": [
        _statement({"id": "Q1"}, rank="preferred", P582=_time("2020-00-00")),
        _statement({"id": "Q2"}),
    ]})
    assert _values(facts) == {"hq": "Newtown"}


def test_fetch_facts_failure_returns_none():
    match = EntityLookup("match", STRIPE, "domain")
    for fail in ("claims|descriptions", "labels"):
        fake = FakeWikidata(entities={STRIPE: _fixture_entity()}, fail={fail})
        assert fetch_facts(match, "stripe.com", fetch_fn=fake, now=NOW) is None
    assert fetch_facts(match, "stripe.com", fetch_fn=FakeWikidata(), now=NOW) is None


def test_domain_query_asks_for_up_to_fifty_entities():
    qids = [f"Q{n}" for n in range(1, 51)]
    fake = FakeWikidata(sites=qids)
    find_entity("Acme", "acme.com", fetch_fn=fake)
    assert fake.calls[0][1]["query"].endswith("LIMIT 50")
    assert fake.calls[1][1]["ids"].split("|") == qids


def test_business_description_words_cover_contractors_and_plurals():
    from pipeline.jobs.company import wikidata

    for text in ("American defense contractor", "financial services company", "cloud services provider"):
        assert wikidata._BUSINESS_RE.search(text), text
    for text in ("family of beetles", "fictional character in the Gremlins franchise", "long, narrow band of color"):
        assert not wikidata._BUSINESS_RE.search(text), text


def test_a_product_brand_is_not_a_business_description():
    from pipeline.jobs.company import wikidata

    assert not wikidata._BUSINESS_RE.search("brand of Japanese action figures")
