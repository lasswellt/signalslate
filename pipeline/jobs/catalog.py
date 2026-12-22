"""
Imports public ATS board lists into JobBoardCatalog, the pool the sweep draws from.

Design decisions:

- The source is one CSV per ATS kind (name,slug,url) from kalil0321/ats-scrapers, fetched at run
  time so the catalog follows upstream without a code change.
- For every kind but Workday the csv slug is stored exactly as given: real slugs contain dots and
  percent-encoding (monday.com), which a URL match would truncate. Workday has no usable slug
  column; its board id ("tenant|wdN|site") only exists in the url, so it comes from the adapter.
- A slug goes into the adapter's request path, so one that would rewrite that path is skipped.
- A re-import refreshes rows but never touches dead or fail_count: a public list still naming a
  board is no evidence that the board answers again.
- Each kind commits on its own, so a later kind's failure cannot discard an earlier one's rows.
- The API and the scheduler can both ask for an import, and two at once would collide on the
  unique (ats_kind, slug). The later caller returns at once instead of waiting: the running import
  is already fetching the same lists.
"""
import csv
import io
import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from sqlmodel import Session, select

from pipeline.clock import utcnow
from pipeline.db import JobBoardCatalog
from pipeline.jobs import jobs_settings
from pipeline.jobs.ats import fetch_text, get_adapter

_log = logging.getLogger(__name__)

_DATASET = "kalil0321/ats-scrapers"
_CSV_URL = "https://raw.githubusercontent.com/kalil0321/ats-scrapers/main/ats-companies/{kind}.csv"
_REQUIRED_COLUMNS = frozenset({"slug", "url"})
_import_lock = threading.Lock()


@dataclass
class CatalogImportSummary:
    """One import_catalog() run: rows inserted, rows refreshed, rows with no usable board id, and
    the kinds whose list could not be read."""
    added: int = 0
    updated: int = 0
    skipped: int = 0
    failed_kinds: list[str] = field(default_factory=list)
    skipped_reason: Optional[str] = None  # why the run did nothing


def _board_slug(kind: str, row: dict) -> Optional[str]:
    """The adapter's board id for one csv row, or None when the row yields none."""
    if kind == "workday":
        slug = get_adapter(kind).match_url((row.get("url") or "").strip())
    else:
        slug = row.get("slug") or ""
    if not slug or not slug.strip() or slug in (".", "..") or any(c in slug for c in "/\\?#"):
        return None
    return slug


def _read_rows(text: str) -> list[dict]:
    """
    The csv's data rows.

    Raises:
        ValueError: the header lacks a required column (e.g. an HTML error page served as 200).
        csv.Error: the body is not parseable as csv.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not _REQUIRED_COLUMNS.issubset(reader.fieldnames or ()):
        raise ValueError("catalog csv is missing required columns")
    return list(reader)


def _import_kind(session: Session, kind: str, rows: list[dict], summary: CatalogImportSummary) -> None:
    """Upserts one kind's rows on (ats_kind, slug), counting outcomes into summary."""
    existing = {
        entry.slug: entry
        for entry in session.exec(select(JobBoardCatalog).where(JobBoardCatalog.ats_kind == kind))
    }
    seen: set[str] = set()
    now = utcnow()
    for row in rows:
        try:
            slug = _board_slug(kind, row)
        except ValueError as exc:  # urlparse rejects some malformed urls outright
            _log.warning("jobs catalog: bad %s row: %s", kind, type(exc).__name__)
            slug = None
        if slug is None:
            summary.skipped += 1
            continue
        if slug in seen:
            continue
        seen.add(slug)

        name = (row.get("name") or "").strip() or None
        entry = existing.get(slug)
        if entry is None:
            entry = JobBoardCatalog(
                ats_kind=kind, slug=slug, name=name, dataset=_DATASET, added_at=now
            )
            summary.added += 1
        else:
            entry.name = name or entry.name
            entry.dataset = _DATASET
            summary.updated += 1
        entry.last_seen_at = now
        session.add(entry)


def import_catalog(
    session: Session,
    kinds: Optional[Iterable[str]] = None,
    fetch_fn: Callable[[str], tuple[Optional[str], str, Optional[str]]] = fetch_text,
) -> CatalogImportSummary:
    """
    Upserts the public board list of each ATS kind into JobBoardCatalog, committing per kind.

    Args:
        session: An open SQLModel Session.
        kinds: ATS kinds to import; defaults to JOBS_CATALOG_KINDS.
        fetch_fn: fetch_text-shaped callable, url -> (text, status, error).

    Returns:
        CatalogImportSummary. A kind that cannot be downloaded or read lands in failed_kinds and
        keeps its existing rows. While another import runs in this process, nothing is fetched:
        every count is zero and skipped_reason says why.
    """
    if not _import_lock.acquire(blocking=False):
        _log.info("jobs catalog: import skipped, another one is running")
        return CatalogImportSummary(skipped_reason="another import is running")
    try:
        return _import_kinds(session, kinds, fetch_fn)
    finally:
        _import_lock.release()


def _import_kinds(
    session: Session,
    kinds: Optional[Iterable[str]],
    fetch_fn: Callable[[str], tuple[Optional[str], str, Optional[str]]],
) -> CatalogImportSummary:
    """import_catalog()'s work, run while holding the import lock."""
    summary = CatalogImportSummary()
    for kind in jobs_settings().catalog_kinds if kinds is None else kinds:
        text, status, error = fetch_fn(_CSV_URL.format(kind=kind))
        if status != "ok":
            _log.warning("jobs catalog: %s download failed: %s", kind, error)
            summary.failed_kinds.append(kind)
            continue
        try:
            rows = _read_rows(text or "")
        except (ValueError, csv.Error) as exc:
            _log.warning("jobs catalog: %s list unreadable: %s", kind, type(exc).__name__)
            summary.failed_kinds.append(kind)
            continue
        _import_kind(session, kind, rows, summary)
        session.commit()
    return summary
