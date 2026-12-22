"""
Company profiles for the watchlist: facts about each JobCompany, gathered from four sources and
merged by pipeline.jobs.company.facts.

The sources are Wikidata, the YC company directory, aggregates over the stored job postings, and
Hacker News stories. Nothing here imports network code, so reading a profile never drags an HTTP
client along.
"""
import re
from typing import Optional
from urllib.parse import urlparse

_HOST_RE = re.compile(r"[a-z0-9.-]+")
_HAS_AUTHORITY_RE = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?//", re.IGNORECASE)


def company_host(value: Optional[str]) -> Optional[str]:
    """
    Reduces whatever was typed as a company's domain to a bare host, so every source compares
    websites the same way.

    Args:
        value: A bare domain, "www." form or full URL, in any case.

    Returns:
        The lowercased host without scheme, path, port or leading "www.", or None when nothing
        usable as a domain is left.
    """
    candidate = value.strip() if isinstance(value, str) else ""
    # urlparse silently deletes tabs and newlines, which would glue two words into a fake host.
    if not candidate or any(char.isspace() for char in candidate):
        return None
    if not _HAS_AUTHORITY_RE.match(candidate):
        candidate = f"//{candidate}"
    try:
        host = urlparse(candidate).hostname
    except ValueError:
        return None
    host = (host or "").removeprefix("www.")
    if "." not in host or not _HOST_RE.fullmatch(host):
        return None
    return host
