# SPEC-009: Use route altitude when the sensor altitude stream is implausible

Status: Implemented (owner decision 2026-12-15: "käytä gps" — use the GPS altitude)
Created: 2026-12-15
Approval: 2026-12-15, Product Owner chose, from three options (drop the altitude channel / use GPS altitude / leave the session out), to use the GPS route altitude.
Related: PR #17 (validation error `track.altitude_below_fit_minimum`), juho-run-lab `docs/source-loss-diagnostic.md`
Risk tier: safety-critical (changes which source data reaches a FIT file; FIT output integrity).

## Problem and motivation

One real snowboarding session has a barometric `ALTITUDE` sample stream that drifts down to −548 m (461 samples below −500 m, the lowest value FIT can store), while its GPS route altitudes are 1688–2843 m. The session is excluded today. The importer already refuses to mix the two sources in one session ("never mix route elevation into a session that has a populated standalone altitude stream"); that rule stays.

## Current behavior

- Sensor altitude present: it is the only altitude used; route altitudes are ignored.
- Any altitude below −500 m: validation error `track.altitude_below_fit_minimum`, session excluded.

## Intended behavior

For a current-format training session, per exercise, when **all** of these hold:

1. the sensor altitude stream has at least one sample below −500 m;
2. the route has altitude values, at least one, and every route altitude is ≥ −500 m;

then the sensor altitude stream is discarded **entirely** for that exercise and the route altitudes are used instead (still one source only, never mixed). The activity records the diagnostic `altitude_from_route_sensor_below_fit_minimum:<n>` (n = number of discarded sensor samples), which the audit already reports as an `adapter_…` warning, so the substitution is visible in reports and the host.

In every other case behavior is unchanged: a plausible sensor stream is kept as is; an implausible sensor stream with no usable route altitude still ends in `track.altitude_below_fit_minimum` (exclusion).

## Scope and non-goals

- Only the current Polar training-session format. The legacy format keeps the validation error.
- No altitude smoothing, correction, offsetting or clamping; values are used exactly as recorded.
- Source files are never modified. FIT verification is not weakened: the generated FIT is verified against the same domain values as always (which now carry the route altitudes).
- No change to upload logic, identifiers or contract.
- The FIT-only validation error applies to FIT workflows only (audit and migration, `ActivityValidator(fit_output=True)`); plain TCX conversion keeps every recorded value.

## Edge cases

- Sensor stream with only a few samples below −500 m: still discarded entirely (a stream that reports impossible values is not trusted partially).
- Route altitude also implausible: no substitution; validation error as today.
- Several exercises: decided per exercise.
- Stable activity id is derived from the source file and is unchanged.

## Acceptance criteria

- AC-01: sensor altitude with a sample < −500 m and a plausible route → trackpoint altitudes equal the route altitudes; no sensor altitude remains.
- AC-02: the diagnostic `altitude_from_route_sensor_below_fit_minimum:<n>` is present with the right count and appears as an audit warning.
- AC-03: plausible sensor altitude + route → unchanged (sensor altitude only).
- AC-04: implausible sensor and no route altitude, or an implausible route → no substitution; validation still reports `track.altitude_below_fit_minimum`.
- AC-05: the resulting activity converts to a FIT that passes the existing verification.
- AC-06: no source file is modified.

## Completion

Implemented in PR #17. AC-01..AC-06 are covered by `tests/test_current_session.py` (importer, FIT round-trip, audit). Audit mirrors the importer so the intended substitution is not reported as `source_altitude_loss`; the one-second edge-waypoint tolerance applies to the substituted altitude as it does to GPS. Checked read-only on the owner's real export: the single affected session now audits as ready to migrate with warning `adapter_altitude_from_route_sensor_below_fit_minimum:461`. Deviations after Codex review: the validation error is FIT-only (TCX conversion keeps such values), and the audit takes the route altitude count from all route waypoints with the same edge tolerance as GPS instead of re-deriving the importer's filtering.
