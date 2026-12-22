"""
Offline place lookup over the bundled GeoNames cities15000 extract (CC BY 4.0, geonames.org).

Job ads write locations as free text, and radius search needs coordinates. A bundled file means no
rate limits and no network at runtime; a place the file does not know keeps empty coordinates
rather than a guess.

country is always an ISO 3166 alpha-2 code. region is filled only for US states and Canadian
provinces (postal abbreviations), because GeoNames' admin1 codes elsewhere are opaque numbers.

A country is a single point only when it shares its name with one of its cities (Singapore, Hong
Kong, Luxembourg). Named alone, such a country resolves to that city; any other has no coordinates.
"""
import gzip
import math
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, Optional

_DATA_PATH = Path(__file__).parent / "data" / "cities15000.tsv.gz"
_EARTH_RADIUS_KM = 6371.0088
# Some patterns below are quadratic on long runs, and boards put no limit on a location string.
_MAX_LOCATION = 500


@dataclass(frozen=True)
class Place:
    """One location; any part the text did not give (or the file does not know) is None."""
    city: Optional[str] = None
    region: Optional[str] = None
    country: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    geoname_id: Optional[int] = None


@dataclass
class ParsedLocation:
    """Every place named in one location string, plus the workplace hints found in it."""
    places: list[Place] = field(default_factory=list)
    remote: bool = False
    hybrid: bool = False


class _City(NamedTuple):
    geoname_id: int
    name: str
    country: str
    admin1: str
    lat: float
    lon: float
    population: int


class _Qualifier(NamedTuple):
    """One reading of "City, X": X as a country, or as a state/province within one."""
    country: str
    admin1: Optional[str] = None
    region: Optional[str] = None


_US_STATES = dict(pair.split(":") for pair in (
    "alabama:AL|alaska:AK|arizona:AZ|arkansas:AR|california:CA|colorado:CO|connecticut:CT|"
    "delaware:DE|district of columbia:DC|florida:FL|georgia:GA|hawaii:HI|idaho:ID|illinois:IL|"
    "indiana:IN|iowa:IA|kansas:KS|kentucky:KY|louisiana:LA|maine:ME|maryland:MD|"
    "massachusetts:MA|michigan:MI|minnesota:MN|mississippi:MS|missouri:MO|montana:MT|"
    "nebraska:NE|nevada:NV|new hampshire:NH|new jersey:NJ|new mexico:NM|new york:NY|"
    "north carolina:NC|north dakota:ND|ohio:OH|oklahoma:OK|oregon:OR|pennsylvania:PA|"
    "rhode island:RI|south carolina:SC|south dakota:SD|tennessee:TN|texas:TX|utah:UT|"
    "vermont:VT|virginia:VA|washington:WA|west virginia:WV|wisconsin:WI|wyoming:WY"
).split("|"))
_US_STATE_CODES = frozenset(_US_STATES.values())

# Postal abbreviation, full name, GeoNames admin1 code.
_CA_PROVINCES = (
    ("AB", "alberta", "01"), ("BC", "british columbia", "02"), ("MB", "manitoba", "03"),
    ("NB", "new brunswick", "04"), ("NL", "newfoundland and labrador", "05"),
    ("NS", "nova scotia", "07"), ("ON", "ontario", "08"), ("PE", "prince edward island", "09"),
    ("QC", "quebec", "10"), ("SK", "saskatchewan", "11"), ("YT", "yukon", "12"),
    ("NT", "northwest territories", "13"), ("NU", "nunavut", "14"),
)
_CA_REGION_BY_ADMIN1 = {admin1: code for code, _, admin1 in _CA_PROVINCES}

