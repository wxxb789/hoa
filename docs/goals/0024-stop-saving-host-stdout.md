# Goal 0024 — GDD stops saving Host stdout

Status: ready (revalidated 2026-12-29: Goal 0022 merged as #343, Goal 0023 is #345, and no other reader of `events*.ndjson` appeared; the adapter change stays in this goal, well under 8h)
Cycle Budget: 4-8h (justified: the writer, the crash refold, and the byte fields each assume the file the others maintain, so they go together; max 24h full cycle)
Prerequisite: 0022, 0023
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../plans/2026-12-27-session-log-decoders-design.md) §3

## Purpose & Intended Advance

Delete the redundant copy. GDD run directories stop holding `events.ndjson` and
`events.1.ndjson`. Every **Host** keeps its own session history. On the review machine the saved
streams took 1,997 MiB, against 7 MiB for everything else in the run directories. Once Goals 0022
and 0023 ship, nothing reads the copy.

## Material Scope & Non-Goals

- In scope:
  - The shared runner's stdout copy, its rotation, `GDD_RUN_EVENTS_MAX_BYTES`, the `events_*`
    state fields, and the crash refold.
  - The Orca and Paseo adapters' status-change lines and their `tail`.
  - Docs that tell an operator to read a GDD run's event file or tune its bound.
  - A `CHANGELOG.md` entry.
- Non-goals:
  - Existing run directories keep their files. Retention (`run_gc`) is unchanged.
  - `review-receipt.py` session receipts. The operator captures them into a session directory of
    their choosing.
  - The set-b `gdd-route-omp` eval packet, a captured historical run record.
  - **Host** native logs.

## Provisional Acceptance Basis

- A run on each built-in route leaves no `events*.ndjson` in its run directory.
- `state.json` carries no `events_bytes`, `events_bytes_total`, `events_truncated`, or
  `events_dropped_bytes`, and the test schema rejects them.
- A runner that dies mid-stream and is recovered by a reader:
  - reports `stale_recovered`;
  - keeps the counters and `session_id` from its last progress tick and marks the counters partial;
  - writes an empty answer. Today the refold rebuilds the answer from the saved stream, and the PR
    lists the loss. The **Host**'s native session still holds the text.
- An Orca or Paseo status change writes no events file. Their `tail` prints the run's state from
  `state.json`.
- `git grep -n "GDD_RUN_EVENTS_MAX_BYTES\|events_bytes\|events_truncated\|events_dropped_bytes\|events\.1\.ndjson" -- skills paseo-plugins`
  returns nothing.
- Must-fail controls:
  - writing `events.ndjson` again turns the run-directory test red;
  - a refold on recovery resets the counters to zero and turns the recovered-run test red;
  - an adapter status change that writes an events file turns the adapter test red.

## Revalidate before activation

- That Goals 0022 and 0023 shipped, and that no new reader of `events*.ndjson` appeared.
- If the estimate passes 8h, split the adapter change into its own goal.
