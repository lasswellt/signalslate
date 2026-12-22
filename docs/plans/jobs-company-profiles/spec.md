---
status: paused
priority: P1
created: 2026-12-22
ship: manual
risk: deep
review_round: 3
---
# Jobs company profiles: curated company data with provenance, and company filters

## Goal
Give every followed company a profile built from free sources, each value carrying where it came from and when: industry, headquarters, founding year, employee count, listing status, YC batch, plus what SignalSlate can work out from the postings it already stores (open jobs, weekly trend, remote policy, pay range, top skills, locations, departments) and recent Hacker News stories about the company. Saved searches can filter on company attributes. Research: `docs/research/2026-12-22_jobs-v2-search-first.md` §Company data. This is plan 3 of 3; it is built before plan 2 (`jobs-search-sources`) because it needs no API keys.

## Outcomes
- O1. A company's profile stores each fact with its source, source link, as-of date and fetch time; when two sources disagree the profile shows the chosen value and the alternatives; an existing database upgrades without manual steps. → T-001, T-002
- O2. The daily job refreshes a bounded number of company profiles from Wikidata, the YC directory and Hacker News, oldest first, and one failing company or source does not stop the rest; hiring stats derived from stored postings refresh for every company on every run with no network use. → T-003, T-004, T-005, T-006, T-007
- O3. A company matched to Wikidata by name alone is marked as such in the profile and in the Companies list, and the owner can remove the match or set the right entity; removing or changing it clears the facts the old entity supplied, and saved-search results follow at once. YC data is attached only by website, never by name. A source outage never removes a match or its facts. → T-003, T-004, T-007, T-009, T-010, T-011, T-013
- O4. Saved searches filter on industry, employee count, listed or not, YC only and founding year, with an explicit choice for companies whose value is unknown; searches saved before the upgrade keep working. → T-008, T-012
- O5. The owner opens a company profile from the Companies list and from any posting, sees facts with sources, hiring stats, skills and news, and can refresh it on demand; the Companies list shows industry, employees and headquarters. → T-009, T-010, T-011
- O6. The search form exposes the filters the API already had but the form lacked: countries, employment type, ATS kind, minimum fit. → T-012
- O7. The whole path (refresh from recorded responses, filter, read over the API, remove a wrong match, all sources down) is covered by one end-to-end test, and the README documents sources, matching, settings, limits and attribution. → T-013, T-014

## Out of scope
- Funding and ratings: no free source (research §Company data). Shown nowhere rather than guessed.
- SEC filings: sec.gov requires a contact email in the User-Agent, which must be the owner's own setting; left for a later change.
- GDELT news: two spaced probe requests both answered HTTP 429 on 2026-12-22. Hacker News is the only news source.
- H-1B (DOL LCA) and layoffs data: offline bulk imports, separate work.
- Per-posting ghost-job flags (named in the research recommendation): not built. The profile shows only the share of a company's open postings older than 90 days; flagging single postings needs repost detection, which nothing stores yet.
- LLM lookups for missing fields. No new LLM calls in this plan.
- Logos.
- Profiles for catalog boards that were never promoted to a company.

## Assumptions
- `--autonomous`: no interview. The owner asked to "curate data about the companies" and for flexible search parameters; company-attribute filters are read as part of that.
- Free sources only, as in plan 1.
- Unknown is not a value: a company with no exchange listing on Wikidata is "unknown", never "private"; the filter "not listed" keeps unknown companies, the filter "listed" follows the include-unknown switch.
- Name-only Wikidata matches are accepted only when exactly one candidate has the same label and a business-like description, and are flagged in the UI. Wrong matches are expected occasionally; the owner can remove them.
- Followed companies are always refreshed before catalog-promoted ones; 40 companies a run, weekly refresh, 1 s between companies; a company whose refresh failed is retried the next day.
- A stock listing with an end date in the past is not a listing; a delisting Wikidata has not recorded cannot be detected.
- During the catalog sweep a board has no company data, so company filters treat it as unknown: `yc_only` never follows a new board.
- The existing descriptive User-Agent (repository URL, no personal contact) is sent to Wikidata and Hacker News.

## Verification
- Per task: `scripts/tasks.sh verify jobs-company-profiles <id>`.
- Full: `venv/bin/python -m pytest tests -q`; `cd web && npx vitest run`; `cd web && npx nuxt typecheck`.
- Live smoke before release (not a task check, needs network): refresh one real company with a domain against a temporary database and read its profile.
