---
result: CONDITIONAL
ts: 2026-12-22T18:54:06Z
ref: 5a1c87c199574e92422c0959f081f5483112cb4b
scope: plan
plan: jobs-search-core
filed: []
---

# Check: jobs-search-core

Verdict CONDITIONAL: every gate passes and the reject critic returned LGTM (round 2). It is not PASS
because three detectors could not run on this machine and a small commit landed after the LGTM.

## Gates

| Gate | Result |
|---|---|
| `venv/bin/python -m pytest tests -q` | 3658 passed, 2 xfailed |
| `cd web && npx vitest run` | 35 files, 562 tests passed |
| `cd web && npx nuxt typecheck` | 0 errors |
| `tasks.sh verify` (31 done tasks) | 31 ok |
| plan-review holdout (3 checks) | ok |
| critic held-out checks (29 round 1, 3 round 2) | 32 ok |
| ratchet: web test count (min 441) | above minimum |
| ratchet: nuxt type_errors (max 0) | 0 |
| pyright (not a project gate) | 343 on main, higher on HEAD: Optional ids from SQLModel and test-fixture argument types |

## Round 1 (FAIL): fixed

- F-1 critical: paging GET /jobs/postings broke the assist client past 100 postings. Fixed in T-032 (by-id lookup).
- F-2: salary ranges followed by bonus text were dropped. Fixed in T-030.
- F-3: catalog dead count capped at 1. Fixed in T-032.
- S1, S6: quadratic skill, location and title parsing on board text. Fixed in T-030 (bounded windows and caps).
- S2, F-4: one bad posting or a duplicate id aborted poll_all. Fixed in T-031 (per-board rollback).
- S3: sweep held the SQLite write lock while normalizing. Fixed in T-031.
- S4, S7, S8: infinite radius, oversized ids, unbounded names and terms now answer 422. T-032.
- S5: catalog promotion no longer merges into a followed company by name. T-031.
- S9, S12, S13, F-5, F-6: import reuse, http(s)-only apply links, path-rewriting slugs skipped, muted companies excluded, title filters before normalization.

## Round 2 (LGTM): advisories

- A-1 perk range read as pay, A-2 relative JSON-LD links skipped, A-4 catalog company taken over by hand keeps source catalog: fixed after the LGTM in 5a1c87c, each with a test; full suite re-run green.
- A-3 open: a matching failure after the commit reports the board as failed though its postings were stored.
- A-5: build worktrees and build/* branches pruned at release.

## Not verified

- det-21 (duplication), det-22 (secrets), det-23 (vulnerable dependencies): jscpd, gitleaks and osv-scanner are not installed. No dependency manifest changed; a grep of the diff for key formats found nothing.
- The web UI was exercised by component tests only, not in a browser. A full default-budget sweep (1,500 boards) was not timed; a 24-board live sweep and a 115-board live sample ran clean.

## Open, accepted

- S10 route vs scheduler import race; S11 no byte cap on HTTP responses; S14 preview loads every open posting.
- The filter form has no controls for countries, employment types, ATS kinds or minimum fit (API only).
- A saved-search match outside the profile's target roles still gets fit 0 from the profile prefilter.
