"""SPEC-006: current Polar export format. All fixtures are synthetic."""

import json
from copy import deepcopy
from datetime import UTC, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from domain import ActivitySource, Sport
from polar.current_session import SPORT_IDS, is_current_training_session
from polar.errors import PolarValidationError
from polar.parser import parse_activity
from polar.scanner import scan_activities

NAN = "NaN"


def make_session(**overrides: Any) -> dict[str, Any]:
    """A 10 s run: 1 Hz streams, a 3-point route, two laps; local time 12:00:00 at UTC+03:00."""
    exercise: dict[str, Any] = {
        "identifier": {"id": "1"},
        "startTime": "2030-06-01T12:00:00",
        "stopTime": "2030-06-01T12:00:10",
        "durationMillis": 10_000,
        "timezoneOffsetMinutes": 180,
        "distanceMeters": 30.0,
        "ascentMeters": 2.0,
        "descentMeters": 1.0,
        "calories": 5,
        "sport": {"id": "1"},
        "samples": {
            "samples": [
                {
                    "type": "HEART_RATE",
                    "intervalMillis": 1000,
                    "values": [100.0, 101.0, NAN, 103.0] + [110.0] * 6,
                },
                {"type": "SPEED", "intervalMillis": 1000, "values": [3.6, 7.2] + [NAN] * 8},
                {
                    "type": "DISTANCE",
                    "intervalMillis": 1000,
                    "values": [float(i * 3) for i in range(10)],
                },
                {
                    "type": "ALTITUDE",
                    "intervalMillis": 1000,
                    "values": [10.0 + i for i in range(10)],
                },
                {"type": "TEMPERATURE", "intervalMillis": 1000, "values": [12.5] * 10},
                {"type": "CADENCE", "intervalMillis": 1000, "values": [80.0] * 10},
            ]
        },
        "routes": {
            "route": {
                "startTime": "2030-06-01T12:00:00",
                "wayPoints": [
                    {"latitude": 60.1, "longitude": 24.9, "altitude": 500.0, "elapsedMillis": 0},
                    {
                        "latitude": 60.1001,
                        "longitude": 24.9001,
                        "altitude": 501.0,
                        "elapsedMillis": 5000,
                    },
                    {
                        "latitude": 60.1002,
                        "longitude": 24.9002,
                        "altitude": 502.0,
                        "elapsedMillis": 9000,
                    },
                ],
            }
        },
        "laps": {
            "laps": [
                {"durationMillis": 4000, "splitTimeMillis": 4000, "distanceMeters": 12.0},
                {
                    "durationMillis": 6000,
                    "splitTimeMillis": 10000,
                    "distanceMeters": 18.0,
                    "ascentMeters": 1.0,
                },
            ]
        },
        "zones": [
            {
                "type": "ZONE_TYPE_HEART_RATE",
                "zones": [{"lowerLimit": 90.0, "higherLimit": 120.0, "inZone": 8000}],
            },
            {
                "type": "ZONE_TYPE_SPEED",
                "zones": [{"lowerLimit": 1.0, "higherLimit": 5.0, "inZone": 1000}],
            },
        ],
        "statistics": {
            "statistics": [{"type": "HEART_RATE", "avg": 108.0, "max": 112.0, "min": 99.0}]
        },
        "pauseTimes": [{"startTime": "2030-06-01T12:00:04", "endTime": "2030-06-01T12:00:05"}],
    }
    payload: dict[str, Any] = {
        "identifier": {"id": "1"},
        "startTime": "2030-06-01T12:00:00",
        "stopTime": "2030-06-01T12:00:10",
        "durationMillis": 10_000,
        "timezoneOffsetMinutes": 180,
        "distanceMeters": 30.0,
        "calories": 5,
        "hrAvg": 108,
        "hrMax": 112,
        "name": "Test run",
        "note": "synthetic",
        "deviceId": "ABC123",
        "product": {"modelName": "Test Watch"},
        "sport": {"id": "1"},
        "physicalInformation": {"birthday": "1900-01-01", "weightKg": 80.0, "sex": "X"},
        "exercises": [exercise],
    }
    payload.update(overrides)
    return payload


