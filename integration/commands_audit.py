"""Audit, audit preview and the timezone correction workflow."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError as PydanticValidationError

from core.atomic import atomic_write_text
from integration.commands_migration import load_audit_rows, state_path
from integration.context import Context
from integration.contract import EngineError
from integration.lock import WorkspaceLock
from integration.requests import (
    AuditRequest,
    TimezoneApplyRequest,
    TimezoneChoice,
    TimezoneListRequest,
    TimezonePreviewRequest,
    TimezoneRevertRequest,
)
from integration.snapshots import audit_activity_dict, audit_progress_dict, audit_summary_dict
from polar import PolarImporter
from services.audit import MigrationAudit
from services.migration import (
    ActivityOverride,
    classify,
    load_migration_config,
    source_sha256,
    stable_activity_id,
)
from services.service_models import AuditPhase, AuditProgress
from services.validation import ActivityValidator
from strava.models import MigrationManifest

PROGRESS_INTERVAL_S = 0.25


class _AuditEvents:
    """Translates service callbacks into throttled contract events."""

    def __init__(self, context: Context) -> None:
        self.emit = context.emit
        self.started = time.monotonic()
        self.processing_started: float | None = None
        self.last_phase: AuditPhase | None = None
        self._last = 0.0

    def __call__(self, event: AuditProgress) -> None:
        now = time.monotonic()
        if event.phase is not self.last_phase:
            self.last_phase = event.phase
            self.emit.event("audit.phase", phase=event.phase.value, total=event.total)
        if event.phase is AuditPhase.PROCESSING_ACTIVITIES and self.processing_started is None:
            self.processing_started = now
        finished = event.completed >= event.total and event.total > 0
        if event.phase is AuditPhase.DISCOVERY_STARTED or (
            not finished and now - self._last < PROGRESS_INTERVAL_S and event.completed
        ):
            return
        self._last = now
        processing = now - self.processing_started if self.processing_started is not None else 0.0
        self.emit.event(
            "audit.progress", **audit_progress_dict(event, now - self.started, processing)
        )


def _audit_under_lock(
    context: Context,
    *,
    source: Path,
    workspace: Path,
    config: Path | None,
    overwrite: bool = False,
    incremental: bool = False,
    workers: int | None = None,
) -> dict[str, Any]:
    """Run the audit. The caller must already hold the workspace lock."""
    return MigrationAudit(PolarImporter(), ActivityValidator(fit_output=True)).run(
        source,
        workspace,
        overwrite,
        config,
        _AuditEvents(context),
        workers=workers,
        incremental=incremental,
        should_cancel=context.cancel.is_set,
    )


def _emit_activities(context: Context, report: dict[str, Any]) -> None:
    for row in report["activities"]:
        context.emit.event("audit.activity", **audit_activity_dict(row))


def run_audit(
    context: Context,
    *,
    source: Path,
    workspace: Path,
    config: Path | None,
    overwrite: bool = False,
    incremental: bool = False,
    workers: int | None = None,
) -> dict[str, Any]:
    with WorkspaceLock(workspace, "audit"):
        report = _audit_under_lock(
            context,
            source=source,
            workspace=workspace,
            config=config,
            overwrite=overwrite,
            incremental=incremental,
            workers=workers,
        )
    _emit_activities(context, report)
    return report


def audit(request: AuditRequest, context: Context) -> dict[str, Any]:
    report = run_audit(
        context,
        source=request.source,
        workspace=request.workspace,
        config=request.config,
        overwrite=request.overwrite,
        incremental=request.incremental,
        workers=request.workers,
    )
    return audit_summary_dict(
        report, str(request.workspace), str(request.workspace / "migration-audit.md")
    )


def audit_dry_run(request: AuditRequest, context: Context) -> dict[str, Any]:
    """Discovery plus a parse/validation preview. No FIT is built or verified; nothing is written."""
    from core.errors import AuditCancelledError, ConfigurationError

    importer, validator = PolarImporter(), ActivityValidator(fit_output=True)
    context.emit.event("audit.phase", phase="discovery_started", total=0)
    paths = tuple(importer.scan(request.source))
    context.emit.event("audit.phase", phase="discovery_completed", total=len(paths))
    configuration = load_migration_config(request.config)
    counts: dict[str, int] = {}
    started = time.monotonic()
    for index, path in enumerate(paths, 1):
        if context.cancel.is_set():
            raise AuditCancelledError("audit cancelled")
        identifier = stable_activity_id(source_sha256(path))
        override = configuration.activity_overrides.get(identifier)
        status, reason = "would_convert", None
        try:
            activity = importer.import_activity(
                path, override.as_timezone() if override is not None else None
            )
            validation = validator.validate(activity)
            if not validation.is_valid:
                reason = "; ".join(issue.message for issue in validation.issues)
                status = classify({"warnings": [], "error": reason, "fit_valid": False}).value
        except ConfigurationError:
            raise
        except Exception as error:  # parse failures are findings, not command failures
            reason = str(error)
            status = classify({"warnings": [], "error": reason, "fit_valid": False}).value
        counts[status] = counts.get(status, 0) + 1
        context.emit.event(
            "audit.activity",
            stable_activity_id=identifier,
            source=path.relative_to(request.source).as_posix(),
            preview=True,
            preview_status=status,
            reason=reason,
        )
        if index == len(paths) or index % 25 == 0:
            context.emit.event(
                "audit.progress",
                completed=index,
                total=len(paths),
                percent=100 * index / len(paths),
                elapsed_s=time.monotonic() - started,
            )
    return {
        "discovered": len(paths),
        "preview_status_counts": dict(sorted(counts.items())),
        "fit_generation": "not_performed",
        "notice": "preview_only_no_fit_was_built_or_verified",
    }


# --- timezone workflow -------------------------------------------------------------------

REASON_NO_OFFSET = "no_timezone_offset"


def _config_path(workspace: Path, config: Path | None) -> Path:
    return config if config is not None else workspace / "migration-config.json"


def _local_start(manifest_start: str | None) -> tuple[datetime | None, bool]:
    """Naive local start and whether the source timestamp itself carries a zone."""
    if not manifest_start:
        return None, False
    try:
        parsed = datetime.fromisoformat(manifest_start.replace("Z", "+00:00"))
    except ValueError:
        return None, False
    if parsed.tzinfo is not None:
        return parsed.replace(tzinfo=None), True
    return parsed, False


def _unresolved(workspace: Path) -> list[dict[str, Any]]:
    manifest, _ = MigrationManifest.load(workspace)
    rows = load_audit_rows(workspace)
    items: list[dict[str, Any]] = []
    for activity in manifest.activities:
        if activity.migration.status != "requires_configuration":
            continue
        row = rows.get(activity.stable_activity_id, {})
        local, has_zone = _local_start(activity.source.local_start)
        items.append(
            {
                "stable_activity_id": activity.stable_activity_id,
                "source": activity.source.relative_path,
                "date": local.date().isoformat() if local else None,
                "local_start": activity.source.local_start,
                "sport": activity.sport.polar,
                "original_timezone": {
                    "source_offset_minutes": row.get("source_timezone_offset_minutes"),
                    "timestamp_has_zone": has_zone,
                },
                "reason_code": REASON_NO_OFFSET,
                "reason": activity.migration.reason,
            }
        )
    return items


def timezone_list(request: TimezoneListRequest, context: Context) -> dict[str, Any]:
    overrides = load_migration_config(
        _config_path(request.workspace, request.config)
        if _config_path(request.workspace, request.config).exists()
        else None
    ).activity_overrides
    items = []
    for item in _unresolved(request.workspace):
        if request.sport and request.sport != item["sport"]:
            continue
        if request.reason and request.reason.lower() not in (
            f"{item['reason_code']} {item['reason'] or ''}".lower()
        ):
            continue
        day = date.fromisoformat(item["date"]) if item["date"] else None
        if request.from_date and (day is None or day < request.from_date):
            continue
        if request.to_date and (day is None or day > request.to_date):
            continue
        override = overrides.get(item["stable_activity_id"])
        item["configured_offset"] = override.timezone_offset if override else None
        items.append(item)
    return {"total": len(items), "activities": items}


def _offset_text(delta: timedelta) -> str | None:
    if delta.total_seconds() % 60:
        return None
    minutes = int(delta.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _iana_offset(local: datetime, zone: str) -> tuple[str | None, dict[str, Any] | None]:
    try:
        tz = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None, {
            "code": "unknown_timezone",
            "message": f"Time zone '{zone}' is unknown or the time zone database is unavailable.",
        }
    first = local.replace(tzinfo=tz, fold=0)
    second = local.replace(tzinfo=tz, fold=1)
    if first.utcoffset() != second.utcoffset():
        roundtrip = first.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
        code = "nonexistent_local_time" if roundtrip != local else "ambiguous_local_time"
        # SPEC-010: the offsets this wall-clock time can mean in the zone (both sides of the clock
        # change), computed here so a host never needs its own time zone database.
        offsets = sorted({first.utcoffset() or timedelta(0), second.utcoffset() or timedelta(0)})
        candidates = [text for text in map(_offset_text, offsets) if text is not None]
        return None, {
            "code": code,
            "message": "The local time is ambiguous or does not exist in this zone on that date "
            "(daylight-saving change); choose the offset explicitly.",
            "candidate_offsets": candidates,
        }
    offset = first.utcoffset()
    assert offset is not None
    text = _offset_text(offset)
    if text is None:
        return None, {
            "code": "unsupported_offset_precision",
            "message": "The zone's historical offset has seconds; choose a whole-minute offset.",
        }
    return text, None


def _preview_one(
    choice: TimezoneChoice, default_zone: str | None, unresolved: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    result: dict[str, Any] = {
        "stable_activity_id": choice.stable_activity_id,
        "ok": False,
        "offset": None,
        "offset_source": None,
        "iana_zone": None,
        "resulting_utc": None,
        "local_start": None,
        "errors": errors,
        "warnings": warnings,
    }
    item = unresolved.get(choice.stable_activity_id)
    if item is None:
        errors.append(
            {
                "code": "not_unresolved",
                "message": "The activity is unknown or does not require timezone configuration.",
            }
        )
        return result
    result["local_start"] = item["local_start"]
    local, has_zone = _local_start(item["local_start"])
    original = item["original_timezone"]
    if has_zone or original["source_offset_minutes"] is not None:
        errors.append(
            {
                "code": "authoritative_timezone",
                "message": "The source carries authoritative timezone data; it cannot be overridden.",
            }
        )
        return result
    if local is None:
        errors.append(
            {"code": "no_local_start", "message": "The activity has no usable local start."}
        )
        return result
    offset = choice.offset
    zone = choice.iana_zone or (default_zone if offset is None else None)
    if offset is not None:
        result["offset_source"] = "explicit"
    elif zone is not None:
        offset, problem = _iana_offset(local, zone)
        result["offset_source"], result["iana_zone"] = "iana", zone
        if problem:
            errors.append(problem)
            return result
        warnings.append(
            {
                "code": "suggestion_requires_confirmation",
                "message": f"Offset suggested from the chosen zone {zone} on the activity date.",
            }
        )
    else:
        errors.append({"code": "no_offset", "message": "Provide an offset or an IANA zone."})
        return result
    try:
        override = ActivityOverride(timezone_offset=offset)
    except PydanticValidationError as error:
        errors.append(
            {
                "code": "invalid_offset",
                "message": error.errors()[0]["msg"].removeprefix("Value error, "),
            }
        )
        return result
    tzinfo = override.as_timezone()
    assert isinstance(tzinfo, timezone)
    result["offset"] = offset
    result["resulting_utc"] = (
        local.replace(tzinfo=tzinfo).astimezone(UTC).isoformat().replace("+00:00", "Z")
    )
    result["ok"] = True
    return result


def _preview(request: TimezonePreviewRequest) -> list[dict[str, Any]]:
    unresolved = {item["stable_activity_id"]: item for item in _unresolved(request.workspace)}
    return [_preview_one(choice, request.iana_zone, unresolved) for choice in request.choices]


def timezone_preview(request: TimezonePreviewRequest, context: Context) -> dict[str, Any]:
    items = _preview(request)
    return {
        "items": items,
        "valid": sum(item["ok"] for item in items),
        "invalid": sum(not item["ok"] for item in items),
    }


def timezone_apply(request: TimezoneApplyRequest, context: Context) -> dict[str, Any]:
    if not request.confirm:
        raise EngineError(
            "confirmation_required",
            "Timezone corrections are applied only after explicit confirmation.",
            field="confirm",
        )
    items = _preview(request)
    if not all(item["ok"] for item in items):
        raise EngineError(
            "validation_failed",
            "Some corrections are invalid; nothing was changed.",
            field="choices",
            details={"items": [item for item in items if not item["ok"]]},
        )
    path = _config_path(request.workspace, request.config)
    with WorkspaceLock(request.workspace, "timezone.apply"):
        # Preflight against the selected source before touching the config: an edited or removed
        # activity, or a different source directory, must leave the previous config in place.
        available = {
            stable_activity_id(source_sha256(p)) for p in PolarImporter().scan(request.source)
        }
        missing = [
            i["stable_activity_id"] for i in items if i["stable_activity_id"] not in available
        ]
        if missing:
            raise EngineError(
                "source_mismatch",
                "The selected source no longer contains these activities as audited; nothing was changed.",
                field="source",
                details={"activity_ids": missing},
            )
        existing = load_migration_config(path if path.exists() else None)
        overrides = {
            key: {"timezone_offset": value.timezone_offset}
            for key, value in existing.activity_overrides.items()
        }
        for item in items:
            overrides[item["stable_activity_id"]] = {"timezone_offset": item["offset"]}
        document = {
            "config_version": existing.config_version,
            "activity_overrides": overrides,
            "review_requirements": existing.review_requirements,
        }
        atomic_write_text(path, json.dumps(document, indent=2))
        load_migration_config(path)  # the written file must round-trip through the engine's schema
        # Same lock as the config write: no other writer can replace the confirmed offsets
        # between publishing them and auditing with them.
        report = _audit_under_lock(
            context,
            source=request.source,
            workspace=request.workspace,
            config=path,
            incremental=request.incremental,
            workers=request.workers,
        )
    _emit_activities(context, report)
    rows = {row["stable_activity_id"]: row for row in report["activities"]}
    return {
        "applied": len(items),
        "config_path": str(path),
        "activities": [
            {
                "stable_activity_id": item["stable_activity_id"],
                "offset": item["offset"],
                "resulting_utc": item["resulting_utc"],
                "status_before": "requires_configuration",
                "status_after": rows.get(item["stable_activity_id"], {}).get("migration_status"),
                "reason_after": rows.get(item["stable_activity_id"], {}).get("migration_reason"),
            }
            for item in items
        ],
        "audit": audit_summary_dict(
            report, str(request.workspace), str(request.workspace / "migration-audit.md")
        ),
        "notice": "no_upload_was_started_or_retried",
    }


def _legacy_row_is_fresh(row: sqlite3.Row) -> bool:
    """True only for a schema-1 row that provably never reached Strava (same rule as the migration)."""
    count = row["attempt_count"]
    if type(count) is not int or count != 0:
        return False
    if any(
        row[key] is not None
        for key in (
            "strava_upload_id",
            "strava_activity_id",
            "last_http_status",
            "first_attempt_at",
            "latest_attempt_at",
            "completed_at",
        )
    ):
        return False
    category = row["last_error_category"]
    if row["status"] == "pending":
        return not category and not row["last_error_message"]
    return row["status"] == "local_file_changed" and category in {
        "missing_fit",
        "fit_hash_mismatch",
    }


def _submitted_ids(workspace: Path) -> set[str]:
    """Activities with any submission history, read without touching the recovery database.

    Opened read-only and never through ``UploadStateStore`` (its constructor may migrate the schema,
    which SPEC-007 forbids here). Both the current and the legacy schema are understood; anything
    unreadable refuses the request instead of guessing.
    """
    path = state_path(workspace)
    if not path.exists():
        return set()
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise EngineError(
            "state_unreadable", "The upload history could not be read.", field="workspace"
        ) from error
    try:
        db.execute("PRAGMA query_only=ON")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        found: set[str] = set()
        if "submission_attempts" in tables:
            found |= {
                r[0] for r in db.execute("SELECT stable_activity_id FROM submission_attempts")
            }
            found |= {
                r[0]
                for r in db.execute(
                    "SELECT stable_activity_id FROM recovery_activities WHERE legacy_attempt_count>0"
                )
            }
        if "uploads" in tables:  # schema 1: mirror state_migration's conservative "fresh" rule
            db.row_factory = sqlite3.Row
            for row in db.execute("SELECT * FROM uploads"):
                if not _legacy_row_is_fresh(row):
                    found.add(str(row["stable_activity_id"]))
            db.row_factory = None
        if not tables & {"submission_attempts", "uploads"}:
            raise EngineError(
                "state_unreadable", "The upload history has an unknown layout.", field="workspace"
            )
        return found
    except sqlite3.Error as error:
        raise EngineError(
            "state_unreadable", "The upload history could not be read.", field="workspace"
        ) from error
    finally:
        db.close()


def timezone_revert(request: TimezoneRevertRequest, context: Context) -> dict[str, Any]:
    """SPEC-007: undo manual timezone overrides; refuses anything with upload history."""
    if not request.confirm:
        raise EngineError(
            "confirmation_required",
            "Reverting timezone corrections requires explicit confirmation.",
            field="confirm",
        )
    ids = list(dict.fromkeys(request.activity_ids))
    path = _config_path(request.workspace, request.config)
    with WorkspaceLock(request.workspace, "timezone.revert"):
        existing = load_migration_config(path if path.exists() else None)
        submitted = _submitted_ids(request.workspace)
        available = {
            stable_activity_id(source_sha256(p)) for p in PolarImporter().scan(request.source)
        }
        errors: list[dict[str, Any]] = []
        for identifier in ids:
            code = message = None
            if identifier not in existing.activity_overrides:
                code, message = "no_override", "The activity has no manual timezone correction."
            elif identifier in submitted:
                code, message = (
                    "upload_exists",
                    "The activity has upload history; its timezone correction cannot be reverted.",
                )
            elif identifier not in available:
                code, message = (
                    "source_mismatch",
                    "The selected source no longer contains this activity as audited.",
                )
            if code is not None:
                errors.append(
                    {
                        "stable_activity_id": identifier,
                        "ok": False,
                        "errors": [{"code": code, "message": message}],
                    }
                )
        if errors:
            raise EngineError(
                "validation_failed",
                "Some activities cannot be reverted; nothing was changed.",
                field="activity_ids",
                details={"items": errors},
            )
        manifest, _ = MigrationManifest.load(request.workspace)
        status_before = {a.stable_activity_id: a.migration.status for a in manifest.activities}
        fit_paths = {
            a.stable_activity_id: a.fit.relative_path
            for a in manifest.activities
            if a.stable_activity_id in ids and a.fit.relative_path
        }
        remaining = {
            key: {"timezone_offset": value.timezone_offset}
            for key, value in existing.activity_overrides.items()
            if key not in ids
        }
        document = {
            "config_version": existing.config_version,
            "activity_overrides": remaining,
            "review_requirements": existing.review_requirements,
        }
        atomic_write_text(path, json.dumps(document, indent=2))
        load_migration_config(path)  # the written file must round-trip through the engine's schema
        warnings = _delete_stale_fits(request.workspace, fit_paths)
        report = _audit_under_lock(
            context,
            source=request.source,
            workspace=request.workspace,
            config=path,
            incremental=request.incremental,
            workers=request.workers,
        )
    _emit_activities(context, report)
    rows = {row["stable_activity_id"]: row for row in report["activities"]}
    return {
        "reverted": len(ids),
        "config_path": str(path),
        "activities": [
            {
                "stable_activity_id": identifier,
                "status_before": status_before.get(identifier),
                "status_after": rows.get(identifier, {}).get("migration_status"),
                "reason_after": rows.get(identifier, {}).get("migration_reason"),
            }
            for identifier in ids
        ],
        "warnings": warnings,
        "audit": audit_summary_dict(
            report, str(request.workspace), str(request.workspace / "migration-audit.md")
        ),
        "notice": "no_upload_was_started_or_retried",
    }


def _delete_stale_fits(workspace: Path, relative_paths: Mapping[str, str | None]) -> list[str]:
    """Delete generated FITs of reverted activities; never anything outside ``<workspace>/fits``."""
    root = (workspace / "fits").resolve()
    warnings: list[str] = []
    # A symlinked fits folder would turn an outside directory into the trusted root: delete nothing then.
    if root.parent != workspace.resolve():
        return [
            f"fit_folder_outside_workspace_ignored:{identifier}" for identifier in relative_paths
        ]
    for identifier, relative in relative_paths.items():
        if not relative:
            continue
        target = (workspace / relative).resolve()
        if root not in target.parents or target.suffix.lower() != ".fit":
            warnings.append(f"fit_outside_workspace_ignored:{identifier}")
            continue
        try:
            target.unlink(missing_ok=True)
        except OSError:
            warnings.append(f"fit_delete_failed:{identifier}")
    return warnings
