# SPEC-008: Explicit activity-id list selector for `upload.dry_run` / `upload.run`

Status: Implemented
Created: 2026-12-15
Approval: 2026-12-15, Product Owner approved writing and implementing this spec in chat ("ok") after the intended behavior was summarised: the host can name exactly the activities to preview or upload, instead of starting one process per activity.
Related: [SPEC-004](004-desktop-integration-contract.md) (selectors), juho-run-lab `docs/engine-compatibility.md` item 4
Risk tier: safety-critical (decides which activities are submitted to Strava; compatibility).

## Problem and motivation

`Selector` accepts exactly one of `limit`, `activity_id` or `all`. A host that has reviewed and approved a specific set of activities
(for example the owner's approved batch of 40) can only upload them with one `upload.run` process per activity (about 0.7 s each) and its
own bookkeeping, or risk `all`/`limit`, which upload whatever is next. A single call that is limited to an approved list is both faster
and safer: nothing outside the list can be submitted by that call.

## Current behavior

- `Selector` = exactly one of `limit`, `activity_id`, `all`, plus optional `from_date` / `to_date`.
- `Uploader.select` walks the recovery records in manifest order, classifies each (`classify_actions`) and applies the optional limit.
- An unknown `activity_id` is refused (`Unknown recovery activity`).

## Intended behavior

`Selector` gains `activity_ids: list[str]` (contract 1.x, additive; minor version bump to 1.3).

- Exactly one of `limit`, `activity_id`, `activity_ids`, `all` must be given (the existing validator is extended).
- `activity_ids` has 1 to 5000 entries; each is a non-empty string of at most 128 characters. Duplicates are collapsed.
- **Every** listed id must be a known recovery record. If any is unknown, the whole request is refused with the existing unknown-activity
  error, which lists the unknown ids, **before** any access preparation, network call, reservation or state change. The check reads the manifest and opens the recovery database read-only; the writable store is not opened, created, migrated or reconciled for a refused request.
- The selection contains exactly the records of the listed ids, in manifest order (not request order, so the result is deterministic; retained records absent from the manifest follow, ordered by id),
  each classified by the unchanged `classify_actions` / `submission_permission` rules. Records outside the list are never selected,
  however many are pending.
- `from_date` / `to_date` still apply on top (intersection); `limit` cannot be combined with `activity_ids` (the exactly-one rule).
- Works identically for `upload.dry_run` and `upload.run`.

## Scope and non-goals

In scope: the selector for the two upload commands. Out of scope: any change to eligibility, uncertain-outcome handling, retry policy,
rate limiting, FIT verification, or the CLI (`strava upload` keeps `--limit | --activity-id | --all`).

## Data, state and compatibility impact

No state or file format changes. Contract: one additive optional request field; existing requests behave exactly as before. A host checks
`version.contract >= 1.3` before sending it; an older engine rejects the unknown field (`extra="forbid"`), which is a clean failure.

## Error and recovery behavior

- Unknown ids: refused as a whole, nothing started.
- An id whose record is uncertain, already uploaded or blocked yields the same action (observe / review / skip) it yields today; it is never
  upgraded to a submission and never retried automatically.
- Interrupted run: unchanged recovery behavior; a repeat of the same request resumes through the recovery database.

## Data integrity, security and privacy

No credentials are read in selection. Error messages contain ids only (hash-based stable ids), no paths or names.

## Edge cases

- Empty list, 5001 entries, empty or over-long id: validation error.
- All ids already uploaded: nothing to submit; the result reports skipped actions, no credentials requested.
- List mixing submittable and uncertain records: submittable ones are submitted, uncertain ones only observed/reviewed.

## Acceptance criteria

- AC-01: `activity_ids` is accepted by `upload.dry_run` and `upload.run`; combining it with `limit`, `activity_id` or `all`, an empty list, more than 5000 entries, or an empty/over-long id is a validation error.
- AC-02: Only the listed records are selected, in manifest order; a pending record not in the list is never selected.
- AC-03: Any unknown id refuses the whole request with the unknown ids listed; no network access, reservation or state change occurs.
- AC-04: Duplicate ids are collapsed; request order does not change the selection order.
- AC-05: `from_date` / `to_date` intersect with the list.
- AC-06: Uncertain, uploaded and blocked records behave exactly as with `activity_id` (no new submission path, no automatic retry).
- AC-07: Existing selectors behave unchanged (regression tests untouched and green).
- AC-08: Contract version is 1.3; `docs/desktop-integration.md` documents the field and the host compatibility check.

## Decision log

- 2026-12-15: Owner approved writing and implementing (chat). Limit of 5000 ids chosen to cover the 3,484-file export with margin.

## Completion

- Coverage: AC-01 `test_selector_requires_exactly_one_and_validates_the_list`; AC-02/04 `test_only_listed_records_are_selected_in_manifest_order_and_duplicates_collapse`; AC-03 `test_any_unknown_id_refuses_the_whole_request_without_touching_state`; AC-05 `test_date_filter_intersects_with_the_list`; AC-06 `test_uncertain_and_uploaded_records_are_never_upgraded_to_a_submission`; AC-01/03 through the contract `test_engine_dry_run_with_a_list_previews_only_the_listed_activities`; AC-07 existing selector tests unchanged; AC-08 `docs/desktop-integration.md`, contract 1.3.
- Deviations: none. The engine upload execution path is unchanged; `upload.run` only receives a different selection.
