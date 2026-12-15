"""SPEC-008: explicit activity-id list selector for upload.dry_run / upload.run (offline)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError as PydanticError

from core.errors import ValidationError
from integration.requests import Selector
from strava.recovery import Action
from strava.state import UploadStateStore
from strava.uploader import Uploader
from tests.test_integration_engine import call, results
from tests.test_strava_uploader import multi_workspace


def test_selector_requires_exactly_one_and_validates_the_list() -> None:  # AC-01
    assert Selector(activity_ids=["a", "b"]).activity_ids == ["a", "b"]
    bad_requests: list[dict[str, Any]] = [
        {"activity_ids": ["a"], "limit": 1},
        {"activity_ids": ["a"], "activity_id": "a"},
        {"activity_ids": ["a"], "all": True},
        {"activity_ids": []},
        {"activity_ids": [""]},
        {"activity_ids": ["x" * 129]},
        {"activity_ids": [f"id{i}" for i in range(5001)]},
        {},
    ]
    for bad in bad_requests:
        with pytest.raises(PydanticError):
            Selector(**bad)
    assert Selector(activity_ids=[f"id{i}" for i in range(5000)]).activity_ids is not None


def test_only_listed_records_are_selected_in_manifest_order_and_duplicates_collapse(
    tmp_path: Path,
) -> None:  # AC-02, AC-04
    root, ids = multi_workspace(tmp_path, 5)
    with UploadStateStore(root / "migration-state.sqlite3") as store:
        uploader = Uploader(root, store)
        everything = [a.stable_activity_id for a in uploader.select(limit=5)]
        assert everything == ids
        chosen = [ids[3], ids[1], ids[3]]  # reversed order and a duplicate
        selected = uploader.select(activity_ids=chosen)
        assert [a.stable_activity_id for a in selected] == [ids[1], ids[3]]
        assert all(a.kind == Action.SUBMIT for a in selected)
        assert [a.stable_activity_id for a in uploader.select(activity_ids=[ids[3], ids[1]])] == [
            ids[1],
            ids[3],
        ]


def test_any_unknown_id_refuses_the_whole_request_without_touching_state(
    tmp_path: Path,
) -> None:  # AC-03
    root, ids = multi_workspace(tmp_path, 3)
    with UploadStateStore(root / "migration-state.sqlite3") as store:
        uploader = Uploader(root, store)
        with pytest.raises(ValidationError, match="sha256:nope"):
            uploader.select(activity_ids=[ids[0], "sha256:nope"])
        assert all(store.load(i).attempts == () for i in ids)


def test_date_filter_intersects_with_the_list(tmp_path: Path) -> None:  # AC-05
    from datetime import date

    root, ids = multi_workspace(tmp_path, 3)
    with UploadStateStore(root / "migration-state.sqlite3") as store:
        uploader = Uploader(root, store)
        all_listed = uploader.select(activity_ids=ids)
        assert len(all_listed) == 3
        assert uploader.select(activity_ids=ids, from_date=date(2999, 1, 1)) == []


def test_engine_dry_run_with_a_list_previews_only_the_listed_activities(tmp_path: Path) -> None:
    root, ids = multi_workspace(tmp_path, 4)
    code, lines, _ = call(
        "upload.dry_run", {"workspace": str(root), "selector": {"activity_ids": [ids[2]]}}
    )
    summary = results(lines)["summary"]
    assert code == 0
    assert [a["stable_activity_id"] for a in summary["actions"]] == [ids[2]]
    code, lines, _ = call(
        "upload.dry_run", {"workspace": str(root), "selector": {"activity_ids": [ids[2], "zzz"]}}
    )
    assert code != 0 and results(lines)["type"] == "error"
    code, lines, _ = call(
        "upload.dry_run",
        {"workspace": str(root), "selector": {"activity_ids": [ids[0]], "all": True}},
    )
    assert code != 0 and results(lines)["type"] == "error"  # AC-01 through the contract


def test_uncertain_and_uploaded_records_are_never_upgraded_to_a_submission(
    tmp_path: Path,
) -> None:  # AC-06
    from strava.recovery import Code, Remote, ResponseEvidence
    from tests.test_strava_uploader import start_attempt

    root, ids = multi_workspace(tmp_path, 3)
    with UploadStateStore(root / "migration-state.sqlite3") as store:
        uploader = Uploader(root, store)
        dup = start_attempt(store, uploader, ids[0])
        store.record_evidence(
            dup,
            ResponseEvidence(
                upload_id="12",
                duplicate_activity_id="99",
                remote=Remote.DUPLICATE,
                code=Code.DUPLICATE,
            ),
        )
        start_attempt(store, uploader, ids[1])  # outcome unknown: attempt without evidence
        by_list = uploader.select(activity_ids=ids)
        by_single = [a for i in ids for a in uploader.select(activity_id=i)]
        assert [(a.stable_activity_id, a.kind) for a in by_list] == [
            (a.stable_activity_id, a.kind) for a in by_single
        ]
        submits = [a.stable_activity_id for a in by_list if a.kind == Action.SUBMIT]
        assert submits == [ids[2]]  # only the untouched record can be submitted


def test_selection_follows_manifest_order_even_when_it_differs_from_id_order(
    tmp_path: Path,
) -> None:  # AC-02 (Codex review)
    import json

    root, ids = multi_workspace(tmp_path, 4)
    manifest_path = root / "migration-manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["activities"].reverse()  # manifest order is now the reverse of id order
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    with UploadStateStore(root / "migration-state.sqlite3") as store:
        selected = Uploader(root, store).select(activity_ids=[ids[0], ids[3], ids[1]])
        assert [a.stable_activity_id for a in selected] == [ids[3], ids[1], ids[0]]


def test_an_unknown_id_is_refused_before_any_state_is_created_or_changed(
    tmp_path: Path,
) -> None:  # AC-03 (Codex review)
    import hashlib

    root, ids = multi_workspace(tmp_path, 3)
    database = root / "migration-state.sqlite3"
    request = {"workspace": str(root), "selector": {"activity_ids": [ids[0], "sha256:nope"]}}
    for command in ("upload.dry_run", "upload.run"):
        code, lines, _ = call(
            command,
            (
                dict(request, credentials={"client_id": "c", "client_secret": "s"})
                if command == "upload.run"
                else request
            ),
        )
        assert code != 0 and results(lines)["type"] == "error"
        assert not database.exists()  # no database was opened, created or reconciled
    # with an existing database the bytes stay identical
    with UploadStateStore(database) as store:
        Uploader(root, store)
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    for command in ("upload.dry_run",):
        code, lines, _ = call(command, request)
        assert code != 0
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_a_retained_schema_1_record_is_known_to_the_list_selector(tmp_path: Path) -> None:
    """Codex review: retained legacy ids behave exactly as with `activity_id` (and migrate normally)."""
    from tests.test_strava_state import legacy
    from tests.test_strava_uploader import workspace

    root, _ = workspace(
        tmp_path
    )  # manifest has one activity; "legacy" is retained in the old database
    database = root / "migration-state.sqlite3"
    legacy(database, status="uploaded", strava_upload_id="42", attempt_count=1)
    request = {"workspace": str(root), "selector": {"activity_ids": ["legacy"]}}
    code, lines, _ = call("upload.dry_run", request)
    assert code == 0, lines[-1]
    assert [a["stable_activity_id"] for a in results(lines)["summary"]["actions"]] == ["legacy"]
    single = {"workspace": str(root), "selector": {"activity_id": "legacy"}}
    _, lines2, _ = call("upload.dry_run", single)
    assert results(lines2)["summary"]["actions"] == results(lines)["summary"]["actions"]