def write(
    tmp_path: Path,
    payload: dict[str, Any],
    name: str = "training-session_2030-06-01T12-00-00_1-abc.json",
) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_scanner_finds_hyphen_and_underscore_sessions(tmp_path: Path) -> None:  # AC-01
    (tmp_path / "training-session_2030-01-01.json").write_text("{}", encoding="utf-8")
    (tmp_path / "TRAINING-SESSION-2018.JSON").write_text("{}", encoding="utf-8")
    (tmp_path / "activity-2030-01-01.json").write_text("{}", encoding="utf-8")
    (tmp_path / "training-target-2030.json").write_text("{}", encoding="utf-8")
    assert [p.name for p in scan_activities(tmp_path)] == [
        "TRAINING-SESSION-2018.JSON",
        "training-session_2030-01-01.json",
    ]


def test_current_session_maps_measurements_with_unit_conversion(
    tmp_path: Path,
) -> None:  # AC-02, AC-03
    activity = parse_activity(write(tmp_path, make_session()))
    assert activity.source is ActivitySource.POLAR_FLOW
    assert activity.sport is Sport.RUNNING
    assert (activity.name, activity.description) == ("Test run", "synthetic")
    assert activity.distance_m == 30.0
    assert activity.calories == 5
    assert activity.recorded_duration_s == 10.0
    assert (activity.average_heart_rate_bpm, activity.maximum_heart_rate_bpm) == (108, 112)
    assert (activity.ascent_m, activity.descent_m) == (2.0, 1.0)
    assert activity.device is not None
    assert (activity.device.manufacturer, activity.device.model, activity.device.serial_number) == (
        "Polar",
        "Test Watch",
        "ABC123",
    )
    # 12:00:00 at UTC+03:00 is 09:00:00 UTC
    assert activity.started_at.utcoffset() == timedelta(hours=3)
    assert activity.started_at.astimezone(UTC).hour == 9
    points = activity.trackpoints
    by_second = {p.timestamp.second: p for p in points if p.heart_rate is not None}
    assert by_second[0].heart_rate is not None and by_second[0].heart_rate.bpm == 100
    assert 2 not in by_second  # NaN heart rate is missing, not zero
    first = points[0]
    assert first.speed_mps == pytest.approx(1.0)  # 3.6 km/h
    assert first.distance_m == 0.0
    assert first.altitude_m == 10.0  # sensor altitude wins over route altitude (500)
    assert first.temperature is not None and first.temperature.celsius == 12.5
    assert first.cadence is not None and first.cadence.rpm == 80.0
    assert first.location is not None and first.location.latitude == 60.1
    assert activity.zones["heart_rate"][0].duration_s == 8.0  # ms -> s
    assert "speed" not in activity.zones


def test_laps_follow_cumulative_splits_and_every_point_is_in_one_lap(
    tmp_path: Path,
) -> None:  # AC-08
    activity = parse_activity(write(tmp_path, make_session()))
    assert [lap.duration.total_seconds() for lap in activity.laps] == [4.0, 6.0]
    assert activity.laps[0].distance_m == 12.0 and activity.laps[1].ascent_m == 1.0
    assert sum(len(lap.trackpoints) for lap in activity.laps) == len(activity.trackpoints)
    boundary = [p for p in activity.trackpoints if p.timestamp.second == 4]
    assert all(p in activity.laps[1].trackpoints for p in boundary)


def test_inconsistent_laps_fail(tmp_path: Path) -> None:  # AC-08
    payload = make_session()
    payload["exercises"][0]["laps"]["laps"][1]["durationMillis"] = 5000
    with pytest.raises(PolarValidationError, match="inconsistent"):
        parse_activity(write(tmp_path, payload))


def test_missing_offset_needs_timezone_and_override_works(tmp_path: Path) -> None:  # AC-03
    payload = make_session()
    del payload["timezoneOffsetMinutes"]
    del payload["exercises"][0]["timezoneOffsetMinutes"]
    path = write(tmp_path, payload)
    with pytest.raises(PolarValidationError, match="valid timezone offset"):
        parse_activity(path)
    activity = parse_activity(path, timezone(timedelta(hours=2)))
    assert activity.started_at.astimezone(UTC).hour == 10


