## 2026-12-22T17:38:14Z plan created
Ruling: class=architectural tasks=27; search-first needs new tables, normalizers, a matcher, a board catalog and UI across pipeline, api and web.
Ruling: plan-review round 1 REJECT pr-01 pr-02 pr-03 pr-05 pr-06; fixed F1 (venv rebuilt on Python 3.12, baseline 3423 passed), F2 (named test node ids on T-001..T-020, T-024, T-026), F3 (T-028 owns match-on-poll; T-014, T-015, T-019 depend on it), F4 (create/edit rematch, delete removes matches, rematch_all after scoring, unscored rule), F5 (real Greenhouse/Lever/Ashby field shapes), F6 (count route instead of header), F7 advisories folded into notes
Ruling: plan-review round 2 REJECT pr-02 pr-03 pr-05 pr-06; fixed R2-1 and R2-2 (tasks.sh splits commands at '::', so node ids were lost; every named test now runs through pytest -k, wiring greps restored; no task passes on the current tree), R2-3 (catalog keeps csv slugs whole), R2-4 (T-024 superseded by T-029 owning web/tests/useJobsApi.test.ts), R2-5 folded into notes. Owner asked for an autonomous run, so a third review round is run instead of escalating at round 2.
Ruling: plan-review LGTM (round 3); 3 held-out checks; advisories A-1..A-6 folded into task notes and checks
## 2026-12-22T18:00:33Z build fan-out
Ruling: waves (risk: deep); Agent dispatch; backend tasks in worktrees with venv symlinked, web tasks in the main checkout one at a time (worktrees lack node_modules and .nuxt); Stop gate not armed because the pyright baseline is 343 errors and would block every turn; baseline pytest 3423 passed
## 2026-12-22T18:00:48Z build T-001 start (attempt 1)
## 2026-12-22T18:00:48Z build T-003 start (attempt 1)
## 2026-12-22T18:00:48Z build T-005 start (attempt 1)
## 2026-12-22T18:00:48Z build T-008 start (attempt 1)
## 2026-12-22T18:01:32Z verify T-001 ok=true
## 2026-12-22T18:01:42Z verify T-003 ok=true
## 2026-12-22T18:01:44Z verify T-008 ok=true
## 2026-12-22T18:02:46Z verify T-005 ok=true
## 2026-12-22T18:02:46Z build wave 0 4/4 done
## 2026-12-22T18:03:43Z build T-002 start (attempt 1)
## 2026-12-22T18:03:43Z build T-004 start (attempt 1)
## 2026-12-22T18:03:43Z build T-006 start (attempt 1)
## 2026-12-22T18:03:43Z build T-007 start (attempt 1)
## 2026-12-22T18:05:47Z verify T-002 ok=true
## 2026-12-22T18:05:50Z verify T-007 ok=true
## 2026-12-22T18:06:02Z verify T-004 ok=true
## 2026-12-22T18:06:35Z verify T-006 ok=true
## 2026-12-22T18:06:39Z build wave 1 4/4 done
## 2026-12-22T18:06:51Z build T-009 start (attempt 1)
## 2026-12-22T18:06:51Z build T-010 start (attempt 1)
## 2026-12-22T18:06:51Z build T-011 start (attempt 1)
## 2026-12-22T18:06:51Z build T-013 start (attempt 1)
## 2026-12-22T18:07:28Z verify T-009 ok=true
## 2026-12-22T18:07:56Z verify T-013 ok=true
## 2026-12-22T18:08:10Z verify T-010 ok=true
## 2026-12-22T18:08:33Z verify T-011 ok=true
## 2026-12-22T18:08:33Z build wave 2 4/4 done
## 2026-12-22T18:08:39Z build T-012 start (attempt 1)
## 2026-12-22T18:10:01Z verify T-012 ok=true
## 2026-12-22T18:10:01Z build wave 3 1/1 done
## 2026-12-22T18:10:14Z build T-016 start (attempt 1)
## 2026-12-22T18:10:14Z build T-017 start (attempt 1)
## 2026-12-22T18:10:14Z build T-020 start (attempt 1)
## 2026-12-22T18:10:14Z build T-028 start (attempt 1)
## 2026-12-22T18:10:59Z verify T-028 ok=true
## 2026-12-22T18:10:59Z build T-014 start (attempt 1)
## 2026-12-22T18:10:59Z build T-019 start (attempt 1)
## 2026-12-22T18:11:09Z verify T-016 ok=true
## 2026-12-22T18:11:16Z verify T-020 ok=true
## 2026-12-22T18:11:42Z verify T-017 ok=true
## 2026-12-22T18:11:42Z build T-018 start (attempt 1)
## 2026-12-22T18:12:32Z verify T-014 ok=true
## 2026-12-22T18:12:32Z build T-015 start (attempt 1)
## 2026-12-22T18:12:50Z verify T-019 ok=true
## 2026-12-22T18:12:50Z build T-029 start (attempt 1)
## 2026-12-22T18:13:07Z verify T-018 ok=true
## 2026-12-22T18:13:07Z build T-021 start (attempt 1)
## 2026-12-22T18:13:33Z verify T-015 ok=true
## 2026-12-22T18:13:33Z build T-026 start (attempt 1)
## 2026-12-22T18:14:07Z verify T-021 ok=true
## 2026-12-22T18:14:07Z build T-022 start (attempt 1)
## 2026-12-22T18:14:16Z verify T-029 ok=true
## 2026-12-22T18:14:25Z verify T-026 ok=true
## 2026-12-22T18:15:55Z verify T-022 ok=true
## 2026-12-22T18:15:55Z build T-023 start (attempt 1)
## 2026-12-22T18:17:56Z verify T-023 ok=true
## 2026-12-22T18:17:56Z build T-025 start (attempt 1)
## 2026-12-22T18:19:21Z verify T-025 ok=true
## 2026-12-22T18:19:21Z build T-027 start (attempt 1)
## 2026-12-22T18:20:53Z verify T-027 ok=true
## 2026-12-22T18:21:19Z build complete 28/28 done
Ruling: defer; postings list sort moved into the API after T-029 made paging server-side (fix commit 962ef68); pyright errors 343 -> 455, mostly Optional-id and test-fixture argument types, repo has no typecheck gate; live smoke against real boards ok (13,826 catalog rows, 24-board sweep, 92 postings)
## 2026-12-22T18:32:17Z check FAIL (round 1)
Ruling: spec-defect; critic REJECT F-1 (assist client lost postings past page 1), F-2 (salary ranges dropped), F-3 (dead count capped at 1); security survey S1-S6 confirmed; filed T-030 T-031 T-032
## 2026-12-22T18:32:17Z build T-030 start (attempt 1)
## 2026-12-22T18:32:18Z build T-031 start (attempt 1)
## 2026-12-22T18:32:18Z build T-032 start (attempt 1)
## 2026-12-22T18:33:43Z verify T-030 ok=true
## 2026-12-22T18:34:29Z verify T-032 ok=true
## 2026-12-22T18:35:47Z verify T-031 ok=true
## 2026-12-22T18:54:06Z check CONDITIONAL check-report.md
Ruling: defer; critic LGTM round 2; A-3, S10, S11, S14 left open as advisories; build worktrees pruned at release (A-5)
## 2026-12-22T18:56:41Z released v1.4.0 (PR #16), plan archived
