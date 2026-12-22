---
status: active
priority: P1
created: 2026-12-22
ship: manual
risk: deep
review_round: 3
---
# Jobs search core: saved searches over stored postings, with a public board catalog

## Goal
Turn the company-first jobs collector into search-first discovery. The owner defines saved searches with flexible filters (title, keyword, skill, place with radius, remote/hybrid/on-site, seniority, salary, posting age, employment type, exclusions). SignalSlate stores each posting's description and parsed fields, matches postings to searches, and widens coverage beyond followed companies by sweeping a public catalog of company boards on Greenhouse, Lever and Ashby. A board whose postings match a search becomes a followed company with all of its open jobs listed, and every result carries the employer's own apply link. Research: `docs/research/2026-12-22_jobs-v2-search-first.md`. This is plan 1 of 3; aggregator sources and company profiles follow.

## Outcomes
- O1. Every polled posting stores its description as text, posting date, department, workplace type, employment type, seniority, salary range, place (country, region, city, coordinates) and skills; rows from before the upgrade gain them on the next poll, and an existing database upgrades without manual steps. → T-001, T-005, T-006, T-007, T-008, T-009, T-010
- O2. The owner creates, edits, runs and deletes saved searches; each search lists its matching open postings with paging, sorting and an unseen marker, and a filter can be previewed before saving. A new or edited search lists stored matches at once, and matches are refreshed after each daily scoring pass. → T-002, T-011, T-012, T-015, T-017, T-018, T-021, T-022, T-023, T-028
- O3. A catalog of public company boards is imported and swept on rotation within a per-run budget; a board with a posting matching any enabled search becomes a followed company and board with all its open postings stored, and boards with no match leave no company or posting rows. → T-002, T-003, T-013, T-014, T-015, T-025, T-026, T-028
- O4. The daily job no longer aborts on a board resolved twice, does not retry a failed resolution every run, does not poll muted companies, and scores saved-search matches before other postings. → T-003, T-004, T-015, T-016
- O5. Posting detail shows the description and parsed fields; the Postings list pages instead of returning every row, with its total from a count route; new matches from searches with notify on reach the morning digest. → T-019, T-020, T-029
- O6. The README documents saved searches, the catalog, the new settings and dataset attribution. → T-027

## Out of scope
- Aggregator and job-board sources (TheirStack, Adzuna, USAJOBS, SerpApi, remote boards), alert emails yielding postings, and the hit-to-board linker: plan `jobs-search-sources`.
- SmartRecruiters and Workable cross-company search: moved to `jobs-search-sources`, where the search-source protocol is defined.
- Company profiles, company-attribute filters, ghost-job flags, H-1B data: plan `jobs-company-profiles`.
- LinkedIn, Indeed and Glassdoor scraping. Unchanged from v1.
- SQLite full-text index. Matching runs in Python and results are materialized, so no FTS table is needed at this size.
- Department, workplace type and employment type for the seven adapters other than Greenhouse, Lever and Ashby. They keep working with those fields empty.
- Sweeping Workday, SmartRecruiters, Workable, Rippling, BambooHR, Recruitee and Personio catalog boards by default (the setting allows it).
- Dropping old descriptions to cap database size.

## Assumptions
- `--autonomous`: no interview. The owner did not name target titles, places or countries, so no saved search is seeded; the sweep does nothing until one exists.
- Free sources only; no paid API in this plan.
- Catalog source is the `kalil0321/ats-scrapers` per-ATS CSVs fetched at runtime from GitHub. Licence is treated as attribution-required until the CC0 wording is confirmed for the CSVs.
- GeoNames `cities15000` is committed to the repo as a trimmed gzip (CC BY 4.0). Location parsing is offline; a place GeoNames does not know leaves coordinates empty and the posting is matched by the `include_unknown_location` rule.
- The skill list is a curated file in the repo, not O*NET. A saved search can name any extra skill and it is matched as a phrase.
- Salary is compared in the currency of the search with no exchange-rate conversion; a posting in another currency counts as unknown salary.
- Matches are materialized in `JobSearchMatch` by a Python matcher at poll, sweep and run-now time. A newly created search sees stored postings at once and unswept catalog boards as the rotation reaches them.
- Python 3.12 is required (README). The repo's `venv/` had been built on Python 3.14, where `pipeline.db` cannot import; it was rebuilt on 3.12 on 2026-12-22 and the old one kept as `venv.py314.bak`.
- A `min_fit_score` filter excludes unscored postings, except during the catalog sweep, where unstored postings cannot have a score.
- Default sweep budget is 1,500 boards a run with a 0.5 second pause, sequential, inside the existing `jobs_refresh` job, so one SQLite writer.
- Promotion creates a `JobCompany` with source `catalog`, named from the catalog row, with no domain.
- Descriptions are untrusted text: stored stripped of HTML, rendered as plain text, never passed to the LLM as instructions.

## Verification
- `bash /home/lasswellt/.claude/plugins/cache/blitz/blitz/3.23.0/scripts/tasks.sh verify jobs-search-core <id>` per task; `/blitz:check --scope plan jobs-search-core` before ship.
- Manual: on the running app, import the catalog, create a search for a real title and city, run the jobs refresh, and confirm promoted companies appear with apply links that open the employer's board.
