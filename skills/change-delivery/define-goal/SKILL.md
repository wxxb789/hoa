---
name: define-goal
disable-model-invocation: true
description: >-
  Decompose capabilities into verification-first rolling-wave GDD goal files sized to a 1-day max
  full cycle with mechanical Done-when and must-fail proofs, without dictating implementation. Not
  for problem/product design (north-star), narrow specs (spec-convergence), or running goals (gdd).
metadata:
  revision: "16"
  areas: "self-management,software-development,work-management"
  targets: "runtime-agnostic"
  summary: "verification-first rolling-wave decomposition into smallest independently verifiable <=1-day GDD goals with positive and must-fail proofs"
  summary_zh: "验证优先滚动波拆解：把能力切分为最小可独立验证、<=1天全周期且含正反证明的 GDD goal 文件"
  kind: "entry"
  produces: "goal-contract"
---

# Define Goal

**Outcome:** Decompose a capability or ambition into ordered rolling-wave goal files where each
`ready` Goal is the smallest meaningful, independently verifiable, safe-to-merge advance (<= 1 day
full cycle), while future capabilities remain `provisional` until revalidated against what shipped.

**Done:** Every selected Goal has a numbered file (or named file contents when writes are
unavailable). Every `ready` Goal stands alone with positive and must-fail proofs, zero blocking
unknowns, and a predicted full cycle <= 24h. Future capabilities stay `provisional`, preserving the
full ambition. If no honest <= 1 day `ready` Goal can be stated, refuse to emit an oversized ready
contract and identify the cut, missing decision, or design spike needed.

**Safe failure:** Never rubber-stamp an oversized commitment, invent precision for distant waves,
weaken final acceptance conditions, or treat elapsed time as completion proof.

## Boundary & Upstream Ownership

- **Use for:** Turning an aligned Core Design (`north-star`), converged spec (`spec-convergence`),
  or clear capability direction into verification-first numbered Goal contracts.
- **Keep separate:**
  - `north-star`: turning a vague idea into a design doc and first goals, or rethinking an
    existing design, when the problem, scope or first step is still open.
  - `spec-convergence`: settling undecided local boundaries, `AC-*`, and one testing seam.
  - `gdd`: executing `ready` Goal contracts through staged delivery, exact-head review, and merge.
  - **Direct fixes:** Small obvious bugs, one-line edits, or subjective taste tweaks stay direct —
    never build a goal queue for them.
- **No implementation plans:** Keep user-committed invariants, public interfaces, validators, and
  non-goals from Core Design / specs; exclude invented internal step lists, file checklists, or
  harness/model flags.

## Verification-First Rolling-Wave Decomposition

One capability can span many Goals. Size by **verification and safe-to-merge value**, never by
horizontal layer ("DB goal / API goal / UI goal / test goal"), LOC quota, or "entire subsystem":

1. **Compare alternative cuts before committing.** For any non-trivial capability, compare at least
   two candidate cuts and critique each on:
   - *User/system value:* what becomes observably possible and independently mergeable;
   - *Adversarial evidence:* what positive proof and **must-fail control** prove the increment real;
   - *Risks & reviewability:* blast radius, concurrency/security density, and reviewer load;
   - *Dependencies:* what can land independently without unmerged siblings;
   - *Halving test:* can you cut the next Goal's scope roughly in half without losing final intent
     or turning it into a non-verifiable half-feature? If yes, take the smaller verifiable cut.
2. **Preserve acceptance and evidence on reslice.** When splitting, reordering, or narrowing a Goal,
   carry every user-committed acceptance condition, validator, and accumulated evidence forward across
   the resulting Goals (or name any explicitly deferred part as a later provisional Goal) — never
   silently drop requirements to fit the window.
3. **Rolling wave — near-term `ready`, distant `provisional`.**
   - Mark a Goal `Status: ready` **only** when it is near-term, has self-contained positive and
     must-fail proof, needs zero further user answers on acceptance/authority/irreversible effects,
     and fits within the 1-day full-cycle ceiling.
   - Keep later capabilities `Status: provisional — revalidate before activation` with directional
     purpose, provisional acceptance basis, and open questions. Revalidate every provisional Goal
     against shipped reality before activating it.
   - When replacing on-disk future files during a reslice, mark replaced files `Status: superseded`,
     update prerequisite references, and preserve completed/archived Goals untouched.

