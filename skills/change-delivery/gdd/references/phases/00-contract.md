# Phase 0 — the dispatch contract

Before any agent run, the increment must be dispatchable. Six clauses, all required:

1. **Observable pass condition** — one sentence a command can judge.
2. **Judging artifact** — the command / file / browser observation used to assess it.
3. **Failure control** — what counts as "not achieved", stated up front.
4. **Out of scope** — an explicit "we are not doing X" list, to stop scope drift.
5. **Evidence plan** — which rows get measured, at which tier, with which counter.
6. **Mergeable alone** — the PR is safe to merge by itself; no unmerged sibling is required.

Scale rule: one `ready` goal is the smallest meaningful, independently verifiable, safe-to-merge
increment (**1-day / 24h maximum full cycle** including implementation, simplify, verify,
review/fix, CI, and merge; typically 2–4h, unusual 8–24h justified, predicted >24h refused as
ready) ≈ one PR. If a goal needs two PRs, it was two goals. Full-Auto gate: GDD requires written
`Goals` (`define-goal`) + `Core Design` (`docs/core-design.md` or repo convention) and
machine-checkable positive + must-fail Done-when criteria. Simple fixes, interactive tweaks, and
subjective polish stay direct/interactive, never a GDD goal queue. Optional `Sizing:` tier labels
select operator-configured run-plan presets (`--tier`), never vendor model IDs in tracked contracts.
If the contract fails any clause, fix the contract — do not dispatch and hope.

## Protocol boundary

**This file is the protocol and nothing else.** Repo facts live in a project profile — a profile is
deltas only and may never restate or override the protocol. Transport mechanics live in
[`references/transport.md`](../transport.md). Language- and stack-specific build knowledge
lives in its own skill. One fact, one home.

## Project profiles

| Where | What | State |
|---|---|---|
| `references/profiles/_template.md` | the onboarding template — copy, fill, run | shipped |
| `private/profiles/<repo>.md` | your real profiles (git-ignored, never published) | local only |

A profile supplies only what the protocol cannot know: contract location and numbering, exact gate
commands and how to read them, branch/PR/bot conventions, frozen surfaces, evidence conventions,
release path, resource rules. Keep it under ~120 lines; a 500-line profile means protocol facts leaked
into it.

## Configuration discipline

Nothing about one install lives in the protocol. Every value that differs between machines is an env
var with a documented default — `GDD_STATE_FILE`, `GDD_TASK_ROOT`, `GDD_RUN_ROOT`, `GDD_LAUNCHER`,
`GDD_TEMPLATES`, `GDD_GOAL_GLOB`, `GDD_MODEL`/`GDD_THINKING` if your adapter accepts them — and a
profile may point at its own files. When adding behaviour, resolve it the same way rather than
inlining a path: a skill that reads the operator's configuration customises itself, one that hard-codes
a path only works where it was written.

## The dispatch gate (mechanical, not advisory)

`gdd.py stage` refuses to start an `implement` run when the contract cannot carry the increment: no
goal file resolved from `GDD_GOAL_GLOB` (it prints `-` otherwise, which an agent would happily
implement against), an archived contract, or a header declaring `Provisional` / `superseded` /
`completed` / `draft`. It also refuses `implement` on a dirty worktree — uncommitted work makes the
increment unattributable — and refuses `simplify` / `apply` / `review` / `fix` when `base == head`,
because the range to read is empty.

An optional `Cycle Budget:` header (`Estimated Cycle:` and `Full Cycle:` are aliases) is read from
the first 15 lines. Give one duration (`1d`, `2h30m`) or an ordered range (`2-4h`, `8h to 1d`),
using positive decimals and units in descending order (`d`, `h`, `m`; no repeats). Unit names
and common abbreviations are case-insensitive. Ranges use `-`, `–`, `—`, or a spaced `to`, and
the upper bound is the estimate. Arithmetic, nested parentheses, trailing junk, and a blank value
are invalid. Trailing parentheses may contain only these structured clauses:

- A policy ceiling: `max`, `maximum`, `cap`, `limit`, `ceiling`, or `upper bound`, an optional
  colon, and a duration of at most 24h. The optional suffix is `full cycle`, `cycle`, `hard cap`,
  or `per goal`. A ceiling neither adds to the estimate nor counts as a rationale.
- An explicit rationale: `justified:`, `justification:`, `reason:`, or `because` followed by a reason.

Separate clauses with semicolons or a comma before another structured clause.
An estimate from 8h through 24h needs a meaningful rationale, not a placeholder. For example:
`Cycle Budget: 8-16h (justified: atomic migration; max 24h full cycle)`.

`--force` can override advisory checks, including missing rationale, but cannot override an
unparseable budget, a prediction above 24h, or `OVER_24H_REPLAN`. The operator-only setting
`GDD_CYCLE_TIMING=1` (default: off) enables that last stop on any stage dispatch at 24h or more of
active time, excluding recorded `external_wait`. Reslice or replan instead of adding retries.
`GDD_DISPATCH_GUARDS=off` skips advisory checks for harness fixtures only; hard limits still apply.