def test_override_with_source_offset_or_aware_timestamp_is_rejected(
    tmp_path: Path,
) -> None:  # AC-03
    with pytest.raises(PolarValidationError, match="conflicts"):
        parse_activity(write(tmp_path, make_session()), UTC)
    payload = make_session(startTime="2030-06-01T12:00:00+03:00")
    del payload["timezoneOffsetMinutes"]
    del payload["exercises"][0]["timezoneOffsetMinutes"]
    with pytest.raises(PolarValidationError, match="conflicts"):
        parse_activity(write(tmp_path, payload), UTC)


def test_offset_out_of_range_is_rejected(tmp_path: Path) -> None:  # AC-03
    payload = make_session()
    payload["exercises"][0]["timezoneOffsetMinutes"] = 15 * 60
    with pytest.raises(PolarValidationError, match="valid timezone offset"):
        parse_activity(write(tmp_path, payload))


def test_session_without_gps_or_streams_is_valid(tmp_path: Path) -> None:  # AC-04
    payload = make_session(sport={"id": "15"})
    ex = payload["exercises"][0]
    ex["samples"] = {}
    ex["routes"] = {}
    ex["laps"] = {}
    ex.pop("distanceMeters")
    payload.pop("distanceMeters")
    activity = parse_activity(write(tmp_path, payload))
    assert activity.sport is Sport.STRENGTH_TRAINING
    assert activity.distance_m is None
    assert activity.trackpoints == () and activity.laps == ()


def test_nan_is_missing_and_other_text_fails(tmp_path: Path) -> None:  # AC-05
    payload = make_session()
    payload["exercises"][0]["samples"]["samples"][0]["values"][0] = "bad"
    with pytest.raises(PolarValidationError, match="numbers or NaN"):
        parse_activity(write(tmp_path, payload))
    payload = make_session()
    payload["exercises"][0]["samples"]["samples"] = [
        {"type": "HEART_RATE", "intervalMillis": 1000, "values": [NAN] * 10}
    ]
    activity = parse_activity(write(tmp_path, payload))
    assert all(p.heart_rate is None for p in activity.trackpoints)


@pytest.mark.parametrize(("sport_id", "name"), sorted(SPORT_IDS.items()))
def test_every_evidenced_sport_id_matches_the_legacy_sport(
    tmp_path: Path, sport_id: str, name: str
) -> None:  # AC-06
    from polar.training_session import _sport

    activity = parse_activity(write(tmp_path, make_session(sport={"id": sport_id})))
    assert activity.sport is _sport(name)
    assert activity.extensions["polar_sport_id"] == sport_id
    assert not any(d.startswith("unmapped_sport_id") for d in activity.extensions["diagnostics"])


def test_unknown_sport_id_is_other_with_diagnostic(tmp_path: Path) -> None:  # AC-06
    activity = parse_activity(write(tmp_path, make_session(sport={"id": "999"})))
    assert activity.sport is Sport.OTHER
    assert "unmapped_sport_id:999" in activity.extensions["diagnostics"]


def test_unmapped_source_data_is_reported_and_power_is_not_invented(
    tmp_path: Path,
) -> None:  # AC-07
    payload = make_session()
    ex = payload["exercises"][0]
    ex["samples"]["samples"] += [
        {"type": "LEFT_CRANK_CURRENT_POWER", "intervalMillis": 1000, "values": [200.0] * 10},
        {"type": "MYSTERY", "intervalMillis": 1000, "values": [1.0] * 10},
    ]
    ex["routes"]["transitionRoute"] = {"startTime": "2030-06-01T12:00:00", "wayPoints": []}
    ex["laps"]["autoLaps"] = [{"durationMillis": 10000, "splitTimeMillis": 10000}]
    diagnostics = set(parse_activity(write(tmp_path, payload)).extensions["diagnostics"])
    assert {
        "left_crank_power_not_mapped",
        "unmapped_sample_type:MYSTERY",
        "transition_route_not_mapped",
        "auto_laps_ignored:1",
        "pause_times_not_applied:1",
        "zones_not_mapped:ZONE_TYPE_SPEED",
    } <= diagnostics
    assert all(p.power is None for p in parse_activity(write(tmp_path, payload)).trackpoints)


