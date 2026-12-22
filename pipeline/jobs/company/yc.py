"""
The YC company directory as a fact source, matched to a company by website host only.

Names are never matched: hundreds of job boards share a name with an unrelated YC company, and a
missing profile is far cheaper than another company's one. The directory is one large file, so a
refresh run loads it once and passes it to every company.
"""
from urllib.parse import urlsplit
import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

from pipeline.jobs.ats import fetch_json
from pipeline.jobs.company import company_host
from pipeline.jobs.company.facts import Fact

_log = logging.getLogger(__name__)

_DIRECTORY_URL = "https://yc-oss.github.io/api/companies/all.json"

# An acquired or inactive company's team_size is whatever it was when the listing went quiet.
_CURRENT_HEADCOUNT_STATUSES = ("Active", "Public")


@dataclass(frozen=True)
class YcDirectory:
    """Directory rows keyed by website host. A host that two rows claim is absent."""
    by_host: dict[str, dict]


# Some rows give a page on someone else's site as the website (a Facebook page, an AngelList or
# Crunchbase profile, an App Store link). Indexed by host, such a row would attach a small startup's
# facts to the platform company itself.
_SHARED_HOSTS = frozenset({
    "angel.co", "crunchbase.com", "facebook.com", "m.me", "producthunt.com", "linkedin.com",
    "twitter.com", "x.com", "github.com", "instagram.com", "youtube.com", "apps.apple.com",
    "itunes.apple.com", "play.google.com", "medium.com", "notion.so", "linktr.ee", "t.me", "bit.ly",
})


def _is_page_on_shared_site(host: str, website: object) -> bool:
    if host not in _SHARED_HOSTS or not isinstance(website, str):
        return False
    text = website.strip()
    parts = urlsplit(text if "//" in text else f"//{text}")
    return bool(parts.path.strip("/") or parts.query)


def load_directory(
    fetch_fn: Callable[[str], tuple[Any, str, Optional[str]]] = fetch_json,
) -> Optional[YcDirectory]:
    """
    Downloads the directory and indexes it.

    Args:
        fetch_fn: Returns (data, status, error) for a URL, as fetch_json does.

    Returns:
        The index, or None when the download fails or is not a list, so a caller can keep the facts
        it already holds instead of reading the failure as "no company is listed".
    """
    data, status, error = fetch_fn(_DIRECTORY_URL)
    if status != "ok" or not isinstance(data, list):
        _log.warning("yc directory: not loaded: %s", error or type(data).__name__)
        return None

    by_host: dict[str, dict] = {}
    ambiguous: set[str] = set()
    for row in data:
        if not isinstance(row, dict) or not _text(row.get("name")):
            continue
        host = company_host(row.get("website"))
        if host is None or _is_page_on_shared_site(host, row.get("website")):
            continue
        if host in by_host:
            ambiguous.add(host)
        by_host[host] = row
    for host in ambiguous:
        del by_host[host]
    return YcDirectory(by_host)


def facts_for(directory: YcDirectory, host: Optional[str]) -> list[Fact]:
    """
    What the directory says about the company whose website is host.

    Args:
        directory: A loaded directory.
        host: A company_host() result; None or empty matches nothing.

    Returns:
        One Fact per value the matching row actually states, or [] without a match.
    """
    row = directory.by_host.get(host) if host else None
    if row is None:
        return []

    industry = _text(row.get("industry"))
    subindustry = _text(row.get("subindustry")).split(" -> ")[-1].strip()
    industries = [name for name in dict.fromkeys((industry, subindustry)) if name]
    tags = row.get("tags")
    team_size = row.get("team_size")
    # type() rather than isinstance(): a JSON true is an int to Python, not a team of one.
    current = _text(row.get("status")) in _CURRENT_HEADCOUNT_STATUSES

    values = {
        "yc_batch": _text(row.get("batch")),
        "yc_status": _text(row.get("status")),
        "yc_stage": _text(row.get("stage")),
        "yc_url": _text(row.get("url")),
        "description": _text(row.get("one_liner")),
        "industry": industries,
        "tags": [_text(tag) for tag in tags if _text(tag)] if isinstance(tags, list) else [],
        "hq": _text(row.get("all_locations")).split(";")[0].strip(),
        "website": _text(row.get("website")),
        "headcount": team_size if current and type(team_size) is int and team_size > 0 else None,
    }
    source_url = _text(row.get("url")) or None
    return [Fact(name, value, source_url=source_url) for name, value in values.items() if value]


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""
