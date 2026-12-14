# {{ID}}: {{Title}}

Status: draft
Depends on: -
Build plan step: {{N}} of `docs/design.html`, or `-` for the scaffold

## Outcome

Who it's for, the problem, and the observable result. Why it matters, in one line.

Not in scope: what this feature deliberately leaves out.

Design doc: no change, or the exact edit `docs/design.html` needs, made when the feature ships.

## Decisions

The owner's decisions this feature relies on, one line each with its ID, so the builder and reviewer need nothing else. A new decision is written here as **proposed** until the owner approves the spec.

- D…: …

## Acceptance criteria

Each one binary. Every edge case is a criterion, not prose. Source: the brief's requirement, a section of `docs/design.html`, or a research fact written here.

| ID | Given / when | Then (observable result) | Source | Test |
| --- | --- | --- | --- | --- |
| AC-1 | | | | `tests/...::test_...`, or "owner check" when only the owner can run it |

## Risks

The correctness, failure, resource-bound, security and recovery risks that apply, most likely first (a DST day, an empty range, AEMET timing out, a crash mid-sync). Each is covered by a criterion above; a category that doesn't apply says why.

- … (AC-…)

## Build order

Steps, smallest first; the builder ticks each one when its tests pass.

- [ ] 1. … (AC-1)

Touches: the files and modules this changes.

## Done when

The Review says PASS for the fingerprint and base commit it names, and on that base `./scripts/fingerprint.sh` still prints it. Stop and report instead when a question below is open or the loop is `blocked` (3 FAILs, or a fixed finding came back).

## Open questions

Only questions that change the result, each answered by the owner once settled. `None` when all are settled.

## Review

Written by the reviewer: the current review only, replaced each round, at most 250 words.
