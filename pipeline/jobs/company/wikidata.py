"""
Wikidata as a source of company facts: find the entity for a company, then read its statements.

Every function separates "Wikidata has nothing" from "Wikidata did not answer" (it rate-limits and
returns 502s), so a caller never clears stored facts because of an outage.
"""
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Optional

from pipeline.clock import utcnow
from pipeline.jobs.ats import fetch_json
from pipeline.jobs.company import company_host
from pipeline.jobs.company.facts import Fact

SPARQL_URL = "https://query.wikidata.org/sparql"
API_URL = "https://www.wikidata.org/w/api.php"

# Also the most ids wbgetentities takes in one call. Large sites are claimed by many entities
# (apps, podcasts), and a low limit can cut off the company itself.
_BATCH = 50

# The host is interpolated into SPARQL, so nothing outside this set may reach the query.
_SAFE_HOST_RE = re.compile(r"[a-z0-9.-]+")
_QID_RE = re.compile(r"Q[0-9]+")
_LEGAL_SUFFIX_RE = re.compile(r"[,\s]+(?:inc|llc|ltd|corp|gmbh|co)\.?$")
_BUSINESS_RE = re.compile(
    r"\b(?:compan(?:y|ies)|corporation|business|startup|start-up|firm|manufacturer|maker|bank|retailer"
    r"|software|platform|services?|provider|airline|studio|agency|contractor|developer|vendor"
    r"|enterprise|conglomerate|publisher|marketplace|insurer|operator|brand|chain)\b",
    re.IGNORECASE,
)
_TIME_RE = re.compile(r"\+([0-9]{4})-([0-9]{2})-([0-9]{2})T")

# Returned by fetch_facts when a name match turns out to be some other company's entity.
REJECTED = object()


@dataclass(frozen=True)
class EntityLookup:
    """status is 'match', 'none' or 'failed'; qid and method ('domain' or 'name') go with a match."""
    status: str
    qid: Optional[str] = None
    method: Optional[str] = None


_NONE = EntityLookup("none")
_FAILED = EntityLookup("failed")


def _get(fetch_fn: Callable, url: str, params: dict) -> Optional[dict]:
    data, status, _error = fetch_fn(url, params={**params, "format": "json"})
    return data if status == "ok" and isinstance(data, dict) else None


def _entities(fetch_fn: Callable, ids: list[str], props: str) -> Optional[dict]:
    """wbgetentities for any number of ids; None when any batch fails."""
    found: dict = {}
    for start in range(0, len(ids), _BATCH):
        data = _get(fetch_fn, API_URL, {
            "action": "wbgetentities", "ids": "|".join(ids[start:start + _BATCH]),
            "props": props, "languages": "en",
        })
        if data is None or not isinstance(data.get("entities"), dict):
            return None
        found.update(data["entities"])
    return found


def _english(entity: Any, key: str) -> Optional[str]:
    # An empty map arrives as [] rather than {}.
    try:
        return entity[key]["en"]["value"]
    except (KeyError, TypeError):
        return None


def _plain_name(name: str) -> str:
    return _LEGAL_SUFFIX_RE.sub("", name.strip().casefold())


def _is_the_business(name: str, label: Optional[str], description: Optional[str]) -> bool:
    return bool(
        label and description
        and _plain_name(label) == _plain_name(name)
        and _BUSINESS_RE.search(description)
    )


def _site_query(host: str) -> str:
    sites = " ".join(
        f"<{scheme}://{prefix}{host}{slash}>"
        for scheme in ("http", "https") for prefix in ("", "www.") for slash in ("", "/")
    )
    return f"SELECT DISTINCT ?item WHERE {{ VALUES ?site {{ {sites} }} ?item wdt:P856 ?site }} LIMIT {_BATCH}"


def _find_by_domain(name: str, host: str, fetch_fn: Callable) -> Optional[EntityLookup]:
    """None means no entity claims the site, which is the only case the name search follows."""
    data = _get(fetch_fn, SPARQL_URL, {"query": _site_query(host)})
    try:
        uris = [binding["item"]["value"] for binding in data["results"]["bindings"]]
        qids = list(dict.fromkeys(uri.rsplit("/", 1)[-1] for uri in uris))
    except (KeyError, TypeError, AttributeError):
        return _FAILED
    qids = [qid for qid in qids if _QID_RE.fullmatch(qid)]
    if len(qids) > 1:
        entities = _entities(fetch_fn, qids, "labels|descriptions")
        if entities is None:
            return _FAILED
        qids = [
            qid for qid in qids
            if _is_the_business(
                name, _english(entities.get(qid), "labels"), _english(entities.get(qid), "descriptions")
            )
        ]
        # The name search is no better evidence than the site, so an unclear site ends the lookup.
        return EntityLookup("match", qids[0], "domain") if len(qids) == 1 else _NONE
    return EntityLookup("match", qids[0], "domain") if qids else None


def _find_by_name(name: str, fetch_fn: Callable) -> EntityLookup:
    data = _get(fetch_fn, API_URL, {
        "action": "wbsearchentities", "search": name, "language": "en", "type": "item", "limit": 5,
    })
    if data is None or not isinstance(data.get("search"), list):
        return _FAILED
    qids = [
        item["id"] for item in data["search"]
        if isinstance(item, dict) and _QID_RE.fullmatch(str(item.get("id", "")))
        and _is_the_business(name, item.get("label"), item.get("description"))
    ]
    return EntityLookup("match", qids[0], "name") if len(qids) == 1 else _NONE