def test_auto_laps_used_when_no_manual_laps_and_remainder_added(
    tmp_path: Path,
) -> None:  # AC-07, AC-08
    payload = make_session()
    ex = payload["exercises"][0]
    ex["laps"] = {"autoLaps": [{"durationMillis": 6000, "splitTimeMillis": 6000}]}
    activity = parse_activity(write(tmp_path, payload))
    assert [lap.duration.total_seconds() for lap in activity.laps] == [6.0, 4.0]
    assert "lap_remainder_added" in activity.extensions["diagnostics"]


def test_route_points_without_time_or_outside_exercise_are_reported(tmp_path: Path) -> None:
    payload = make_session()
    points = payload["exercises"][0]["routes"]["route"]["wayPoints"]
    points.append({"latitude": 1.0, "longitude": 1.0})
    points.append({"latitude": 1.0, "longitude": 1.0, "elapsedMillis": 60_000})
    diagnostics = parse_activity(write(tmp_path, payload)).extensions["diagnostics"]
    assert "route_waypoints_without_time:1" in diagnostics
    assert "route_waypoints_outside_exercise:1" in diagnostics


def test_samples_far_beyond_the_exercise_fail(tmp_path: Path) -> None:
    payload = make_session()
    payload["exercises"][0]["samples"]["samples"][0]["values"] = [100.0] * 100
    with pytest.raises(PolarValidationError, match="outside its exercise"):
        parse_activity(write(tmp_path, payload))


def test_exact_duration_defines_the_end_when_stop_time_is_truncated(tmp_path: Path) -> None:
    payload = make_session()
    payload["exercises"][0]["durationMillis"] = payload["durationMillis"] = 10_600
    payload["exercises"][0]["laps"]["laps"][1].update(durationMillis=6600, splitTimeMillis=10_600)
    activity = parse_activity(write(tmp_path, payload))
    assert activity.recorded_duration_s == 10.6
    assert activity.laps[-1].ended_at - activity.started_at == timedelta(seconds=10.6)
    payload["exercises"][0]["durationMillis"] = 12_500
    with pytest.raises(PolarValidationError, match="disagrees"):
        parse_activity(write(tmp_path, payload))


def test_personal_profile_is_never_copied(tmp_path: Path) -> None:  # AC-10
    activity = parse_activity(write(tmp_path, make_session()))
    dump = repr(activity)
    assert "1900-01-01" not in dump and "physicalInformation" not in dump and "weightKg" not in dump


def test_detector_uses_structure_not_file_name(tmp_path: Path) -> None:  # AC-11
    payload = make_session()
    assert is_current_training_session(payload)
    activity = parse_activity(write(tmp_path, payload, name="renamed.json"))
    assert activity.extensions["source_format"] == "polar_current_training_session"
    legacy = {"startTime": "2030-06-01T12:00:00", "exercises": [{"startTime": "x"}]}
    assert not is_current_training_session(legacy)
    with pytest.raises(PolarValidationError):
        parse_activity(write(tmp_path, {"unrelated": True}, name="x.json"))


def test_legacy_sample_still_parses_as_before() -> None:  # AC-09
    sample = Path(__file__).parent / "samples" / "training-session-sanitized.json"
    activity = parse_activity(sample)
    assert activity.extensions.get("source_format") is None
    assert activity.source is ActivitySource.POLAR_FLOW


def test_multiple_exercises_are_combined(tmp_path: Path) -> None:
    payload = make_session()
    second = deepcopy(payload["exercises"][0])
    second["startTime"] = "2030-06-01T12:01:00"
    second["stopTime"] = "2030-06-01T12:01:10"
    second["routes"]["route"]["startTime"] = "2030-06-01T12:01:00"
    payload["stopTime"] = "2030-06-01T12:01:10"
    payload["exercises"].append(second)
    activity = parse_activity(write(tmp_path, payload))
    assert len(activity.laps) == 4
    assert sum(len(lap.trackpoints) for lap in activity.laps) == len(activity.trackpoints)


