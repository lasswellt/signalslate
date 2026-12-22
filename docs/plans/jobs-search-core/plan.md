# Plan: jobs-search-core

## Architecture
One store, one matcher.

- **Store.** `JobPosting` gains nullable search columns. Normalization (HTML to text, seniority, salary, place, skills) runs once at upsert in `pipeline/jobs/inventory.py`, from pure functions in `normalize.py`, `geo.py`, `skills.py`.
- **Matcher.** `pipeline/jobs/search.py` holds `JobSearchFilters` and `posting_matches(view, filters, now)`. It takes a plain view, so the same code judges stored rows and not-yet-stored sweep results.
- **Materialized matches.** `search_store.py` writes `JobSearchMatch` rows at poll, sweep and run-now time. The results API pages over that table with SQL.
- **Catalog and sweep.** `catalog.py` imports board slugs into `JobBoardCatalog`. `sweep.py` walks the oldest-swept rows within a budget, lists postings through the existing adapters, and promotes a board to `JobCompany` + `JobBoard` only when a posting matches an enabled search. Promoted boards are then polled daily by the existing `poll_all`.
- **Scheduler.** One sequential job: resolve, poll, catalog import if stale, sweep, score, rematch all searches. Each step is isolated: a failure rolls back and the rest still run.
- **One matching path.** `inventory.poll_board` records matches after upserting a board, so the daily poll, the sweep's promotion and a manual rescan all go through it (T-028).
- **Search lifecycle.** Create and edit rematch at once; delete removes the search's match rows.

Prerequisite: Python 3.12 `venv/` with `requirements.txt` installed. Baseline on 2026-12-22 after the rebuild: 3423 passed, 2 xfailed; 5 files not collected because Playwright is not installed (`tests/test_assist_extract.py`, `test_assist_fill.py`, `test_assist_overlay.py`, `test_assist_session.py`, `test_jobs_e2e.py`). No task in this plan touches those files.

Tradeoffs chosen:
- Python matcher with materialized matches over SQL filters with FTS5 (the research sketch). One implementation serves both stored and unstored postings; no virtual table or triggers to migrate. Cost: editing a search re-evaluates all open postings (seconds at this size).
- Promote-on-match over storing every swept posting. Keeps the database and the Companies list to relevant employers. Cost: a new search reaches unswept boards only as the rotation gets to them.
- Separate `JobBoardCatalog` over tens of thousands of `JobCompany` rows. `poll_all` and the Companies page assume every company is one the owner follows.
- Bundled GeoNames file over a geocoding API. Offline, no rate limits; unknown places stay unknown.
- Curated skill file over O*NET import. Smaller, tuned to job-ad wording; less complete.

Rejected: boardless `JobPosting` rows (`board_id` is NOT NULL and the migration helper cannot relax it); a second scheduled job for the sweep (two SQLite writers).

## File map
- `pipeline/db.py`: `JobPosting` and `JobCompany` columns; `JobSavedSearch`, `JobSearchMatch`, `JobBoardCatalog`.
- `pipeline/jobs/__init__.py`: sweep and catalog settings; integer env minimums.
- `pipeline/jobs/inventory.py`: duplicate-board guard, resolve backoff, muted skip, `poll_board`, normalized upsert.
- `pipeline/jobs/normalize.py` (new): `html_to_text`, `parse_seniority`, `parse_salary`.
- `pipeline/jobs/geo.py` (new), `pipeline/jobs/data/cities15000.tsv.gz` (new): places.
- `pipeline/jobs/skills.py` (new), `pipeline/jobs/data/skills.json` (new): skills.
- `pipeline/jobs/ats/__init__.py`, `greenhouse.py`, `lever.py`, `ashby.py`: extra `RawPosting` fields.
- `pipeline/jobs/search.py` (new): filters and matcher.
- `pipeline/jobs/search_store.py` (new): match bookkeeping and results.
- `pipeline/jobs/catalog.py` (new): catalog import.
- `pipeline/jobs/sweep.py` (new): sweep and promotion. `pipeline/jobs/seeds.py`: `catalog` source.
- `pipeline/jobs/scoring.py`: match-first ordering, stricter role match.
- `pipeline/collectors/jobs.py`: digest items for new matches.
- `api/scheduler.py`: job order.
- `api/routers/job_search.py` (new), `api/main.py`: saved-search, preview, places, skills, catalog routes.
- `api/routers/jobs.py`: paging, count route, posting detail, parsed fields, `poll_board` reuse.
- `web/composables/useJobSearchApi.ts` (new), `web/components/JobSearchFilterForm.vue` (new), `web/components/JobCatalogCard.vue` (new), `web/pages/jobs/searches.vue` (new), `web/pages/jobs.vue`, `web/pages/jobs/index.vue`, `web/components/JobDetailDialog.vue`, `web/composables/useJobsApi.ts`.
- `.env.example`, `.gitignore`, `README.md`, `CHANGELOG.md`.

## Coverage
| Artifact | O1 | O2 | O3 | O4 | O5 | O6 |
|---|---|---|---|---|---|---|
| schema | T-001 | T-002 | T-002 | T-001 | | |
| settings | | | T-003 | T-003 | | |
| normalizers | T-005, T-006, T-007 | | | | | |
| adapters | T-008, T-009 | | | | | |
| inventory | T-010 | T-028 | T-028 | T-004 | | |
| matcher / store | | T-011, T-012 | T-012 | | | |
| catalog / sweep | | | T-013, T-014 | | | |
| scheduler / scoring | | | T-015 | T-015, T-016 | | |
| API | | T-017, T-018 | T-018 | | T-019 | |
| digest | | | | | T-020 | |
| web | | T-021, T-022, T-023 | T-025 | | T-029 | |
| tests / docs | | | T-026 | | | T-027 |

## Risks
- Sweep load from one home IP may draw rate limits from ATS hosts. Budget and pause are settings; failures back off per board and three in a row mark it dead.
- The catalog CSV location or format may change. Import fails per kind and keeps existing rows.
- Location strings are irregular; expect a share of postings with no coordinates. They are included or excluded by an explicit filter flag, not silently dropped.
- Salary parsing returns nothing when unsure, so a salary floor hides fewer jobs than it could.
- Descriptions enlarge the database. No retention rule in this plan.
- Postings total is a separate count route, not a response header: the web app and API are different origins and CORS exposes no custom headers.
- Verify lists run each promised test by name (pytest -k, one name at a time), so a missing test fails the task; web tasks grep for the test title, which is weaker.
- Playwright could not be installed in this environment (the 46 MB download stalled), so the five assist test files above are not part of the baseline or of `check`.
- T-029 touches six files (two components, one composable, three tests): above the three-file guideline, kept together because the composable change and both views must land together.
- Debt not touched: the six copies of the Anthropic call skeleton (repo review :217); `claim_assist` not atomic (:298); swallowed `ModuleNotFoundError` in `ats/__init__.py` (:230).
- No research finding covers the Workday slug format in the catalog CSV; T-013 skips rows it cannot map and counts them.

## Solutions consulted
- `docs/solutions/package-tracking.md`: `.gitignore` rule `data/` hides vendored data directories, so T-003 adds `!pipeline/jobs/data/` and T-006 checks the file is not ignored. A new always-on digest source breaks pinned `known_sources` tests, so T-020 adds items under the existing `jobs` source. `JOBS_` env prefix is already registered: no change.
- `docs/plans/BACKLOG.md`: absent.
- Plan defaults: `plan-defaults.sh match` returned no verify, holdout or review-class rows; risk floor `fast`.

## Research
- `docs/research/2026-12-22_jobs-v2-search-first.md`