_COUNTRIES = dict(pair.split(":") for pair in (
    "united states:US|united states of america:US|usa:US|us:US|america:US|united kingdom:GB|uk:GB|"
    "great britain:GB|england:GB|scotland:GB|wales:GB|northern ireland:GB|canada:CA|mexico:MX|"
    "brazil:BR|argentina:AR|chile:CL|colombia:CO|peru:PE|uruguay:UY|costa rica:CR|panama:PA|"
    "guatemala:GT|ecuador:EC|bolivia:BO|paraguay:PY|venezuela:VE|dominican republic:DO|"
    "puerto rico:PR|jamaica:JM|ireland:IE|france:FR|germany:DE|deutschland:DE|spain:ES|"
    "portugal:PT|italy:IT|netherlands:NL|the netherlands:NL|belgium:BE|luxembourg:LU|"
    "switzerland:CH|austria:AT|denmark:DK|norway:NO|sweden:SE|finland:FI|iceland:IS|poland:PL|"
    "czech republic:CZ|czechia:CZ|slovakia:SK|hungary:HU|romania:RO|bulgaria:BG|greece:GR|"
    "croatia:HR|slovenia:SI|serbia:RS|bosnia and herzegovina:BA|albania:AL|north macedonia:MK|"
    "montenegro:ME|estonia:EE|latvia:LV|lithuania:LT|ukraine:UA|belarus:BY|moldova:MD|russia:RU|"
    "turkey:TR|turkiye:TR|cyprus:CY|malta:MT|israel:IL|united arab emirates:AE|uae:AE|"
    "saudi arabia:SA|qatar:QA|kuwait:KW|bahrain:BH|oman:OM|jordan:JO|lebanon:LB|egypt:EG|"
    "morocco:MA|algeria:DZ|tunisia:TN|nigeria:NG|ghana:GH|kenya:KE|ethiopia:ET|uganda:UG|"
    "tanzania:TZ|rwanda:RW|senegal:SN|south africa:ZA|india:IN|pakistan:PK|bangladesh:BD|"
    "sri lanka:LK|nepal:NP|china:CN|hong kong:HK|taiwan:TW|japan:JP|south korea:KR|korea:KR|"
    "singapore:SG|malaysia:MY|indonesia:ID|thailand:TH|vietnam:VN|viet nam:VN|philippines:PH|"
    "cambodia:KH|myanmar:MM|australia:AU|new zealand:NZ|armenia:AM|azerbaijan:AZ|kazakhstan:KZ|"
    "uzbekistan:UZ"
).split("|"))
_COUNTRY_CODES = frozenset(_COUNTRIES.values())

# Common ad spellings that differ from the GeoNames name.
_CITY_ALIASES = {
    "new york": "new york city", "nyc": "new york city", "sf": "san francisco",
    "bangalore": "bengaluru", "washington dc": "washington", "munchen": "munich",
    "saint louis": "st louis", "saint paul": "st paul",
}

# Words that look like a place slot but name no place.
_NOT_PLACES = frozenset({
    "anywhere", "worldwide", "global", "globally", "multiple locations", "multiple", "various",
    "various locations", "flexible", "hq", "headquarters", "office", "location", "locations",
    "emea", "apac", "latam", "europe", "asia", "africa", "north america", "south america",
    "latin america", "americas", "nationwide", "tbd", "na", "n a",
})

# Lowercase "or" only: uppercase "OR" is Oregon.
_SEGMENT_SPLIT = re.compile(r"[;|/]|\sor\s")
_REMOTE = re.compile(r"\b(?:fully[ -]remote|remote(?:[ -]first)?|work from home|wfh)\b", re.I)
_HYBRID = re.compile(r"\bhybrid\b", re.I)
_ONSITE = re.compile(r"\b(?:on[ -]?site|in[ -]office)\b", re.I)
_PART_SPLIT = re.compile(r"[,()\[\]:]|\s[-–—]\s|[–—]")
_LEADING_FILLER = re.compile(r"^(?:(?:or|and|in|within|from|the|based|greater)\s+)+", re.I)
_TRAILING_FILLER = re.compile(
    r"(?:\s+(?:only|based|or|and|(?:bay |metro(?:politan)? )?area|metro|\d{5}(?:-\d{4})?))+$", re.I)


def _key(text: str) -> str:
    """Comparison form: accents, case, periods, apostrophes and hyphens never distinguish places."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    folded = folded.casefold().replace(".", "").replace("'", "").replace("-", " ")
    return " ".join(folded.split())


@lru_cache(maxsize=1)
def _index() -> dict[str, list[_City]]:
    """Name key to cities, most populous first. Read once, on first use."""
    index: dict[str, list[_City]] = {}
    with gzip.open(_DATA_PATH, "rt", encoding="utf-8") as fh:
        for line in fh:
            gid, name, ascii_name, country, admin1, lat, lon, population = line.rstrip(
                "\n").split("\t")
            city = _City(int(gid), name, country, admin1, float(lat), float(lon), int(population))
            for key in {_key(name), _key(ascii_name)} - {""}:
                index.setdefault(key, []).append(city)
    for cities in index.values():
        cities.sort(key=lambda c: -c.population)
    return index


def _cities(key: str) -> list[_City]:
    return _index().get(_CITY_ALIASES.get(key, key), [])


@lru_cache(maxsize=1)
def _namesake_cities() -> dict[str, _City]:
    """Country code to the city that shares the country's name, for the countries that have one."""
    found = {}
    for name, country in _COUNTRIES.items():
        city = next((c for c in _cities(name) if c.country == country), None)
        if city:
            found[country] = city
    return found


def _place_from_city(city: _City) -> Place:
    region = None
    if city.country == "US":
        region = city.admin1
    elif city.country == "CA":
        region = _CA_REGION_BY_ADMIN1.get(city.admin1)
    return Place(city.name, region, city.country, city.lat, city.lon, city.geoname_id)


