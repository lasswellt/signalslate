"""
Tests for pipeline.jobs.catalog.import_catalog(). The database is conftest's per-test SQLite file;
the download is an injected fetch_fn serving canned CSV text.
"""
import threading
from datetime import timedelta

import pytest
from sqlmodel import select

from pipeline import db
from pipeline.clock import utcnow
from pipeline.db import JobBoardCatalog
from pipeline.jobs.catalog import import_catalog


@pytest.fixture
def session():
    with db.get_session() as session:
        yield session


def _fetch(**lists):
    """A fetch_fn serving lists[kind] (rows without the header); any other kind is a 404."""
    def fetch(url):
        kind = url.rsplit("/", 1)[-1].removesuffix(".csv")
        if kind not in lists:
            return None, "error", "HTTP404"
        return "name,slug,url\n" + "".join(f"{row}\n" for row in lists[kind]), "ok", None
    return fetch


def _rows(session):
    return {(r.ats_kind, r.slug): r for r in session.exec(select(JobBoardCatalog))}


def test_import_adds_rows_per_kind(session):
    fetch = _fetch(
        greenhouse=["Acme,acme,https://boards.greenhouse.io/acme"],
        lever=["Globex,globex,https://jobs.lever.co/globex"],
    )
    summary = import_catalog(session, kinds=["greenhouse", "lever"], fetch_fn=fetch)

    assert (summary.added, summary.updated, summary.skipped, summary.failed_kinds) == (2, 0, 0, [])
    rows = _rows(session)
    assert set(rows) == {("greenhouse", "acme"), ("lever", "globex")}
    assert rows[("greenhouse", "acme")].name == "Acme"
    assert rows[("greenhouse", "acme")].dataset == "kalil0321/ats-scrapers"


def test_import_is_idempotent(session):
    line = "Acme,acme,https://boards.greenhouse.io/acme"
    fetch = _fetch(greenhouse=[line, line])
    import_catalog(session, kinds=["greenhouse"], fetch_fn=fetch)
    row = _rows(session)[("greenhouse", "acme")]
    stale = utcnow() - timedelta(days=30)
    row.last_seen_at = stale
    session.add(row)
    session.commit()

    summary = import_catalog(session, kinds=["greenhouse"], fetch_fn=fetch)

    assert (summary.added, summary.updated) == (0, 1)
    rows = _rows(session)
    assert len(rows) == 1
    assert rows[("greenhouse", "acme")].last_seen_at > stale + timedelta(days=29)


def test_import_keeps_dead_rows_dead(session):
    session.add(JobBoardCatalog(
        ats_kind="greenhouse", slug="acme", dataset="kalil0321/ats-scrapers", dead=True, fail_count=3
    ))
    session.commit()

    import_catalog(
        session, kinds=["greenhouse"],
        fetch_fn=_fetch(greenhouse=["Acme,acme,https://boards.greenhouse.io/acme"]),
    )

    row = _rows(session)[("greenhouse", "acme")]
    assert row.dead is True
    assert row.fail_count == 3


def test_failed_kind_does_not_stop_others(session):
    def fetch(url):
        if url.endswith("ashby.csv"):
            return "<html>rate limited</html>", "ok", None
        return _fetch(lever=["Globex,globex,https://jobs.lever.co/globex"])(url)

    summary = import_catalog(session, kinds=["greenhouse", "ashby", "lever"], fetch_fn=fetch)

    assert summary.failed_kinds == ["greenhouse", "ashby"]
    assert set(_rows(session)) == {("lever", "globex")}


def test_workday_row_uses_board_id_from_url(session):
    fetch = _fetch(workday=["Acme,acme,https://acme.wd5.myworkdayjobs.com/en-US/External"])
    import_catalog(session, kinds=["workday"], fetch_fn=fetch)

    assert set(_rows(session)) == {("workday", "acme|wd5|External")}


def test_unmappable_row_is_skipped_and_counted(session):
    fetch = _fetch(
        workday=["Acme,acme,https://acme.example.com/careers", "Bad,bad,https://[oops"],
        greenhouse=["Blank,,https://boards.greenhouse.io/blank"],
    )
    summary = import_catalog(session, kinds=["workday", "greenhouse"], fetch_fn=fetch)

    assert (summary.added, summary.skipped, summary.failed_kinds) == (0, 3, [])
    assert _rows(session) == {}


def test_dotted_and_encoded_slugs_are_kept_whole(session):
    fetch = _fetch(ashby=[
        "Monday,monday.com,https://jobs.ashbyhq.com/monday.com",
        "Acme Co,Acme%20Co,https://jobs.ashbyhq.com/Acme%20Co",
    ])
    import_catalog(session, kinds=["ashby"], fetch_fn=fetch)

    assert set(_rows(session)) == {("ashby", "monday.com"), ("ashby", "Acme%20Co")}


def test_slug_that_is_a_url_is_skipped_and_counted(session):
    fetch = _fetch(lever=[
        "Acme,https://jobs.lever.co/acme,https://jobs.lever.co/acme",
        "Globex,globex,https://jobs.lever.co/globex",
    ])
    summary = import_catalog(session, kinds=["lever"], fetch_fn=fetch)

    assert (summary.added, summary.skipped) == (1, 1)
    assert set(_rows(session)) == {("lever", "globex")}


def test_second_import_is_skipped_while_one_runs(session):
    downloading, release = threading.Event(), threading.Event()
    serve = _fetch(lever=["Globex,globex,https://jobs.lever.co/globex"])
    summaries, second_fetches = {}, []

    def blocking_fetch(url):
        downloading.set()
        assert release.wait(10)
        return serve(url)

    def second_fetch(url):
        second_fetches.append(url)
        return serve(url)

    def run(name, fetch):
        with db.get_session() as own_session:
            summaries[name] = import_catalog(own_session, kinds=["lever"], fetch_fn=fetch)

    first = threading.Thread(target=run, args=("first", blocking_fetch))
    second = threading.Thread(target=run, args=("second", second_fetch))
    first.start()
    try:
        assert downloading.wait(10)
        second.start()
        second.join(10)
        assert not second.is_alive()  # it returns at once rather than waiting its turn
    finally:
        release.set()
        first.join(10)

    assert second_fetches == []
    assert (summaries["second"].added, summaries["second"].updated) == (0, 0)
    assert summaries["second"].skipped_reason
    assert (summaries["first"].added, summaries["first"].skipped_reason) == (1, None)
    assert set(_rows(session)) == {("lever", "globex")}


def test_failed_import_does_not_block_the_next(session):
    def broken_fetch(url):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        import_catalog(session, kinds=["lever"], fetch_fn=broken_fetch)
    summary = import_catalog(
        session, kinds=["lever"], fetch_fn=_fetch(lever=["Globex,globex,https://jobs.lever.co/globex"])
    )

    assert (summary.added, summary.skipped_reason) == (1, None)
