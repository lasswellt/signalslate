"""
Company news: Hacker News stories that link to the company's own site, found through the Algolia
search API.

Only a domain is searched, never a name: names are too ambiguous to trust.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from sqlmodel import Session, select

from pipeline.clock import utcnow
from pipeline.db import JobCompanyNews
from pipeline.jobs.ats import fetch_json
from pipeline.jobs.company import company_host

_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
_ITEM_URL = "https://news.ycombinator.com/item?id="
_MIN_POINTS = 5
_HITS_PER_PAGE = 20
_TITLE_LIMIT = 300
_KEEP_PER_COMPANY = 20


@dataclass
class NewsItem:
    """One story about a company. published_at is naive UTC, as stored."""
    title: str
    url: str
    published_at: datetime
    discussion_url: Optional[str] = None
    points: Optional[int] = None
    source: str = "hn"


def fetch_news(domain: Optional[str], fetch_fn: Callable = fetch_json) -> Optional[list[NewsItem]]:
    """
    Fetches recent stories that link to a company's site.

    Args:
        domain: The company's domain or website URL.
        fetch_fn: Same (data, status, error) contract as pipeline.jobs.ats.fetch_json.

    Returns:
        The matching stories, [] when there is no usable domain (no request is made), or None when
        the request failed, so a caller does not mistake an outage for an absence of news.
    """
    host = company_host(domain)
    if host is None:
        return []
    data, status, _error = fetch_fn(_SEARCH_URL, params={
        "query": host,
        "restrictSearchableAttributes": "url",
        "tags": "story",
        "numericFilters": f"points>={_MIN_POINTS}",
        "hitsPerPage": _HITS_PER_PAGE,
    })
    hits = data.get("hits") if status == "ok" and isinstance(data, dict) else None
    if not isinstance(hits, list):
        return None
    return [item for item in (_parse_hit(hit, host) for hit in hits) if item is not None]


def _parse_hit(hit: Any, host: str) -> Optional[NewsItem]:
    """The story in one search hit, or None when it is unusable or not on the company's site."""
    if not isinstance(hit, dict):
        return None
    title, url = hit.get("title"), hit.get("url")
    if not isinstance(title, str) or not title.strip() or not isinstance(url, str):
        return None
    try:
        scheme = urlparse(url).scheme
        published_at = datetime.fromisoformat(hit.get("created_at"))
        if published_at.tzinfo is not None:
            published_at = published_at.astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return None
    # The url search is fuzzy (stripe.com also finds stripes.com), so the host decides.
    hit_host = company_host(url)
    if scheme not in ("http", "https") or hit_host is None:
        return None
    if hit_host != host and not hit_host.endswith(f".{host}"):
        return None
    object_id = str(hit.get("objectID") or "")
    points = hit.get("points")
    return NewsItem(
        title=title.strip()[:_TITLE_LIMIT],
        url=url,
        published_at=published_at,
        discussion_url=f"{_ITEM_URL}{object_id}" if object_id.isascii() and object_id.isdigit() else None,
        points=points if isinstance(points, int) else None,
    )


def store_news(
    session: Session, company_id: int, items: list[NewsItem], now: Optional[datetime] = None
) -> int:
    """
    Upserts stories on (company_id, url), then drops all but the company's newest ones. Does not
    commit.

    Args:
        session: Open session; the caller commits.
        company_id: The company the stories are about.
        items: Stories as returned by fetch_news; repeated URLs are merged.
        now: Fetch time to record, naive UTC; defaults to the current time.

    Returns:
        How many stories were new for this company.
    """
    now = now or utcnow()
    # One response can carry a URL twice, which would break UNIQUE and lose the whole refresh.
    batch: dict[str, NewsItem] = {}
    for item in items:
        kept = batch.get(item.url)
        if kept is None or (item.points or 0) > (kept.points or 0):
            batch[item.url] = item

    of_company = select(JobCompanyNews).where(JobCompanyNews.company_id == company_id)
    existing = {row.url: row for row in session.exec(of_company)}
    added = 0
    for url, item in batch.items():
        row = existing.get(url)
        if row is None:
            row = JobCompanyNews(
                company_id=company_id, url=url, title=item.title, source=item.source,
                published_at=item.published_at, discussion_url=item.discussion_url,
            )
            added += 1
        row.title = item.title
        row.points = item.points
        row.fetched_at = now
        session.add(row)
    session.flush()

    newest_first = of_company.order_by(JobCompanyNews.published_at.desc(), JobCompanyNews.id.desc())
    for row in session.exec(newest_first.offset(_KEEP_PER_COMPANY)).all():
        session.delete(row)
    session.flush()
    return added
