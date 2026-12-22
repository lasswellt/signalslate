import time

import pytest

from pipeline.jobs.geo import haversine_km, parse_location, suggest_places
from pipeline.jobs.normalize import html_to_text, parse_seniority


def _summary(text):
    return [(p.city, p.region, p.country) for p in parse_location(text).places]


def test_parse_city_state():
    place = parse_location("Austin, TX").places[0]
    assert (place.city, place.region, place.country) == ("Austin", "TX", "US")
    assert place.lat == pytest.approx(30.27, abs=0.1)
    assert place.lon == pytest.approx(-97.74, abs=0.1)
    assert place.geoname_id
    assert _summary("San Francisco, California, United States") == [("San Francisco", "CA", "US")]
    assert _summary("New York, NY") == [("New York City", "NY", "US")]
    assert _summary("Washington, D.C.") == [("Washington", "DC", "US")]
    # State codes that are also English words.
    assert _summary("Portland, OR") == [("Portland", "OR", "US")]
    assert _summary("Gary, IN") == [("Gary", "IN", "US")]


def test_parse_city_country():
    assert _summary("London, United Kingdom") == [("London", None, "GB")]
    # "DE" and "CA" also name US states; the city decides.
    assert _summary("Berlin, DE") == [("Berlin", None, "DE")]
    assert _summary("Toronto, CA") == [("Toronto", "ON", "CA")]
    assert _summary("Toronto, ON, Canada") == [("Toronto", "ON", "CA")]
    assert _summary("Paris, Ile-de-France") == [("Paris", None, "FR")]


@pytest.mark.parametrize("text, city, country, lat, lon", [
    ("Singapore", "Singapore", "SG", 1.29, 103.85),
    ("Singapore, Singapore", "Singapore", "SG", 1.29, 103.85),
    ("Singapore, SG", "Singapore", "SG", 1.29, 103.85),
    ("Remote - Singapore", "Singapore", "SG", 1.29, 103.85),
    ("Hong Kong", "Hong Kong", "HK", 22.28, 114.17),
])
def test_country_named_like_its_city_gets_the_city(text, city, country, lat, lon):
    [place] = parse_location(text).places
    assert (place.city, place.country) == (city, country)
    assert (place.lat, place.lon) == (pytest.approx(lat, abs=0.1), pytest.approx(lon, abs=0.1))
    assert place.geoname_id


def test_country_without_a_namesake_city_has_no_coordinates():
    [place] = parse_location("Germany").places
    assert (place.city, place.country, place.lat, place.lon) == (None, "DE", None, None)


def test_country_named_like_its_city_still_yields_to_another_city():
    assert _summary("Luxembourg - Esch-sur-Alzette") == [("Esch-sur-Alzette", None, "LU")]
    assert _summary("Changi, Singapore") == [("Changi", None, None), ("Singapore", None, "SG")]


def test_parse_multi_location():
    expected = [("Austin", "TX", "US"), ("Denver", "CO", "US")]
    for text in ("Austin, TX; Denver, CO", "Austin, TX | Denver, CO", "Austin, TX / Denver, CO",
                 "Austin, TX, Denver, CO"):
        assert _summary(text) == expected, text
    assert _summary("Boston, New York") == [("Boston", "MA", "US"), ("New York City", "NY", "US")]
    assert _summary("US - Austin, TX") == [("Austin", "TX", "US")]
    assert _summary("Austin, TX or Denver, CO") == expected


def test_parse_remote_with_country():
    for text in ("Remote - US", "Remote (United States)", "US Remote", "Remote-US",
                 "Remote in the US", "Remote, US only"):
        parsed = parse_location(text)
        assert parsed.remote and not parsed.hybrid, text
        assert _summary(text) == [(None, None, "US")], text
    hybrid = parse_location("Hybrid - Austin, TX")
    assert hybrid.hybrid and not hybrid.remote
    assert [p.city for p in hybrid.places] == ["Austin"]


def test_ambiguous_city_prefers_largest():
    assert _summary("Portland") == [("Portland", "OR", "US")]
    assert _summary("London") == [("London", None, "GB")]
    assert _summary("Portland, ME") == [("Portland", "ME", "US")]


def test_unknown_place_has_no_coordinates():
    for text in ("Zzyzxville", "Zzyzxville, TX"):
        place = parse_location(text).places[0]
        assert place.city == "Zzyzxville"
        assert (place.lat, place.lon, place.geoname_id) == (None, None, None)
    assert parse_location("Remote - Anywhere").places == []
    assert parse_location(None).places == []
    assert parse_location("").places == []


def test_suggest_places_prefix():
    found = suggest_places("san fran", limit=3)
    assert found[0].city == "San Francisco" and found[0].region == "CA"
    assert 0 < len(found) <= 3
    assert len(suggest_places("san")) == 10
    assert len({p.geoname_id for p in suggest_places("san")}) == 10
    assert suggest_places("  ") == []


def test_haversine_known_distance():
    # London to Paris is about 344 km.
    assert haversine_km(51.5074, -0.1278, 48.8566, 2.3522) == pytest.approx(344, abs=2)
    assert haversine_km(10.0, 20.0, 10.0, 20.0) == 0


def test_long_title_and_location_are_bounded():
    def timed(parse, text):
        started = time.perf_counter()
        result = parse(text)
        assert time.perf_counter() - started < 0.5
        return result

    parse_location("Austin, TX")  # the city index loads once; keep that out of the timings
    timed(parse_location, "a" + " " * 8000 + "b")
    many = timed(parse_location, "; ".join(f"Town{i}" for i in range(8000)))
    assert [p.city for p in many.places[:2]] == ["Town0", "Town1"]
    timed(parse_seniority, "chief " * 40000)
    assert len(html_to_text("word " * 40000)) == 100_000
    assert len(html_to_text("<p>" + "word " * 40000 + "</p>")) == 100_000