def test_route_waypoint_just_outside_the_exercise_is_reported_not_moved(tmp_path: Path) -> None:
    payload = make_session()
    points = payload["exercises"][0]["routes"]["route"]["wayPoints"]
    points.append({"latitude": 1.0, "longitude": 1.0, "elapsedMillis": -500})
    activity = parse_activity(write(tmp_path, payload))
    assert (
        "route_waypoints_dropped_within_one_second_of_exercise_bounds:1"
        in activity.extensions["diagnostics"]
    )
    assert all(p.timestamp >= activity.started_at for p in activity.trackpoints)
    assert not any(p.location and p.location.latitude == 1.0 for p in activity.trackpoints)


def test_exercise_without_laps_is_covered_when_another_has_laps(tmp_path: Path) -> None:
    payload = make_session()
    second = deepcopy(payload["exercises"][0])
    second["startTime"] = "2030-06-01T12:01:00"
    second["stopTime"] = "2030-06-01T12:01:10"
    second["routes"]["route"]["startTime"] = "2030-06-01T12:01:00"
    second["laps"] = {}
    payload["stopTime"] = "2030-06-01T12:01:10"
    payload["exercises"].append(second)
    activity = parse_activity(write(tmp_path, payload))
    assert len(activity.laps) == 3
    assert "lap_added_for_exercise_without_laps:1" in activity.extensions["diagnostics"]
    assert sum(len(lap.trackpoints) for lap in activity.laps) == len(activity.trackpoints)


def test_waypoints_at_the_same_instant_stay_separate_observations(tmp_path: Path) -> None:
    payload = make_session()
    points = payload["exercises"][0]["routes"]["route"]["wayPoints"]
    points.append({"latitude": 7.0, "longitude": 8.0, "elapsedMillis": 0})
    activity = parse_activity(write(tmp_path, payload))
    located = [p for p in activity.trackpoints if p.location is not None]
    assert len(located) == len(points)
    assert sum(1 for p in located if p.timestamp == activity.started_at) == 2
    assert any(p.location and p.location.latitude == 7.0 for p in located)


def test_a_tolerated_lap_overrun_is_clamped_inside_the_activity(tmp_path: Path) -> None:
    payload = make_session()
    laps = payload["exercises"][0]["laps"]["laps"]
    laps[-1].update(splitTimeMillis=10_010, durationMillis=laps[-1]["durationMillis"] + 10)
    activity = parse_activity(write(tmp_path, payload))
    assert activity.laps[-1].ended_at == activity.ended_at
    assert "lap_end_clamped_to_exercise_end" in activity.extensions["diagnostics"]


def test_a_final_lap_remainder_within_tolerance_is_absorbed(tmp_path: Path) -> None:
    payload = make_session()
    laps = payload["exercises"][0]["laps"]["laps"]
    laps[-1].update(splitTimeMillis=9_990, durationMillis=laps[-1]["durationMillis"] - 10)
    activity = parse_activity(write(tmp_path, payload))
    assert activity.laps[-1].ended_at == activity.ended_at
    assert "lap_end_extended_to_exercise_end" in activity.extensions["diagnostics"]
    assert sum(len(lap.trackpoints) for lap in activity.laps) == len(activity.trackpoints)


def test_multi_exercise_heart_rate_summary_is_not_taken_from_the_first_exercise(
    tmp_path: Path,
) -> None:
    payload = make_session()
    del payload["hrAvg"], payload["hrMax"]
    first = payload["exercises"][0]
    first["statistics"] = {"statistics": [{"type": "HEART_RATE", "avg": 100, "max": 112}]}
    second = deepcopy(first)
    second["startTime"] = "2030-06-01T12:01:00"
    second["stopTime"] = "2030-06-01T12:01:10"
    second["routes"]["route"]["startTime"] = "2030-06-01T12:01:00"
    second["statistics"] = {"statistics": [{"type": "HEART_RATE", "avg": 150, "max": 190}]}
    payload["stopTime"] = "2030-06-01T12:01:10"
    payload["exercises"].append(second)
    activity = parse_activity(write(tmp_path, payload))
    assert activity.maximum_heart_rate_bpm == 190
    assert activity.average_heart_rate_bpm is None
    single = make_session()
    del single["hrAvg"], single["hrMax"]
    single["exercises"][0]["statistics"] = first["statistics"]
    one = tmp_path / "one"
    one.mkdir()
    assert parse_activity(write(one, single)).average_heart_rate_bpm == 100