## One-Day Maximum Full Cycle

Every `ready` Goal must fit inside a **1-day (24h) maximum full cycle** covering the entire
delivery loop: implementation, simplify, verify, independent review/fix rounds, CI, and merge.

- **Normal target:** **2–4 hours** full cycle.
- **Unusual large slice (8–24 hours):** allowed only with explicit written justification naming why
  a smaller verifiable cut would lose integrity, plus explicit risk/review-tail notes.
- **Over-day refusal (>24 hours predicted):** **do not start or mark predicted >24h work as
  `ready`.** Refuse, expose why the full cycle (including review/CI tail) exceeds 24h, and propose
  smaller verifiable cuts or an explicit design spike first.
- **Estimates are planning aids, not success criteria:** completion depends strictly on observable
  evidence and gates, never on hitting a clock target.
- **Forecast trouble early; stop and replan at 24h:** if active delivery hits 24h without landing,
  stop and replan/reslice (or report an external wait) — never burn extra blind retries or lower
  review/verification gates.
- **Separate elapsed active time from external wait:** waiting on external CI queues, outside
  reviewers, third-party decisions, or human acceptance is recorded separately as `external wait`,
  never conflated with active cycle time and never a reason to invent artificial Goals. When
  acceptance itself belongs to an external party, end the agent Goal at a verifiable handoff and
  record external acceptance as a separate `Status: draft — external acceptance` entry.

Read [references/cycle-calibration.md](references/cycle-calibration.md) when judging full-cycle
sizing against sanitized historical review-tail patterns (explicitly separating observed aggregate
data from planning assumptions).

## Write Goal Files

Resolve destination in order: user-specified path, existing repo convention, `docs/goals/` (archived
completed contracts in `docs/goals/archive/`, sortable numeric prefix `0001-<short-name>.md`), or
`goals/<initiative>/`. Write one Markdown file per Goal with:

- `Status:` near the top — `Status: ready`, `Status: provisional — revalidate before activation`,
  `Status: draft — external acceptance; record when decided`, or `Status: superseded`.
- `Cycle Budget:` directly under `Status:` — e.g. `Cycle Budget: 2-4h (max 24h full cycle)` or
  `Cycle Budget: 8-16h (justified: <reason>; max 24h full cycle)`. `gdd.py stage` parses this header
  and refuses `implement` fail-closed when the upper bound exceeds `24h`.
- `Prerequisite:` (earlier accepted Goal ID or `none`) and `Core Design:` link when applicable.
- **Purpose & Intended Advance**, **Material Scope & Non-Goals** (plus **Cut Rationale** when
  reslicing or justifying an 8–24h slice).
- **Done when** (required for every `ready` Goal, standing alone):
  1. **Observable pass condition** — concrete end state, not activity;
  2. **Judging artifacts** — exact commands, files, or observable outputs;
  3. **Must-fail controls** — concrete negative/fault proof showing tests/gates fail when the
     invariant is broken or deleted;
  4. **Stop & report rules** — stop immediately if user-only input is missing, a premise breaks, or
     active work hits 24h; report elapsed active time vs external wait separately.

Each `ready` Goal's contract ships in the pull request that implements it and gets that PR's review —
not a separate contract review with its own CI cycle, and not a cap on that PR's review rounds. A
separate contract PR needs a named risk, such as an interface that must be settled before any code
exists.

Keep Goal files free of task checklists, unrequested implementation plans, hardcoded machine paths,
and harness/model flags. Return file paths in numeric order with prerequisites, readiness states,
and cycle budgets without claiming unwritten files were saved or goals activated.

## Additional resources

- [Cycle calibration](references/cycle-calibration.md) — read when sizing full cycles (2–4h typical,
  8–24h justified, >24h refusal) against sanitized historical PR/review-tail data vs assumptions.
