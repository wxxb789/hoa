# Goal 0036 — `agent_run.py` fits the 1,000-line cap

Status: provisional — revalidate before activation
Cycle Budget: 4-8h (justified: one module every route and adapter imports; max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

[`TODO.md`](../../TODO.md) dates the runner splits 2027-02 and asks for them after the session-log and
live-view goals, which have landed. At `8234ed9e`,
`skills/change-delivery/gdd/scripts/agent_run.py` is 1,149 lines (1,617 after `ruff format`).

## Provisional Acceptance Basis

- The module and every file split from it are at most 1,000 lines, split by behaviour, and
  `.harness/file_size_allow.toml` has no entry for it.
- Its commands, flags, exit codes and `state.json` keys are unchanged. Every name a route imports
  from `agent_run` stays importable from it, because extension routes (`gdd-route-*/scripts/route.py`
  packages installed beside `gdd`) load through the same contract.
- The GDD suites pass on Linux and Windows CI, including `test_light_imports.py`.
- Must-fail controls: removing one re-exported route name turns a route suite red; deleting the
  allowlist entry while the module is over the cap fails `file-size` with `over-cap`.

## Revalidate before activation

- The GDD v2 plan moves the headless runner into its own package. If that lands first, it may make
  this split or replace it.
- Which names extension routes rely on, and whether a suite covers each of them.
- The budget, once the seams are known.