def test_coarse_sample_intervals_are_judged_by_the_last_observation(tmp_path: Path) -> None:
    payload = make_session()
    payload["exercises"][0]["durationMillis"] = payload["durationMillis"] = 8_000
    payload["exercises"][0]["stopTime"] = payload["stopTime"] = "2030-06-01T12:00:08"
    payload["exercises"][0]["samples"]["samples"] = [
        {"type": "HEART_RATE", "intervalMillis": 5000, "values": [100.0, 110.0]}
    ]
    payload["exercises"][0]["laps"] = {}
    payload["exercises"][0]["routes"] = {}
    activity = parse_activity(write(tmp_path, payload))
    assert [p.heart_rate.bpm for p in activity.trackpoints if p.heart_rate] == [100, 110]


def _set_sensor_altitude(payload: dict[str, Any], values: list[float]) -> dict[str, Any]:
    samples = payload["exercises"][0]["samples"]["samples"]
    next(s for s in samples if s["type"] == "ALTITUDE")["values"] = values
    return payload


def test_implausible_sensor_altitude_is_replaced_by_route_altitude(
    tmp_path: Path,
) -> None:  # SPEC-009 AC-01, AC-02
    payload = _set_sensor_altitude(make_session(), [10.0, -499.0, -520.0, -548.0] + [5.0] * 6)
    activity = parse_activity(write(tmp_path, payload))
    altitudes = [p.altitude_m for p in activity.trackpoints if p.altitude_m is not None]
    assert altitudes == [500.0, 501.0, 502.0]  # the route's own values, unchanged
    assert all(p.altitude_m is None or p.altitude_m >= 500.0 for p in activity.trackpoints)
    assert "altitude_from_route_sensor_below_fit_minimum:2" in activity.extensions["diagnostics"]


def test_plausible_sensor_altitude_is_untouched(tmp_path: Path) -> None:  # SPEC-009 AC-03
    activity = parse_activity(write(tmp_path, make_session()))
    assert activity.trackpoints[0].altitude_m == 10.0
    assert not any("altitude_from" in d for d in activity.extensions["diagnostics"])


def test_no_substitution_without_a_plausible_route_altitude(tmp_path: Path) -> None:  # AC-04
    bad = [10.0, -600.0] + [5.0] * 8
    payload = _set_sensor_altitude(make_session(), bad)
    for point in payload["exercises"][0]["routes"]["route"]["wayPoints"]:
        point.pop("altitude")
    activity = parse_activity(write(tmp_path, payload))
    assert min(p.altitude_m for p in activity.trackpoints if p.altitude_m is not None) == -600.0
    assert not any("altitude_from" in d for d in activity.extensions["diagnostics"])

    payload = _set_sensor_altitude(make_session(), bad)
    payload["exercises"][0]["routes"]["route"]["wayPoints"][1]["altitude"] = -510.0
    activity = parse_activity(
        write(tmp_path, payload, "training-session_2030-06-01T12-00-01_2-abc.json")
    )
    assert min(p.altitude_m for p in activity.trackpoints if p.altitude_m is not None) == -600.0
    assert not any("altitude_from" in d for d in activity.extensions["diagnostics"])


def test_route_altitude_substitution_produces_a_verified_fit(
    tmp_path: Path,
) -> None:  # AC-05, AC-06
    from fit.builder import FITBuilder

    payload = _set_sensor_altitude(make_session(), [10.0, -499.0, -520.0, -548.0] + [5.0] * 6)
    path = write(tmp_path, payload)
    before = path.read_bytes()
    activity = parse_activity(path)
    data, _fit = FITBuilder().build_verified(activity)  # raises when the round-trip differs
    assert data
    assert path.read_bytes() == before


