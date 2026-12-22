"""Tests for company news: the Hacker News fetch and its storage."""
from datetime import datetime, timedelta

from sqlmodel import select

from pipeline import db
from pipeline.db import JobCompanyNews
from pipeline.jobs.company.news import NewsItem, fetch_news, store_news


def _hit(url="https://stripe.com/a", title="A story", object_id="123", **extra):
    return {
        "title": title, "url": url, "objectID": object_id, "points": 9,
        "created_at": "2026-12-01T10:00:00Z", **extra,
    }


class FakeFetch:
    def __init__(self, hits=(), status="ok"):
        self.hits, self.status, self.calls = list(hits), status, []

    def __call__(self, url, *, params=None):
        self.calls.append((url, params))
        if self.status != "ok":
            return None, self.status, "HTTP429"
        return {"hits": self.hits}, "ok", None


def _item(number, **extra):
    return NewsItem(**{
        "title": f"t{number}", "url": f"https://stripe.com/{number}",
        "published_at": datetime(2026, 1, 1) + timedelta(days=number), "points": 5, **extra,
    })


def _rows(company_id=1):
    with db.get_session() as session:
        query = select(JobCompanyNews).where(JobCompanyNews.company_id == company_id)
        return {row.url: row for row in session.exec(query)}


def _store(items, company_id=1):
    with db.get_session() as session:
        added = store_news(session, company_id, items)
        session.commit()
    return added


def test_only_stories_on_the_company_host_are_kept():
    fetch = FakeFetch([
        _hit("https://WWW.Stripe.com/a"),
        _hit("https://stripes.com/b"),
        _hit("https://notstripe.com/c"),
        _hit("https://stripe.com.evil.io/d"),
        _hit("https://evil.io/stripe.com"),
    ])

    items = fetch_news("stripe.com", fetch_fn=fetch)

    assert [item.url for item in items] == ["https://WWW.Stripe.com/a"]
    assert items[0].published_at == datetime(2026, 12, 1, 10)
    assert items[0].discussion_url == "https://news.ycombinator.com/item?id=123"
    assert (items[0].points, items[0].source) == (9, "hn")


def test_subdomain_stories_are_kept():
    fetch = FakeFetch([_hit("https://blog.stripe.com/a", title="x" * 400, object_id="abc")])

    [item] = fetch_news("stripe.com", fetch_fn=fetch)

    assert item.url == "https://blog.stripe.com/a"
    assert len(item.title) == 300
    assert item.discussion_url is None


def test_company_without_domain_gets_no_news_and_no_request():
    fetch = FakeFetch([_hit()])

    for domain in (None, "", "Acme Inc"):
        assert fetch_news(domain, fetch_fn=fetch) == []
    assert fetch.calls == []


def test_store_news_upserts_by_url_and_keeps_newest_twenty():
    assert _store([_item(n) for n in range(15)]) == 15
    _store([_item(99)], company_id=2)

    added = _store([_item(14, title="new title", points=50)] + [_item(n) for n in range(15, 25)])

    rows = _rows()
    assert added == 10
    assert set(rows) == {f"https://stripe.com/{n}" for n in range(5, 25)}
    assert (rows["https://stripe.com/14"].title, rows["https://stripe.com/14"].points) == ("new title", 50)
    assert len(_rows(company_id=2)) == 1


def test_non_http_url_and_missing_title_are_skipped():
    fetch = FakeFetch([
        _hit("ftp://stripe.com/a"),
        _hit("javascript://stripe.com/%0aalert(1)"),
        _hit("stripe.com/b"),
        _hit(None),
        _hit(title=None),
        _hit(title="  "),
        _hit(created_at=None),
        _hit("https://stripe.com/ok"),
    ])

    assert [item.url for item in fetch_news("stripe.com", fetch_fn=fetch)] == ["https://stripe.com/ok"]


def test_fetch_failure_returns_none():
    assert fetch_news("stripe.com", fetch_fn=FakeFetch(status="unavailable")) is None
    assert fetch_news("stripe.com", fetch_fn=lambda url, params=None: ({}, "ok", None)) is None


def test_domain_is_normalized_before_query():
    fetch = FakeFetch([_hit()])

    assert len(fetch_news("https://www.Stripe.com/jobs", fetch_fn=fetch)) == 1

    [(url, params)] = fetch.calls
    assert url == "https://hn.algolia.com/api/v1/search_by_date"
    assert params == {
        "query": "stripe.com", "restrictSearchableAttributes": "url", "tags": "story",
        "numericFilters": "points>=5", "hitsPerPage": 20,
    }


def test_duplicate_urls_in_one_batch_are_merged():
    added = _store([_item(1, points=7), _item(1, points=30, title="best"), _item(1, points=None)])

    [row] = _rows().values()
    assert added == 1
    assert (row.points, row.title) == (30, "best")
