# Polar current export format

Implements [SPEC-006](../specs/006-polar-current-export-format.md). Module `polar/current_session.py`; detection is by structure
(`is_current_training_session`), never by file name, so legacy and current sessions can share a folder. Sessions are discovered
as `training-session-*.json` and `training-session_*.json`.

## Field mapping and units

| Source field | Domain | Conversion |
| --- | --- | --- |
| `startTime`, `stopTime` (naive local) + `timezoneOffsetMinutes` | `started_at`, `ended_at` (aware) | offset = minutes east of UTC; no offset -> "requires a valid timezone offset" (needs timezone), or the explicit override |
| `durationMillis` | `recorded_duration_s`; exercise end | ms -> s; must agree with `stopTime` within 1 s (stopTime is truncated to whole seconds) |
| `distanceMeters` | `distance_m` | m; absent stays `None` (falls back to the last DISTANCE sample) |
| `hrAvg`, `hrMax` (or `statistics` HEART_RATE avg/max) | average/maximum heart rate | bpm |
| `calories`, `name`, `note` | `calories`, `name`, `description` | – |
| `deviceId`, `product.modelName` | `device` | – |
| `exercises[].ascentMeters/descentMeters` | `ascent_m/descent_m` (single exercise) | m |
| `sport.id` | `sport` | via `SPORT_IDS` (22 evidenced ids) -> legacy Polar name -> existing sport table; others `OTHER` + diagnostic |
| `samples.samples[]` HEART_RATE/SPEED/DISTANCE/ALTITUDE/TEMPERATURE/CADENCE | trackpoints | one value per `intervalMillis` from the exercise start; `"NaN"` = missing; SPEED km/h -> m/s |
| `routes.route.wayPoints[]` | trackpoint `location` (+ altitude when no sensor altitude) | `route.startTime + elapsedMillis` |
| `laps.laps` (else `laps.autoLaps`) | `laps` | boundaries from cumulative `splitTimeMillis` (20 ms tolerance); structural remainder lap if the splits stop early |
| `zones[]` type HEART_RATE | `zones["heart_rate"]` | `inZone` ms -> s |

## Not carried into the domain model (reported in `extensions["diagnostics"]`)

`unmapped_sample_type:<T>`, `left_crank_power_not_mapped` (unresolved, see [polar-altitude-power](polar-altitude-power.md)),
`transition_route_not_mapped`, `route_waypoints_without_time:<n>`, `route_waypoints_outside_exercise:<n>`, `auto_laps_ignored:<n>`,
`pause_times_not_applied:<n>`, `zones_not_mapped:<type>`, `lap_remainder_added`, `lap_added_for_exercise_without_laps:<n>`,
`route_waypoints_dropped_within_one_second_of_exercise_bounds:<n>`, `unmapped_sport_id:<id>`. The personal
`physicalInformation` profile (birthday, weight, height, sex, thresholds) is never copied.

## Source inventory and loss policy

The audit counts raw observations of the current format itself (finite sample values, route waypoints with coordinates;
`NaN` is a missing sample, never zero) and compares them with the FIT, so `source_<sensor>_loss` and the migration
exclusion work for this format as for the legacy one. Adapter diagnostics reach the audit as `adapter_<code>` warnings.
A route waypoint is never moved onto a boundary: outside the exercise it is dropped and reported. Waypoints within one
second outside the exercise (the final fix is rounded; 496 real files had exactly one) are reported as
`route_waypoints_dropped_within_one_second_of_exercise_bounds` and are not a loss; farther or undated waypoints are a
loss. A real export of 3,484 files then had 15 sessions with real source loss (13 GPS, 2 altitude), previously invisible.
An exercise without laps next to one with laps gets a structural lap, reported.

## Evidence for the sport ids

Sport ids were derived by matching 2,876 sessions of a real export, by start instant, to the legacy migration manifest of earlier
migrated activities; each id mapped to exactly one legacy name. Ids 5 and 204 appeared without evidence and stay unmapped.

## Limits

Daily `activity-*.json`, sleep, nightly recharge and other export files are not training sessions and are ignored.
