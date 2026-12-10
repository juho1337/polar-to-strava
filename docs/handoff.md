# Handoff (single living status document)

Purpose: a new Claude session can continue without earlier conversation. Update this file when a PR is opened, merged or reviewed. The desktop app has its own handoff in `juho1337/juho-run-lab` (`docs/handoff.md`).

Last updated: 2026-12-11 (reboot recovery). Owner language: Finnish. Owner merges PRs; Claude never merges. Workflow: Claude implements, Codex reviews (`@codex review`), Claude fixes, owner approves. Process tiers: `specs/README.md`.

## Hard rules
- No real Strava uploads or OAuth without explicit owner authorization; tests mock Strava. Never modify the original Polar export. No real activity data, tokens or personal data in commits.
- Safety-critical areas (upload recovery, duplicates, FIT integrity, timezone/timestamps, credentials, compatibility) need an owner-approved spec first.
- Windows checks: `.venv\Scripts\python -m pytest`, `ruff check .`, `black --check`, `mypy services`. Write files with LF.

## State of main (b887f92)
Merged: SPEC-001/002 upload recovery, rate limiting and duplicate-response handling (0.2.0); SPEC-003 audit performance (2.27x cold, incremental cache); SPEC-004 desktop JSON Lines contract; SPEC-005 Strava activity lookup (contract 1.1); SPEC-006 current Polar export adapter (#11). Real export of 3,484 files: 3,441 valid FIT, 40 need timezone, 3 excluded, 43 failed before the adapter; full audit ~35 min (FIT build/verify = 98% of per-file time, see `docs/performance-baseline.md`).

## Open PRs
| PR | Content | State |
| --- | --- | --- |
| #13 `feat/audit-stage-timings` (issue #12) | `summary.stage_seconds` (source_read, parse_validate, fit_build_verify, disk_write_verify, fit_validate); fixes the CI-only failure of `test_audit_summary_parity` (path wrapping at width 100, failing on main since #9) | 573 tests, ruff/black/mypy clean locally; Codex requested 2026-12-11 |

## Next tasks
1. Owner decision needed for faster FIT verification (SPEC-003 D3, out of scope without differential tests): a faster verified decoder is the only way past ~2.3x cold.
2. `timezone.revert` (undo of an applied timezone override) needs a spec; requested by the app's timezone UX (juho-run-lab #31).
3. Fake-Strava contract tests for resume after kill, 429 and status polling already exist (`tests/test_strava_*`); extend only if Codex or the owner finds a gap.
4. Branch cleanup: `develop`, `spec-001-foundation`, `docs/simplify-sdd-workflow`, `feat/desktop-integration-contract`, `perf/audit-baseline-profiling`, `spec/strava-activity-lookup`, `chore/ai-development-workflow` are all merged into main (ask the owner before deleting).

## Owner decisions open
- 15 sessions with real source loss (13 GPS, 2 altitude) are excluded: confirm.
- Engine refuses workspaces with byte-identical session files: keep or relax.
- Whether to delete merged remote branches.

## Known issues
- `audit` can hang on Windows with open stdin and workers>1 (the app closes stdin and kills the tree on cancel); root cause open.
- Main CI was red since #9 because of the path-wrapping test above (fixed in #13).
