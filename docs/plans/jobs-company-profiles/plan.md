# Plan: jobs-company-profiles

## Architecture
A fact table is the source of truth; a few columns on `JobCompany` are a denormalized copy for lists and filters.

- `JobCompanyFact(company_id, field, value JSON, source, source_url, as_of, fetched_at)`, unique per (company, field, source). Each source replaces its own facts wholesale, so a value a source stops stating disappears.
- `facts.merged_profile` picks one value per field by a fixed source order (Wikidata before YC), except employee count, where the most recent dated value wins and an undated YC value counts as current. The industry column used for filtering is the union of all sources. Losing values are returned as alternatives.
- `facts.apply_profile` copies the chosen values to `JobCompany.industry, hq, headcount, founded_year, is_public, ticker, yc_batch, description`. Saved-search matching reads those columns through `PostingView`, so it stays a pure Python check with no joins to the fact table.
- Sources live in `pipeline/jobs/company/`: `wikidata.py` (entity by website via SPARQL `VALUES`, else strict name search), `yc.py` (one directory download per run), `derived.py` (aggregates over stored open postings plus weekly `JobCompanyStat` snapshots), `news.py` (Hacker News stories whose URL host is the company's domain).
- `refresh.py` runs derived stats for all companies, then network sources for a budgeted, oldest-first slice, committing per company. The scheduler runs it after scoring and before rematch.
- API in a new router `api/routers/job_companies.py`; web gets one composable, one dialog, and additions to three existing components.

Tradeoffs chosen:
- Fact rows over JSON-in-a-column: provenance and alternatives are queryable and each source can be replaced independently. Rejected: a single `profile_json` column (no per-source replace, harder to test).
- Denormalized columns over joining facts at match time: matching already materializes results and runs over thousands of postings; a join per posting was rejected.
- Strict matching over coverage: a wrong company profile is worse than an empty one. Rejected: accepting the top Wikidata search hit.
- Derived stats computed for all companies every run (one query, no network) rather than budgeted.

## File map
- `pipeline/db.py`: three tables, eleven `JobCompany` columns.
- `pipeline/jobs/__init__.py`, `.env.example`: four `JOBS_PROFILE_*` settings.
- `pipeline/jobs/company/{__init__,facts,wikidata,yc,derived,news,refresh}.py`: new package.
- `api/scheduler.py`: profiles step before rematch.
- `pipeline/jobs/search.py`, `search_store.py`: company filters and view fields.
- `api/routers/job_companies.py` (new), `api/main.py`, `api/routers/jobs.py` (company columns, `company_id` on postings).
- `web/composables/useJobCompanyApi.ts`, `web/components/JobCompanyProfileDialog.vue` (new); `JobCompaniesPanel.vue`, `JobDetailDialog.vue`, `JobSearchFilterForm.vue`, `useJobsApi.ts`, `useJobSearchApi.ts`.
- Tests: `tests/test_jobs_company_{tables,facts,wikidata,yc,derived,news,refresh,filters,e2e}.py`, `tests/test_api_job_companies.py`, `tests/fixtures/jobs_company/`, four web test files.
- `README.md`, `CHANGELOG.md`.

## Coverage
| Outcome | schema | facts store | sources | refresh + scheduler | filters | API | web | test | docs |
|---|---|---|---|---|---|---|---|---|---|
| O1 provenance | T-001 | T-002 | | | | | | T-013 | |
| O2 daily refresh | T-001 | T-002 | T-003, T-004, T-005, T-006 | T-007 | | | | T-013 | |
| O3 correct a match | | T-002 | T-003 | T-007 | | T-009 | T-010 | T-013 | |
| O4 company filters | T-001 | | | T-007 (order) | T-008 | | T-012 | T-013 | |
| O5 profile UI | | | | | | T-009 | T-010, T-011 | | |
| O6 missing form filters | | | | | | | T-012 | | |
| O7 e2e + docs | | | | | | | | T-013 | T-014 |

## Risks
- **Wrong entity.** Name matching can attach another company's facts. Mitigation: exact label plus business description, exactly one candidate, website cross-check against any listed site, flagged in the profile and the list, removable; removing or changing the entity clears its facts before anything is fetched (T-003, T-007, T-009, T-011, T-013). YC is matched by website host only: review found 809 catalog boards sharing a name with an unrelated YC company.
- **Outage read as no match.** A failed lookup is a distinct result and changes nothing (T-003, T-007, T-013).
- **Ended listings.** Statements with a past end date are ignored for listings and headquarters (T-003).
- **Stale or absent employee counts.** Wikidata values are often years old. Mitigation: the as-of date is stored and shown; the most recent source wins.
- **Source availability.** Wikidata SPARQL and the 11 MB YC directory can time out. Mitigation: each source fails alone; a failed fetch leaves existing facts; the directory loads once per run.
- **SPARQL injection.** The domain is interpolated into a query. Mitigation: strict character check before use (T-003).
- **Untrusted text in the UI.** Titles and descriptions come from outside. Mitigation: text rendering only, http(s)-only links, capped lengths (T-006, T-010).
- **Migration.** New columns on an existing table. Mitigation: all nullable, no index, migration test (T-001).
- **Catalog companies have no domain**, so they get name matching only and no news. Accepted; noted in the README.
- **Live shapes.** Wikidata, yc-oss and HN shapes were probed on 2026-12-22 and are quoted in task notes; the listed-company case was probed by the reviewer (Slack, Twitter and Apple carry ended listings with P582).
- Plan-defaults history: no reasons recorded. `tasks.sh risk`: deep (41 files, fan-in on `pipeline/jobs/search.py`).

## Solutions consulted
- `docs/solutions/package-tracking.md`: no effect (different module).
- No `docs/plans/BACKLOG.md`.
- plan-defaults match on the touched paths: floor fast, no required verify or holdout entries.
- Carried from plan 1's reviews, pre-checked here: verify commands contain no `::` except the timeout; no task passes on the current tree; every new test file is owned by exactly one task; negative greps are guarded with `test -f`.

## Research
- `docs/research/2026-12-22_jobs-v2-search-first.md` (§Company data, §Implementation Sketch step 6).
- Live probes on 2026-12-22: Wikidata `wbsearchentities`, `wbgetentities`, SPARQL `VALUES` on P856; yc-oss `all.json`; HN Algolia `search_by_date` with `restrictSearchableAttributes=url`; GDELT DOC 2.0 (429 twice).
