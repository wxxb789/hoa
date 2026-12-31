# Goal 0022 — Live run view in `state.json`

Status: completed
Cycle Budget: 4-8h (justified: every built-in route must report the same live fields, or moving `tail` and the observer to `state.json` regresses the routes left out; max 24h full cycle)
Prerequisite: none
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../../plans/2026-12-27-session-log-decoders-design.md) §3

## Purpose & Intended Advance

GDD will stop saving a dispatched **Host**'s stdout (design record §3). While a run is live, three
things read that copy: `tail`, the Paseo `gdd-observer` activity panel, and operators checking
whether a run is stuck. This goal moves the live view into `state.json` first, while `events.ndjson`
is still written, so nothing regresses when the copy goes away.

The shared runner already folds every stdout line in memory and writes progress to `state.json`
every 2 s. After this goal the same fold also records:

- the open tool call and, where the stream carries one, its intent or argument summary;
- the time of the last folded line;
- a bounded list of recent activity entries, each with its event kind, time, and a one-line
  summary.

`tail` prints that list from `state.json`.

## Material Scope & Non-Goals

- In scope:
  - The live fields in `state.json` for every built-in route, their bound, and their
    documentation in the transport reference.
  - `tail` reading `state.json`.
  - The `state.json` test schema.
- Non-goals:
  - Stopping `events.ndjson` writes, rotation, the crash refold, and the `events_*` fields
    (Goal 0024).
  - The Paseo `gdd-observer` (Goal 0023).
  - Orca and Paseo adapter runs, which do not fold **Host** stdout.

## Done when

1. **Observable pass condition:** During a run on each built-in route, `state.json` holds:
   - the open tool's name and its intent or argument summary while a call is in progress, cleared
     when the stream reports the call's end, on routes whose stream reports tool starts;
   - the time of the last folded stdout line, which advances while the stream advances and stays
     put while it pauses;
   - at most a documented number of activity entries, each summary at most 160 characters.

   `tail SLUG [N]` prints the last N entries from `state.json` and works when `events.ndjson` is
   absent.
2. **Judging artifacts:**
   - A runner test feeds each route's committed fixture stream
     (`skills/change-delivery/gdd/scripts/tests/fixtures/<route>.ok.ndjson`) through a fake agent and reads
     `state.json` before and after a tool-end line. Some fixtures hold no tool event (Copilot,
     Omo) or only completed calls (OpenCode). For those routes the test asserts an empty open tool
     and finds the calls in activity.
   - The test schema (`skills/change-delivery/gdd/scripts/tests/state.schema.json`) accepts the new fields and
     still rejects unknown ones.
   - The transport reference documents each field, the bound, and where `tail` reads from.
   - The PR lists every behaviour change.
   - `uv run --locked python .harness/check.py` passes.
3. **Must-fail controls:**
   - Removing the bound makes a stream longer than the bound exceed it in `state.json`, and the
     test turns red.
   - Leaving the open tool set after its end line turns the test red.
   - Making `tail` read `events.ndjson` turns red a test that deletes `events.ndjson` mid-run.
   - Not updating the last-event time turns red a test that pauses the stream.
4. **Stop & report rules:**
   - Stop if a route's stream gives no way to tell a tool start from its end. Report the route and
     what its stream carries.
   - Stop at 24h active; report active time and external wait separately.
