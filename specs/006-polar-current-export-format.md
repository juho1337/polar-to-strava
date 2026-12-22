# SPEC-006: Polar current export format (adapter) and evidence-based sport mapping

Status: Implemented (approved by owner 2026-12-06)
Created: 2026-12-06
Approval: 2026-12-06, Product Owner approved the plan and authorised the specification and implementation ("Hyväksyn ehdottamasi suunnan ... Tue sekä vanhaa että uutta Polar-vientimuotoa").
Related: [polar-training-session.md](../docs/polar-training-session.md), [SPEC-003](003-audit-performance.md)
Risk tier: safety-critical (timestamp and timezone handling, FIT/TCX input integrity, identifiers, compatibility).

## Problem and motivation

A fresh Polar Flow data export (3,484 sessions, December 2026) is read as zero activities: the scanner only
accepts `training-session-*.json` while the export uses `training-session_*.json`, and the JSON structure
differs from the "exportVersion 2.x" shape the importer was written for. Accepting the files without
mapping the new fields would produce activities with no distance, heart rate, duration or route
(demonstrated: 2,974 files parse with every measurement missing). Data integrity takes precedence over
the number of accepted files.

## Current behavior

`polar/scanner.py` matches `training-session-` only. `polar/training_session.py` reads ISO-8601 durations,
`samples.<stream>[]{dateTime,value}`, `recordedRoute`, `laps[]` with `splitTime/duration`, `timeZoneOffset`
and string sport names.

## Observed current format (evidence)

Derived from the owner's real export (structure only; no personal data is committed) and cross-checked
against the legacy migration manifest of 2,928 earlier migrated activities (2,876 matched by start instant):

| Aspect | Current format |
| --- | --- |
| File name | `training-session_<local time>_<n>-<uuid>.json` (underscore); legacy `training-session-...` (hyphen) |
| Local time | `startTime`/`stopTime` are naive local timestamps (no offset), `timezoneOffsetMinutes` = minutes east of UTC (session and exercise). Applying it reproduces the legacy `resolved_utc_start` for all 2,876 matched sessions. 40 sessions have no offset. |
| Duration | `durationMillis` (ms); matches `stopTime - startTime` (median difference 0.28 s) |
| Distance | `distanceMeters` (m), session and exercise; absent for sessions without distance |
| Heart rate | `hrAvg`, `hrMax` (session), `statistics.statistics[]{type,avg,max,min}` |
| Sport | `sport.id` numeric string. 22 ids observed, mapping to the legacy Polar sport names without conflict (SPORT_IDS in the adapter). Ids 5 and 204 have no evidence. |
| Streams | `samples.samples[]{type, intervalMillis, values[]}`, values aligned to the exercise start, `intervalMillis` 1000 and `len*interval == durationMillis`; `"NaN"` strings mean missing. Types: HEART_RATE (bpm), SPEED (km/h), DISTANCE (m), ALTITUDE (m), TEMPERATURE (°C), CADENCE, LEFT_CRANK_* (power-related, see below) |
| Route | `routes.route{startTime, wayPoints[]{latitude, longitude, altitude, elapsedMillis}}`; `routes.transitionRoute` has the same shape but unknown meaning |
| Laps | `laps` is an object `{laps: [], autoLaps: []}`; items have `durationMillis`, `splitTimeMillis` (cumulative), optional `distanceMeters`, `ascentMeters`, `descentMeters`, `statistics` |
| Zones | `zones[]{type, zones[]{lowerLimit, higherLimit, inZone (ms), distanceMeters}}`, types HEART_RATE, SPEED, POWER; HR `inZone` sums to ~88 % of the duration, i.e. milliseconds |
| Other | `pauseTimes[]{startTime,endTime}`, `calories`, `name`, `note`, `deviceId`, `product.modelName`, `trainingLoad*`, `physicalInformation` (personal profile) |

## Intended behavior