def find_entity(name: str, domain: Optional[str], fetch_fn: Callable = fetch_json) -> EntityLookup:
    """
    Finds the Wikidata entity for a company, by official website first and by exact name otherwise.

    Args:
        name: Company name.
        domain: Company website in any form company_host accepts, or None.
        fetch_fn: fetch_json-shaped callable.

    Returns:
        An EntityLookup. 'failed' means a request did not succeed, so nothing was learned.
    """
    host = company_host(domain)
    if host and _SAFE_HOST_RE.fullmatch(host):
        by_domain = _find_by_domain(name, host, fetch_fn)
        if by_domain is not None:
            return by_domain
    return _find_by_name(name, fetch_fn) if name.strip() else _NONE


def _value(snak: Any) -> Any:
    try:
        return snak["datavalue"]["value"]
    except (KeyError, TypeError):
        return None


def _statement_value(statement: dict) -> Any:
    return _value(statement.get("mainsnak"))


def _qualifier(statement: dict, prop: str) -> Any:
    snaks = statement.get("qualifiers", {}).get(prop)
    return _value(snaks[0]) if snaks else None


def _date(value: Any) -> Optional[datetime]:
    """A Wikidata time value as a naive datetime; an unknown month or day (00) counts as the first."""
    match = _TIME_RE.match(str(value.get("time", ""))) if isinstance(value, dict) else None
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return datetime(year, month or 1, day or 1)
    except ValueError:
        return None


def _usable(claims: dict, prop: str) -> list[dict]:
    return [
        s for s in claims.get(prop, [])
        if s.get("rank") != "deprecated" and _statement_value(s) is not None
    ]


def _preferred(statements: list[dict]) -> list[dict]:
    return [s for s in statements if s.get("rank") == "preferred"] or statements


def _current(statements: list[dict], now: datetime) -> list[dict]:
    ended = [_date(_qualifier(s, "P582")) for s in statements]
    return [s for s, end in zip(statements, ended) if end is None or end > now]


def _item_ids(statements: list[dict]) -> list[str]:
    values = [_statement_value(s) for s in statements]
    return [v["id"] for v in values if isinstance(v, dict) and "id" in v]


def _headcount(statements: list[dict]) -> Optional[tuple[int, Optional[datetime]]]:
    counts = []
    for statement in statements:
        try:
            amount = int(float(_statement_value(statement)["amount"]))
        except (KeyError, TypeError, ValueError):
            continue
        counts.append((amount, _date(_qualifier(statement, "P585"))))
    if not counts:
        return None
    return max(counts, key=lambda count: count[1] or datetime.min)


def fetch_facts(
    match: EntityLookup,
    company_domain: Optional[str],
    fetch_fn: Callable = fetch_json,
    now: Optional[datetime] = None,
) -> Any:
    """
    Reads the profile facts a matched entity states.

    Args:
        match: A find_entity result with status 'match'.
        company_domain: Company website, used to confirm a name match.
        fetch_fn: fetch_json-shaped callable.
        now: Naive UTC instant that end dates are compared with; defaults to utcnow().

    Returns:
        A list of Fact (empty when the entity states nothing usable), None when a request failed,
        or REJECTED when a name match lists websites none of which is the company's (or lists no
        website at all).
    """
    now = now or utcnow()
    entities = _entities(fetch_fn, [match.qid], "claims|descriptions")
    entity = (entities or {}).get(match.qid)
    if entity is None and entities and len(entities) == 1:
        # A merged entity is returned under the id it now redirects to.
        entity = next(iter(entities.values()))
    if not isinstance(entity, dict) or "missing" in entity or "claims" not in entity:
        return None
    claims = entity["claims"] or {}

    host = company_host(company_domain)
    websites = [
        s for s in _usable(claims, "P856") if isinstance(_statement_value(s), str)
    ]
    own_sites = [s for s in websites if host and company_host(_statement_value(s)) == host]
    if match.method == "name" and host and not own_sites:
        return REJECTED

    facts: list[Fact] = []
    url = f"https://www.wikidata.org/wiki/{match.qid}"

    def add(field: str, value: Any, as_of: Optional[datetime] = None) -> None:
        if value not in (None, "", []):
            facts.append(Fact(field, value, source_url=url, as_of=as_of))

    industry = _item_ids(_preferred(_usable(claims, "P452")))
    hq = _item_ids(_preferred(_current(_usable(claims, "P159"), now)))[:1]
    country = _item_ids(_preferred(_usable(claims, "P17")))[:1]
    # Preferred rank first, then a listing that names its ticker.
    listings = sorted(
        _current(_usable(claims, "P414"), now),
        key=lambda s: (s.get("rank") != "preferred", not _qualifier(s, "P249")),
    )
    exchange = _item_ids(listings[:1])

    labels: dict[str, str] = {}
    wanted = list(dict.fromkeys(industry + hq + country + exchange))
    if wanted:
        named = _entities(fetch_fn, wanted, "labels")
        if named is None:
            return None
        labels = {qid: label for qid in wanted if (label := _english(named.get(qid), "labels"))}

    add("description", _english(entity, "descriptions"))
    add("industry", [labels[qid] for qid in industry if qid in labels])
    add("hq", next((labels[qid] for qid in hq if qid in labels), None))
    add("country", next((labels[qid] for qid in country if qid in labels), None))

    founded = [d for s in _preferred(_usable(claims, "P571")) if (d := _date(_statement_value(s)))]
    add("founded_year", founded[0].year if founded else None)

    headcount = _headcount(_preferred(_usable(claims, "P1128")))
    if headcount:
        add("headcount", headcount[0], as_of=headcount[1])

    # A site can list over a hundred regional URLs; show the company's own where there is one.
    sites = _preferred(own_sites or websites)
    add("website", _statement_value(sites[0]) if sites else None)

    if listings:
        add("is_public", True)
        add("ticker", _qualifier(listings[0], "P249"))
        add("exchange", next((labels[qid] for qid in exchange if qid in labels), None))
    return facts
