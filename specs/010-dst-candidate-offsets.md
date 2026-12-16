# SPEC-010: Candidate offsets for daylight-saving errors in `timezone.preview`

Status: Implemented
Created: 2026-12-16
Approval: 2026-12-16, Product Owner asked in chat to implement the engine-provided candidate offsets now ("tee tuo jatkokehitys nyt, tehdään kunnolla samantien") after Codex (juho-run-lab PR #43, P1) objected to a host-side time zone resolver.
Related: [SPEC-004](004-desktop-integration-contract.md)
Risk tier: safety-critical (timestamps of migrated activities; contract).

## Problem

For a local time inside a daylight-saving change, `timezone.preview` returns `ambiguous_local_time` or `nonexistent_local_time` and asks the
user to choose the offset. The host has no list to choose from, and computing it in the host would be a second time zone implementation
(different database, different rules).

## Intended behavior

- Both errors gain `candidate_offsets`: a list of `+HH:MM` strings, ascending, deduplicated: the `fold=0` and `fold=1` UTC offsets of the local
  time in the chosen zone (for an ambiguous time the offsets before and after the change, for a nonexistent time the offsets before and after the gap).
  Offsets with seconds are omitted (they cannot be applied).
- Nothing else changes: the preview still fails for that activity, no offset is chosen or applied by the engine, `timezone.apply` still requires
  an explicit offset and `confirm: true`. A host presents the candidates as choices; the choice becomes an ordinary explicit offset.
- Contract 1.4 (additive). Absent field = engine < 1.4 = no suggestions.

## Non-goals

No automatic choice, no default, no change to authoritative-timezone rules, no change to apply/revert.

## Tests

`_iana_offset` returns the two offsets for ambiguous and nonexistent Helsinki times, none for other errors; contract version 1.4.
