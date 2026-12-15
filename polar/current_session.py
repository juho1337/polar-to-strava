"""Adapter for the current Polar Flow user-data training-session export (SPEC-006).

The current export names its fields differently from the legacy "exportVersion 2.x" shape: local
timestamps without an offset plus ``timezoneOffsetMinutes``, millisecond durations, per-second
``samples.samples`` arrays, a nested ``routes`` object and cumulative ``splitTimeMillis`` laps. This
module maps it to the same provider-neutral domain ``Activity`` the legacy importer produces.
Anything that is not carried over is listed in ``extensions["diagnostics"]`` instead of being dropped
silently, and the personal ``physicalInformation`` profile is never copied.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from domain import (
    Activity,
    ActivitySource,
    Cadence,
    Device,
    HeartRate,
    Lap,
    Location,
    Temperature,
    TrackPoint,
    Zone,
)
from domain.models import FIT_MIN_ALTITUDE_M
from polar.training_session import _number, _sport, _time

# Polar sport id -> legacy Polar sport name. Derived from evidence, not documentation: 2,876 sessions of
# a real export were matched by start instant to the legacy migration manifest and every id mapped to
# exactly one legacy name. Ids without evidence are deliberately absent (reported, mapped to OTHER).
SPORT_IDS: Mapping[str, str] = {
    "1": "RUNNING",
    "2": "CYCLING",
    "3": "WALKING",
    "8": "ROWING",
    "12": "TENNIS",
    "15": "STRENGTH_TRAINING",
    "16": "OTHER_OUTDOOR",
    "17": "TREADMILL_RUNNING",
    "18": "INDOOR_CYCLING",
    "20": "CIRCUIT_TRAINING",
    "22": "SNOWBOARDING",
    "27": "TRAIL_RUNNING",
    "32": "GROUP_EXERCISE",
    "33": "YOGA",
    "34": "CROSS_FIT",
    "39": "SOCCER",
    "45": "VOLLEYBALL",
    "66": "STRETCHING",
    "83": "OTHER_INDOOR",
    "94": "VERTICALSPORTS_WALLCLIMBING",
    "117": "INDOOR_ROWING",
    "176": "PADEL",
}

_SAMPLE_FIELDS = {
    "HEART_RATE": "heart_rate",
    "SPEED": "speed_mps",  # Polar publishes speed samples in km/h
    "DISTANCE": "distance_m",
    "ALTITUDE": "altitude_m",
    "TEMPERATURE": "temperature",
    "CADENCE": "cadence",
}
_TOLERANCE_S = 0.02
_EDGE = timedelta(
    seconds=1
)  # boundary rounding: a waypoint this close outside the exercise is edge noise
_MAX_OFFSET_MINUTES = 14 * 60


def is_current_training_session(payload: Mapping[str, Any]) -> bool:
    """Structure-based detection; never looks at the file name."""
    exercises = payload.get("exercises")
    if not isinstance(exercises, list) or not exercises:
        return False
    first = exercises[0]
    if not isinstance(first, Mapping):
        return False
    samples = first.get("samples")
    return (
        "durationMillis" in first
        or "timezoneOffsetMinutes" in first
        or (isinstance(samples, Mapping) and "samples" in samples)
        or isinstance(first.get("identifier"), Mapping)
    )


def _millis(value: Any, label: str) -> float | None:
    number = _number(value, label)
    return None if number is None else number / 1000.0


def _offset(
    exercise: Mapping[str, Any], session: Mapping[str, Any], override: timezone | None
) -> timezone:
    for container in (exercise, session):
        minutes = container.get("timezoneOffsetMinutes")
        if minutes is None:
            continue
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
            raise ValueError("training session requires a valid timezone offset in minutes")
        if override is not None:
            raise ValueError("timezone override conflicts with authoritative source timezone")
        if abs(minutes) > _MAX_OFFSET_MINUTES:
            raise ValueError("training session requires a valid timezone offset in minutes")
        return timezone(timedelta(minutes=minutes))
    if override is not None:
        return override
    raise ValueError("training session requires a valid timezone offset in minutes")


def _stream_value(raw: Any, label: str) -> float | None:
    if raw is None or raw == "NaN":
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{label} sample values must be numbers or NaN")
    if not math.isfinite(raw):
        return None
    return float(raw)


def _sample_slots(
    exercise: Mapping[str, Any], start: datetime, duration_s: float, diagnostics: set[str]
) -> dict[datetime, dict[str, float]]:
    container = exercise.get("samples") or {}
    if not isinstance(container, Mapping):
        raise ValueError("exercise samples must be an object")
    streams = container.get("samples") or []
    if not isinstance(streams, Sequence) or isinstance(streams, (str, bytes)):
        raise ValueError("samples.samples must be an array")
    by_time: dict[datetime, dict[str, float]] = {}
    for stream in streams:
        if not isinstance(stream, Mapping):
            raise ValueError("sample stream must be an object")
        kind = stream.get("type")
        field = _SAMPLE_FIELDS.get(kind) if isinstance(kind, str) else None
        if isinstance(kind, str) and kind.startswith("LEFT_CRANK"):
            continue  # reported once as left_crank_power_not_mapped
        if field is None:
            diagnostics.add(f"unmapped_sample_type:{kind}")
            continue
        interval_ms = _number(stream.get("intervalMillis"), "intervalMillis")
        values = stream.get("values")
        if interval_ms is None or interval_ms <= 0:
            raise ValueError(f"{kind} samples require a positive intervalMillis")
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise ValueError(f"{kind} samples require a values array")
        # the last observation is at index len-1; a stream shorter than its interval grid is still inside
        if max(len(values) - 1, 0) * interval_ms / 1000.0 > duration_s + 1.0 + _TOLERANCE_S:
            raise ValueError("sample timestamp falls outside its exercise")
        for index, raw in enumerate(values):
            value = _stream_value(raw, str(kind))
            if value is None:
                continue
            if field == "speed_mps":
                value /= 3.6
            at = start + timedelta(milliseconds=index * interval_ms)
            by_time.setdefault(at, {})[field] = value
    return by_time


def _route_points(
    exercise: Mapping[str, Any],
    offset: timezone,
    start: datetime,
    end: datetime,
    diagnostics: set[str],
) -> list[tuple[datetime, float, float, float | None]]:
    routes = exercise.get("routes") or {}
    if not isinstance(routes, Mapping):
        raise ValueError("exercise routes must be an object")
    if routes.get("transitionRoute"):
        diagnostics.add("transition_route_not_mapped")
    route = routes.get("route")
    if not route:
        return []
    if not isinstance(route, Mapping):
        raise ValueError("routes.route must be an object")
    route_start = _time(route.get("startTime"), offset, "route startTime")
    waypoints = route.get("wayPoints") or []
    if not isinstance(waypoints, Sequence) or isinstance(waypoints, (str, bytes)):
        raise ValueError("route wayPoints must be an array")
    points: list[tuple[datetime, float, float, float | None]] = []
    undatable = outside = edge = 0
    for item in waypoints:
        if not isinstance(item, Mapping):
            raise ValueError("route waypoint must be an object")
        latitude = _number(item.get("latitude"), "latitude")
        longitude = _number(item.get("longitude"), "longitude")
        if latitude is None or longitude is None:
            raise ValueError("route waypoint requires latitude and longitude")
        elapsed = _millis(item.get("elapsedMillis"), "elapsedMillis")
        if elapsed is None:
            undatable += 1
            continue
        at = route_start + timedelta(seconds=elapsed)
        if at < start or at > end:
            # Never move a recorded instant onto a boundary. A waypoint within one second of the bounds
            # (rounding of the last fix) is dropped and counted separately from real out-of-range points.
            if at < start - _EDGE or at > end + _EDGE:
                outside += 1
            else:
                edge += 1
            continue
        points.append((at, latitude, longitude, _number(item.get("altitude"), "altitude")))
    if undatable:
        diagnostics.add(f"route_waypoints_without_time:{undatable}")
    if outside:
        diagnostics.add(f"route_waypoints_outside_exercise:{outside}")
    if edge:
        diagnostics.add(f"route_waypoints_dropped_within_one_second_of_exercise_bounds:{edge}")
    return points


def _heart_rate_stat(exercise: Mapping[str, Any], key: str) -> int | None:
    container = exercise.get("statistics") or {}
    items = container.get("statistics") if isinstance(container, Mapping) else None
    for item in items or []:
        if isinstance(item, Mapping) and item.get("type") == "HEART_RATE":
            value = _number(item.get(key), f"heart rate {key}")
            return None if value is None else round(value)
    return None


def _zones(exercise: Mapping[str, Any], diagnostics: set[str]) -> dict[str, tuple[Zone, ...]]:
    zones: dict[str, tuple[Zone, ...]] = {}
    for group in exercise.get("zones") or []:
        if not isinstance(group, Mapping):
            continue
        if group.get("type") != "ZONE_TYPE_HEART_RATE":
            diagnostics.add(f"zones_not_mapped:{group.get('type')}")
            continue
        zones["heart_rate"] = tuple(
            Zone(
                lower_bound=_number(item.get("lowerLimit"), "zone lowerLimit"),
                upper_bound=_number(item.get("higherLimit"), "zone higherLimit"),
                duration_s=_millis(item.get("inZone"), "zone inZone"),
            )
            for item in group.get("zones") or []
            if isinstance(item, Mapping)
        )
    return zones


def _lap_bounds(
    exercise: Mapping[str, Any], start: datetime, duration_s: float, diagnostics: set[str]
) -> list[tuple[datetime, datetime, Mapping[str, Any]]]:
    container = exercise.get("laps") or {}
    if not isinstance(container, Mapping):
        raise ValueError("exercise laps must be an object")
    manual = container.get("laps") or []
    auto = container.get("autoLaps") or []
    if not isinstance(manual, list) or not isinstance(auto, list):
        raise ValueError("laps and autoLaps must be arrays")
    if manual and auto:
        diagnostics.add(f"auto_laps_ignored:{len(auto)}")
    raw_laps = manual or auto
    bounds: list[tuple[datetime, datetime, Mapping[str, Any]]] = []
    previous = 0.0
    for raw in raw_laps:
        if not isinstance(raw, Mapping):
            raise ValueError("exercise lap must be an object")
        split = _millis(raw.get("splitTimeMillis"), "lap splitTimeMillis")
        length = _millis(raw.get("durationMillis"), "lap durationMillis")
        if (
            split is None
            or length is None
            or length <= 0
            or split <= previous
            or abs(split - previous - length) > _TOLERANCE_S
        ):
            raise ValueError("lap splitTimeMillis and durationMillis are inconsistent")
        if split > duration_s + _TOLERANCE_S:
            raise ValueError("last lap splitTime exceeds exercise duration")
        # a split within the tolerance beyond the exercise end is clamped: laps must lie inside the activity
        lap_end = start + timedelta(seconds=min(split, duration_s))
        if split > duration_s:
            diagnostics.add("lap_end_clamped_to_exercise_end")
        bounds.append((start + timedelta(seconds=previous), lap_end, raw))
        previous = min(split, duration_s) if split > duration_s else split
    remainder = duration_s - previous
    if bounds and remainder > _TOLERANCE_S:
        diagnostics.add("lap_remainder_added")
        bounds.append(
            (start + timedelta(seconds=previous), start + timedelta(seconds=duration_s), {})
        )
    elif bounds and remainder > 0:
        # a remainder within the tolerance is absorbed by the last lap so that no instant stays uncovered
        diagnostics.add("lap_end_extended_to_exercise_end")
        last_start, _last_end, last_raw = bounds[-1]
        bounds[-1] = (last_start, start + timedelta(seconds=duration_s), last_raw)
    return bounds


def _trackpoints(
    slots: dict[datetime, dict[str, float]],
    route: list[tuple[datetime, float, float, float | None]],
    diagnostics: set[str] | None = None,
) -> list[TrackPoint]:
    # SPEC-009: a sensor altitude stream with impossible values (below what FIT can store) is discarded as a
    # whole when the route has plausible altitudes; the two sources are still never mixed.
    implausible = sum(
        1 for values in slots.values() if values.get("altitude_m", 0.0) < FIT_MIN_ALTITUDE_M
    )
    route_altitudes = [altitude for _, _, _, altitude in route if altitude is not None]
    if implausible and route_altitudes and min(route_altitudes) >= FIT_MIN_ALTITUDE_M:
        slots = {
            at: {k: v for k, v in values.items() if k != "altitude_m"}
            for at, values in slots.items()
        }
        if diagnostics is not None:
            diagnostics.add(f"altitude_from_route_sensor_below_fit_minimum:{implausible}")
    has_sensor_altitude = any("altitude_m" in values for values in slots.values())
    # keyed by (instant, ordinal): the first observation at an instant joins the sensor slot, further route
    # waypoints at the very same instant stay separate observations instead of overwriting each other
    merged: dict[tuple[datetime, int], dict[str, float]] = {
        (at, 0): dict(values) for at, values in slots.items()
    }
    for at, latitude, longitude, altitude in route:
        ordinal = 0
        while "latitude" in merged.get((at, ordinal), {}):
            ordinal += 1
        values = merged.setdefault((at, ordinal), {})
        values["latitude"] = latitude
        values["longitude"] = longitude
        if altitude is not None and not has_sensor_altitude:
            values["altitude_m"] = altitude
    points: list[TrackPoint] = []
    for (at, _ordinal), values in sorted(merged.items(), key=lambda item: item[0]):
        points.append(
            TrackPoint(
                timestamp=at,
                location=(
                    Location(latitude=values["latitude"], longitude=values["longitude"])
                    if "latitude" in values
                    else None
                ),
                altitude_m=values.get("altitude_m"),
                distance_m=values.get("distance_m"),
                speed_mps=values.get("speed_mps"),
                heart_rate=(
                    HeartRate(bpm=round(values["heart_rate"])) if "heart_rate" in values else None
                ),
                cadence=Cadence(rpm=values["cadence"]) if "cadence" in values else None,
                temperature=(
                    Temperature(celsius=values["temperature"]) if "temperature" in values else None
                ),
            )
        )
    return points


def parse_current_training_session(
    payload: Mapping[str, Any], path: Path, timezone_override: timezone | None = None
) -> Activity:
    """Map one current-format training session into a provider-neutral Activity."""
    raw_exercises = payload.get("exercises")
    if not isinstance(raw_exercises, list) or not raw_exercises:
        raise ValueError("training session requires a nonempty exercises array")
    if not all(isinstance(exercise, Mapping) for exercise in raw_exercises):
        raise ValueError("each exercise must be an object")
    exercises: list[Mapping[str, Any]] = raw_exercises
    for label in ("startTime", "stopTime"):
        raw = payload.get(label)
        if timezone_override is not None and isinstance(raw, str):
            if datetime.fromisoformat(raw.replace("Z", "+00:00")).tzinfo is not None:
                raise ValueError("timezone override conflicts with authoritative source timestamp")
    session_offset = _offset(exercises[0], payload, timezone_override)
    started_at = _time(payload.get("startTime"), session_offset, "session startTime")
    stopped_at = _time(payload.get("stopTime"), session_offset, "session stopTime")

    diagnostics: set[str] = set()
    all_points: list[TrackPoint] = []
    lap_bounds: list[tuple[datetime, datetime, Mapping[str, Any]]] = []
    exercise_distances: list[float | None] = []
    pauses = 0
    effective_ends: list[datetime] = []
    lapless: list[tuple[datetime, datetime]] = []
    for exercise in exercises:
        offset = _offset(exercise, payload, timezone_override)
        start = _time(exercise.get("startTime"), offset, "exercise startTime")
        end = _time(exercise.get("stopTime"), offset, "exercise stopTime")
        if start < started_at or end > stopped_at:
            raise ValueError("exercise times must be within session startTime and stopTime")
        # stopTime is truncated to whole seconds while durationMillis is exact, so the two agree within
        # one second. The exact duration defines the exercise end; a larger disagreement is an error.
        span_s = (end - start).total_seconds()
        duration_s = _millis(exercise.get("durationMillis"), "exercise durationMillis")
        if duration_s is None:
            duration_s = span_s
        elif abs(duration_s - span_s) > 1.0:
            raise ValueError("exercise durationMillis disagrees with startTime and stopTime")
        end = start + timedelta(seconds=duration_s)
        effective_ends.append(end)
        slots = _sample_slots(exercise, start, duration_s, diagnostics)
        route = _route_points(exercise, offset, start, end, diagnostics)
        exercise_points = _trackpoints(slots, route, diagnostics)
        all_points.extend(exercise_points)
        distance = _number(exercise.get("distanceMeters"), "exercise distanceMeters")
        if distance is None:
            recorded = [p.distance_m for p in exercise_points if p.distance_m is not None]
            distance = max(recorded) if recorded else None
        exercise_distances.append(distance)
        exercise_laps = _lap_bounds(exercise, start, duration_s, diagnostics)
        if exercise_laps:
            lap_bounds.extend(exercise_laps)
        else:
            lapless.append((start, end))
        pauses += len(exercise.get("pauseTimes") or [])
        if any(
            isinstance(stream, Mapping) and str(stream.get("type", "")).startswith("LEFT_CRANK")
            for stream in (exercise.get("samples") or {}).get("samples", [])
        ):
            diagnostics.add("left_crank_power_not_mapped")
    if pauses:
        diagnostics.add(f"pause_times_not_applied:{pauses}")

    stopped_at = max([stopped_at, *effective_ends])
    points = tuple(sorted(all_points, key=lambda point: point.timestamp))
    if lap_bounds and lapless:
        # optional laps in one exercise must not make another exercise unimportable: cover it structurally
        diagnostics.add(f"lap_added_for_exercise_without_laps:{len(lapless)}")
        lap_bounds.extend((lap_start, lap_end, {}) for lap_start, lap_end in lapless)
    if lap_bounds:
        lap_bounds.sort(key=lambda item: item[0])
        lap_starts = {item[0] for item in lap_bounds}
        laps_list: list[Lap] = []
        assigned: list[list[TrackPoint]] = []
        for index, (lap_start, lap_end, _raw) in enumerate(lap_bounds, 1):
            last = index == len(lap_bounds)
            assigned.append(
                [
                    p
                    for p in points
                    if lap_start <= p.timestamp < lap_end
                    or (p.timestamp == lap_end and (last or p.timestamp not in lap_starts))
                ]
            )
        for index, ((lap_start, lap_end, raw), members) in enumerate(
            zip(lap_bounds, assigned, strict=True), 1
        ):
            laps_list.append(
                Lap(
                    index=index,
                    started_at=lap_start,
                    ended_at=lap_end,
                    distance_m=_number(raw.get("distanceMeters"), "lap distanceMeters"),
                    ascent_m=_number(raw.get("ascentMeters"), "lap ascentMeters"),
                    descent_m=_number(raw.get("descentMeters"), "lap descentMeters"),
                    trackpoints=tuple(members),
                )
            )
        if sum(len(lap.trackpoints) for lap in laps_list) != len(points):
            raise ValueError("sample timestamp falls outside all explicit laps")
        laps = tuple(laps_list)
    else:
        laps = (
            (Lap(index=1, started_at=started_at, ended_at=stopped_at, trackpoints=points),)
            if points
            else ()
        )

    sport_id = (
        (payload.get("sport") or {}).get("id")
        if isinstance(payload.get("sport"), Mapping)
        else None
    )
    sport_name = SPORT_IDS.get(str(sport_id)) if sport_id is not None else None
    if sport_name is None:
        diagnostics.add(f"unmapped_sport_id:{sport_id}")
    distance = _number(payload.get("distanceMeters"), "session distanceMeters")
    if distance is None and all(value is not None for value in exercise_distances):
        distance = sum(value for value in exercise_distances if value is not None)
    calories = _number(payload.get("calories"), "session calories")
    avg_hr = _number(payload.get("hrAvg"), "hrAvg")
    max_hr = _number(payload.get("hrMax"), "hrMax")
    # Exercise statistics describe one exercise. For a single exercise they are the activity's; for several, the
    # maximum is the largest exercise maximum and the average is left unknown (never a guess from one exercise).
    if len(exercises) == 1:
        if avg_hr is None:
            avg_hr = _heart_rate_stat(exercises[0], "avg")
        if max_hr is None:
            max_hr = _heart_rate_stat(exercises[0], "max")
    elif max_hr is None:
        maxima = [_heart_rate_stat(exercise, "max") for exercise in exercises]
        if all(value is not None for value in maxima):
            max_hr = max(value for value in maxima if value is not None)
    device_id = payload.get("deviceId")
    model = (
        (payload.get("product") or {}).get("modelName")
        if isinstance(payload.get("product"), Mapping)
        else None
    )
    ascent = (
        _number(exercises[0].get("ascentMeters"), "ascentMeters") if len(exercises) == 1 else None
    )
    descent = (
        _number(exercises[0].get("descentMeters"), "descentMeters") if len(exercises) == 1 else None
    )
    return Activity(
        id=path.stem,
        source=ActivitySource.POLAR_FLOW,
        sport=_sport(sport_name),
        started_at=started_at,
        ended_at=stopped_at,
        name=payload.get("name") or None,
        description=payload.get("note") or None,
        distance_m=distance,
        calories=round(calories) if calories is not None else None,
        recorded_duration_s=_millis(payload.get("durationMillis"), "session durationMillis"),
        average_heart_rate_bpm=None if avg_hr is None else round(avg_hr),
        maximum_heart_rate_bpm=None if max_hr is None else round(max_hr),
        ascent_m=ascent,
        descent_m=descent,
        device=(
            Device(manufacturer="Polar", model=model or None, serial_number=str(device_id))
            if device_id
            else (Device(manufacturer="Polar", model=model) if model else None)
        ),
        laps=laps,
        zones=_zones(exercises[0], diagnostics) if len(exercises) == 1 else {},
        extensions={
            "source_format": "polar_current_training_session",
            "polar_sport_id": None if sport_id is None else str(sport_id),
            "session_timezone_offset_minutes": payload.get("timezoneOffsetMinutes"),
            "diagnostics": tuple(sorted(diagnostics)),
            "polar_metadata": {
                key: payload[key]
                for key in ("trainingLoad", "trainingBenefit", "feeling", "recoveryTimeMillis")
                if key in payload
            },
        },
    )