def test_audit_accepts_the_route_altitude_substitution_without_source_loss(
    tmp_path: Path,
) -> None:  # SPEC-009 AC-02 (audit side)
    from polar import PolarImporter
    from services.audit import MigrationAudit
    from services.validation import ActivityValidator

    source = tmp_path / "source"
    source.mkdir()
    write(
        source,
        _set_sensor_altitude(make_session(), [10.0, -499.0, -520.0, -548.0] + [5.0] * 6),
    )
    report = MigrationAudit(PolarImporter(), ActivityValidator(fit_output=True)).run(
        source, tmp_path / "audit"
    )
    row = report["activities"][0]
    assert row["status"] == "converted"
    assert "adapter_altitude_from_route_sensor_below_fit_minimum:2" in row["warnings"]
    assert "source_altitude_loss" not in row["warnings"]
    assert (
        row["domain_counts"]["altitude"] == 3
    )  # the route altitudes; source_counts keeps the discarded sensor count


def test_audit_matches_the_importers_route_filtering_at_the_edge(tmp_path: Path) -> None:
    # a waypoint 0.5 s after the exercise carries an impossible altitude; the importer drops it before deciding,
    # so it must neither block the substitution nor count as lost altitude in the audit
    from polar import PolarImporter
    from services.audit import MigrationAudit
    from services.validation import ActivityValidator

    payload = _set_sensor_altitude(make_session(), [10.0, -499.0, -520.0, -548.0] + [5.0] * 6)
    payload["exercises"][0]["routes"]["route"]["wayPoints"].append(
        {"latitude": 60.1003, "longitude": 24.9003, "altitude": -600.0, "elapsedMillis": 10500}
    )
    source = tmp_path / "source"
    source.mkdir()
    write(source, payload)
    report = MigrationAudit(PolarImporter(), ActivityValidator(fit_output=True)).run(
        source, tmp_path / "audit"
    )
    row = report["activities"][0]
    assert row["status"] == "converted"
    assert "adapter_altitude_from_route_sensor_below_fit_minimum:2" in row["warnings"]
    assert "source_altitude_loss" not in row["warnings"]
    assert row["domain_counts"]["altitude"] == 3
    assert "_route_altitude" not in row["source_counts"]


def test_tcx_conversion_keeps_altitude_below_the_fit_minimum(tmp_path: Path) -> None:
    from polar import PolarImporter
    from services import ConversionService
    from services.validation import ActivityValidator

    payload = _set_sensor_altitude(make_session(), [10.0, -600.0] + [5.0] * 8)
    payload["exercises"][0]["routes"] = {}
    source = tmp_path / "source"
    source.mkdir()
    path = write(source, payload)
    result = ConversionService(PolarImporter(), ActivityValidator()).import_folder(source)
    assert result.activities and path.exists()
    assert (
        min(p.altitude_m for p in result.activities[0].trackpoints if p.altitude_m is not None)
        == -600.0
    )


def test_audit_decides_altitude_substitution_per_exercise(tmp_path: Path) -> None:
    # exercise 1 has an impossible sensor stream (route altitudes used); exercise 2 keeps its plausible
    # sensor stream and ignores its route altitudes: the audit must expect 3 + 10 samples, not 3 + 3
    from polar import PolarImporter
    from services.audit import MigrationAudit
    from services.validation import ActivityValidator

    payload = _set_sensor_altitude(make_session(), [10.0, -499.0, -520.0, -548.0] + [5.0] * 6)
    second = deepcopy(make_session()["exercises"][0])
    second["startTime"] = "2030-06-01T12:01:00"
    second["stopTime"] = "2030-06-01T12:01:10"
    second["routes"]["route"]["startTime"] = "2030-06-01T12:01:00"
    payload["stopTime"] = "2030-06-01T12:01:10"
    payload["exercises"].append(second)
    source = tmp_path / "source"
    source.mkdir()
    write(source, payload)
    report = MigrationAudit(PolarImporter(), ActivityValidator(fit_output=True)).run(
        source, tmp_path / "audit"
    )
    row = report["activities"][0]
    assert row["status"] == "converted"
    assert row["domain_counts"]["altitude"] == 3 + 10
    assert "source_altitude_loss" not in row["warnings"]
    assert row["migration_status"] != "excluded_unresolved"
