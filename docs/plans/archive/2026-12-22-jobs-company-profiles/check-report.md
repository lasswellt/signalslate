---
result: CONDITIONAL
ts: 2026-12-22T21:05:36Z
ref: 18813cfecc89127e8f452005d490c8569a7b4c6f
scope: plan
plan: jobs-company-profiles
filed: []
---

# Check: jobs-company-profiles

Verdict CONDITIONAL: every gate passes and the reject critic returned LGTM in round 4. It is not PASS
because three detectors could not run and the UI was checked in a browser without screenshots.

## Gates (at 18813cfecc89127e8f452005d490c8569a7b4c6f)

| Gate | Result |
|---|---|
| pytest tests | 3834 passed, 2 xfailed |
| vitest | 596 passed |
| nuxt typecheck | exit 0 |
| tasks.sh verify T-001..T-015 | 15/15 ok |
| plan-review holdout (6 checks + locks) | ok |
| critic held-out checks (rounds 1-4) | all pass, except round 3's two override checks that assert a different fix shape; round 4 re-authored them against behavior and they pass |

## Critic rounds

| Round | Verdict | Confirmed reject findings | Outcome |
|---|---|---|---|
| 1 | REJECT | F-01 correction undone by an in-flight refresh; F-02 Internship never matched Ashby's "Intern" | fixed in ce2593b, with A-01..A-03 |
| 2 | REJECT | R2-01 early rematch brought seen matches back as unseen | fixed in c7400c3, with R2-02 |
| 3 | REJECT | R3-01 override dialog sent the company id as a board id (present on main); R3-02 job-count rule ignored two systems | fixed in 85650e6, with R3-03..R3-07; T-015 filed |
| 4 | LGTM | none | advisories C7-01..C7-04 fixed in 68e1803 |

Rounds 3 and 4 exceed the skill's round limit; they ran because the owner asked to fix everything.

## Outside the plan's tasks

At the owner's request ("fix everything", then a browser walk) the branch also carries: six open
items from the v1.4.0 review (inventory, catalog, preview cap, scoring, geo, Workday dates), and
fixes found in the browser (resolver picks the board with the most open jobs, remote policy needs
coverage, hiring boilerplate is not a skill, department prefixes, dialog labels, remove match, YC
directory cache, override dialog). The critic reviewed all of it in rounds 3 and 4.

## Browser walk

Chrome against a throwaway database (5 real companies, about 1,650 real postings, scheduler off).
Driven through the live DOM; screenshots timed out, so layout and styling were not looked at.
Exercised: companies list, profile dialog (facts, sources, news, id validation, set and remove
match), posting detail to company profile, saved-search form (live count, save, results, mark seen,
edit round trip, inverted range), add company, board override (create, Workday hint and 422, 409),
every top-level page. No console errors.

## Not verified

- det-21 (jscpd), det-22 (gitleaks), det-23 (osv-scanner): tools not installed; skipped, not passed.
- Visual appearance of the new UI.
- Live SmartRecruiters and Rippling probe payload shapes (tests use recorded shapes).
- Stored rows are not backfilled: old Singapore/Hong Kong postings, old zero-scored postings and old
  "Hiring" skill tags change only when a posting's text changes.
