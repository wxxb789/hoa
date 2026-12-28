# Goal 0023 — The Paseo `gdd-observer` reads the live view from `state.json`

Status: ready (revalidated 2026-12-29 against Goal 0022 as shipped: `current_tool {name, detail, since}`, `last_event_at`, `activity` ≤ 50 entries of `{kind, at, summary}`; one observed provider/model/api is enough, so the multi-model list and per-model message counts are dropped; the client also loses the `events.ndjson` labels, the "Events" byte fact, and the truncation chips)
Cycle Budget: 8-16h (justified: the observer switches its live-view source in one step, keeping the run summary contract confines the client changes, and the review tail is a server test rewrite on Linux and Windows CI; max 24h full cycle)
Prerequisite: 0022
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../plans/2026-12-27-session-log-decoders-design.md) §3

## Purpose & Intended Advance

The Paseo `gdd-observer` folds `events.ndjson` itself. That takes about 400 lines of per-route
stdout parsing in `paseo-plugins/gdd-observer/server/events.ts`, plus tail, rotation, and truncation handling in the run-store
reader. After Goal 0022 the runner writes the same live facts into `state.json`. Switch the
observer to them and delete its own stdout fold. Then GDD can stop saving stdout (Goal 0024)
without the observer losing its activity panel.

## Provisional Acceptance Basis

- Take a run directory whose `state.json` carries the live fields and which holds no
  `events*.ndjson`. The run list, detail pane, and composer popover show the open tool, recent
  activity, counters, and observed model from `state.json`.
- The observer opens no `events.ndjson`, `events.1.ndjson`, or `events.stats.json`, and reads no
  `events_*` state field.
- The activity limit setting cannot promise more entries than `state.json` holds.
- Runs that finished before Goal 0022 show counters and the answer but no activity. The PR lists
  this.
- The observer suites pass on Linux and Windows CI.
- Must-fail controls:
  - a run directory holding only `events.ndjson` shows no activity, so restoring the events reader
    turns a test red;
  - reading the `events_*` fields again turns red a test whose `state.json` lacks them.

## Revalidate before activation

- The field names and entry shape Goal 0022 shipped.
- The observed-model list. Today it lists every model the events name, with per-model usage;
  `state.json` holds one observed provider and model. Decide whether one model is enough or the
  runner records the list.
- Whether the client needs changes beyond removing the labels that name `events.ndjson`.
- Whether the budget still needs 8-16h once the shape is known. If not, split server and client.