def _qualifiers(text: str) -> list[_Qualifier]:
    """
    Every way to read a part as a state, province or country, most likely first. Several can apply
    ("CA" is California or Canada); the city it qualifies decides which one holds.
    """
    key = _key(text)
    code = text.replace(".", "").strip()
    found = []
    state = _US_STATES.get(key) or (code if code in _US_STATE_CODES else None)
    if state:
        found.append(_Qualifier("US", state, state))
    for abbreviation, name, admin1 in _CA_PROVINCES:
        if key == name or code == abbreviation:
            found.append(_Qualifier("CA", admin1, abbreviation))
    country = _COUNTRIES.get(key) or (code if code in _COUNTRY_CODES else None)
    if country:
        found.append(_Qualifier(country))
    return found


def _matches(city: _City, qualifier: _Qualifier) -> bool:
    return city.country == qualifier.country and qualifier.admin1 in (None, city.admin1)


def _lone_place(part: str) -> Optional[Place]:
    """A part with no preceding city: a country, a state, a city, or an unknown name."""
    key = _key(part)
    if key in _COUNTRIES:
        return Place(country=_COUNTRIES[key])
    # "New York" and "Washington" alone usually mean the city, not the state.
    if key in _US_STATES and key not in ("new york", "washington"):
        return Place(region=_US_STATES[key], country="US")
    cities = _cities(key)
    if cities:
        return _place_from_city(cities[0])
    readings = _qualifiers(part)
    if readings:
        return Place(region=readings[0].region, country=readings[0].country)
    return Place(city=part)


def _parse_parts(parts: list[str]) -> list[Place]:
    """
    Walks comma-separated parts, letting each city absorb the state/country parts after it, so
    "Austin, TX, New York, NY" yields two places.
    """
    places = []
    i = 0
    while i < len(parts):
        part = parts[i]
        i += 1
        candidates = _cities(_key(part))
        if _key(part) in _COUNTRIES or (not candidates and _qualifiers(part)):
            places.append(_lone_place(part))
            continue
        first_reading = None
        qualified = False
        while i < len(parts):
            readings = _qualifiers(parts[i])
            if not readings:
                break
            fits = next(
                ((r, m) for r in readings if (m := [c for c in candidates if _matches(c, r)])), None)
            if fits:
                candidates = fits[1]
            elif _cities(_key(parts[i])):
                break  # a second city ("Boston, New York"), not a qualifier of this one
            else:
                candidates = []
            first_reading = first_reading or (fits[0] if fits else readings[0])
            qualified = True
            i += 1
        if not qualified:
            places.append(_lone_place(part))
            # An unrecognized region after a known city ("Paris, Ile-de-France") adds nothing.
            if candidates and i < len(parts) and not (
                    _cities(_key(parts[i])) or _qualifiers(parts[i])):
                i += 1
        elif candidates:
            places.append(_place_from_city(candidates[0]))
        else:
            places.append(Place(part, first_reading.region, first_reading.country))
    # "US - Austin, TX" names one place; the bare country only repeats what the city says.
    detailed = {p.country for p in places if p.city or p.region}
    places = [p for p in places if p.city or p.region or p.country not in detailed]
    # Only now, so that "Luxembourg - Esch-sur-Alzette" does not also name Luxembourg City.
    namesakes = _namesake_cities()
    return [
        _place_from_city(namesakes[p.country])
        if p.country in namesakes and not (p.city or p.region) else p
        for p in places
    ]


def parse_location(text: Optional[str]) -> ParsedLocation:
    """
    Splits an ATS location string into places and remote/hybrid flags. Ambiguous city names
    resolve to the most populous match.
    """
    result = ParsedLocation()
    text = " ".join((text or "").split())[:_MAX_LOCATION]
    places: dict[Place, None] = {}  # an insertion-ordered set
    for segment in _SEGMENT_SPLIT.split(text):
        result.remote = result.remote or bool(_REMOTE.search(segment))
        result.hybrid = result.hybrid or bool(_HYBRID.search(segment))
        for pattern in (_REMOTE, _HYBRID, _ONSITE):
            segment = pattern.sub(",", segment)
        parts = []
        for raw in _PART_SPLIT.split(segment):
            part = _LEADING_FILLER.sub("", raw.strip(" \t-."))
            part = _TRAILING_FILLER.sub("", part).strip(" \t-")
            if part and _key(part) not in _NOT_PLACES:
                parts.append(part)
        places.update(dict.fromkeys(_parse_parts(parts)))
    result.places = list(places)
    return result


def suggest_places(query: str, limit: int = 10) -> list[Place]:
    """Cities whose name starts with the query, most populous first, for autocomplete."""
    prefix = _key(query)
    if not prefix:
        return []
    found = {
        city.geoname_id: city
        for key, cities in _index().items() if key.startswith(prefix)
        for city in cities
    }
    ranked = sorted(found.values(), key=lambda c: -c.population)
    return [_place_from_city(city) for city in ranked[:limit]]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance, which is what a search radius means."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    half_dphi = (phi2 - phi1) / 2
    half_dlambda = math.radians(lon2 - lon1) / 2
    a = math.sin(half_dphi) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(half_dlambda) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))
