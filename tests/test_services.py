from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from domain import Activity, ActivitySource, Sport
from services import ActivityValidator, ConversionService, ValidationSeverity


class StubImporter:
    def __init__(self, paths: tuple[Path, ...], activity: Activity) -> None:
        self._paths = paths
        self._activity = activity

    def scan(self, directory: Path) -> Iterable[Path]:
        return iter(self._paths)

    def import_activity(self, path: Path) -> Activity:
        return self._activity


def activity() -> Activity:
    now = datetime(2025, 1, 1, tzinfo=UTC)
    return Activity(
        id="test",
        source=ActivitySource.MANUAL,
        sport=Sport.WALKING,
        started_at=now,
        ended_at=now,
    )


def test_conversion_service_uses_importer_port_and_returns_domain_objects(tmp_path: Path) -> None:
    source = tmp_path / "activity-1.json"
    service = ConversionService(StubImporter((source,), activity()), ActivityValidator())

    result = service.import_folder(tmp_path)

    assert result.scanned_paths == (source,)
    assert result.activities[0].id == "test"
    assert result.issues[0].severity is ValidationSeverity.WARNING


def test_validator_returns_issue_instead_of_throwing_for_broken_runtime_object() -> None:
    result = ActivityValidator().validate(object())  # type: ignore[arg-type]
    assert not result.is_valid
    assert result.issues[0].code == "validation.unexpected_error"


def test_altitude_below_the_fit_minimum_is_a_clear_validation_error() -> None:
    from domain import Lap, TrackPoint

    now = datetime(2025, 1, 1, tzinfo=UTC)

    def with_altitudes(*values: float) -> Activity:
        points = tuple(TrackPoint(timestamp=now, altitude_m=v) for v in values)
        return activity().model_copy(
            update={"laps": (Lap(index=1, started_at=now, ended_at=now, trackpoints=points),)}
        )

    bad = ActivityValidator(fit_output=True).validate(with_altitudes(10.0, -499.9, -501.8, -548.0))
    assert not bad.is_valid
    issue = next(i for i in bad.issues if i.code == "track.altitude_below_fit_minimum")
    assert "2 altitude samples" in issue.message and "-548" in issue.message
    assert issue.severity is ValidationSeverity.ERROR
    assert (
        ActivityValidator(fit_output=True)
        .validate(with_altitudes(10.0, -500.0, -499.9, 2843.0))
        .is_valid
    )
    # a TCX conversion keeps the recorded values: no FIT-only rule applies
    assert ActivityValidator().validate(with_altitudes(10.0, -548.0)).is_valid