1. The scanner accepts `training-session-` and `training-session_` prefixes (case-insensitive, `.json`).
2. A format detector selects the adapter from the payload structure (exercises with `durationMillis`/`samples.samples`), never from the file name. The legacy and current adapters coexist, also inside one export folder.
3. The current adapter produces the same domain `Activity` as the legacy one (same `Sport` enum, laps, trackpoints, zones) so FIT/TCX/audit/manifest code is unchanged.
4. Time: naive local timestamps are interpreted with `timezoneOffsetMinutes` (or the explicit timezone override when the source has none). A source offset plus an override is an error (as today); a timestamp that already carries an offset plus an override is an error. Missing offset with no override raises the existing "requires a valid timezone offset" error so such sessions are classified as needing a timezone.
5. Units: speed km/h to m/s, durations ms to s, zone `inZone` ms to s; distances/altitude/temperature unchanged.
6. Missing is not zero: `"NaN"`, absent fields and `null` become `None`; sessions without GPS (e.g. strength) are valid.
7. Sport ids map to the legacy Polar sport names and then through the existing sport table; an id without evidence maps to `Sport.OTHER` and is reported as a diagnostic.
8. Altitude: the sensor ALTITUDE stream wins; route altitude only when the exercise has none (as in `polar-altitude-power.md`). `LEFT_CRANK_*` streams are not mapped to power (unresolved, as documented); route `transitionRoute` is not mapped.
9. Laps: manual laps are used when present, otherwise auto laps. Lap boundaries come from the cumulative `splitTimeMillis`; inconsistencies beyond 20 ms are an error. A remainder after the last lap is added as a structural lap without distance.
10. Every source value that is not carried into the domain model is listed in `Activity.extensions["diagnostics"]` (stable codes: unmapped sample type, left-crank power, transition route, undatable waypoints, route points outside the exercise, auto laps ignored, pause times not applied, unmapped sport id, other zone types). Personal profile data (`physicalInformation`: birthday, weight, height, sex, …) is never copied.

## Scope and non-goals

In: scanner, detector, adapter, diagnostics, tests with synthetic fixtures, documentation. Out: changing FIT/TCX writers, mapping left-crank power, applying pauses to the timer, interpreting `transitionRoute`, daily `activity-*.json` files, other export file types.

## Data, state and compatibility impact

Stable activity ids remain content hashes of the source file bytes, so a re-export gets new ids; duplicate protection against earlier migrations therefore relies on start-instant matching (done in the desktop application, which already matches legacy history by start time). Legacy-format sessions parse byte-identically to before. Manifest schema and JSON Lines contract are unchanged; new diagnostics live in domain `extensions` only.

## Error and recovery behavior

A file the adapter cannot interpret fails with `PolarValidationError` naming the reason; it is never silently accepted with missing measurements. Unknown future formats fail with an explicit "unsupported Polar export structure" error.

## Data integrity, security and privacy

Real export data is used read-only for analysis; tests use synthetic fixtures built from the structure above. No personal data is committed, logged or sent anywhere.

## Edge cases

Sessions with no samples; all-`NaN` streams; samples shorter than the exercise; waypoints without `elapsedMillis`; both manual and auto laps; DST-dependent offsets (offset is per session, no zone rules are inferred); offset beyond ±14 h; unknown sample types; multiple exercises in one session; non-numeric stream values.

## Acceptance criteria
- AC-01: Hyphen and underscore session files are discovered; other JSON files are not.
- AC-02: A current-format session yields distance, duration, average/max heart rate, calories, name/note, device model, sport, laps, trackpoints with heart rate/speed/distance/altitude/temperature, zones and route locations equal to the fixture values after unit conversion.
- AC-03: Local times with `timezoneOffsetMinutes` map to the expected UTC instants; a missing offset raises the timezone error and succeeds with an override; override plus source offset fails.
- AC-04: A session without route/samples (strength) parses with `None` for the absent measurements.
- AC-05: `"NaN"` values never become 0; non-numeric values fail.
- AC-06: Each of the 22 evidenced sport ids maps to its legacy sport; unknown ids give `Sport.OTHER` plus a diagnostic.
- AC-07: Unmapped data (left-crank streams, transition route, auto laps beside manual laps, pauses, extra zone types) produces the documented diagnostic codes and no power values.
- AC-08: Lap boundaries follow cumulative splits, every trackpoint belongs to exactly one lap, and inconsistent splits fail.
- AC-09: Legacy-format fixtures parse exactly as before (existing tests unchanged and green).
- AC-10: `physicalInformation` content never appears in the activity or its extensions.
- AC-11: The detector chooses the adapter from structure for a file with an unexpected name; an unrecognised structure fails explicitly.

## Open questions
None. Sport ids 5 and 204 and the meaning of `transitionRoute` stay unmapped by design until evidence exists.

## Decision log
- 2026-12-06: Sport ids are mapped from observed evidence (legacy manifest join, 2,876 matches, zero conflicts) rather than from guessed Polar documentation.
- 2026-12-06: Auto laps are used only when no manual laps exist, to avoid double-counting; the choice is reported in diagnostics.

## Completion
Implemented in the PR that adds `polar/current_session.py` (see docs/polar-current-export.md). All acceptance criteria are covered by `tests/test_current_session.py` and `tests/test_scanner.py`; the full suite, ruff, black and mypy pass. Real-export dry-run (owner machine, read-only): 3,443 of 3,484 sessions parse; 40 need a timezone (no offset in the source); 1 is rejected because its samples run 8,880 s past the exercise. Deviations: none. Follow-up: app-level duplicate matching against legacy history by start instant, timezone assistance, sport id 5 and 204 evidence.
