# Modes, Signals, Root-Cause Stop Rules & Neighbor Ownership

Read this when deciding which GDD mode to enter next, how to react to mid-flight signals, how to
classify failures when hitting a round cap or nonconvergence stop, or which neighboring skill owns
a specific concern.

## 1. Four Evidence-Driven Modes (Not a Calendar or Fixed Loop)

Work transitions between four modes based on **uncertainty and observed evidence**, never on a
calendar schedule (such as "every 1–2 days") or a forced sequential ceremony:

| Mode | Enter When | Primary Output | Typical Owners |
|---|---|---|---|
| **Explore** | Problem framing, user pain, feasibility, or technical risk is unknown | Evidence, reframing, disposable prototype/spike, or "do not build" ruling | `north-star` (prototypes/spikes), `verification-probes` |
| **Design** | Problem is real; invariants, interfaces, alternatives, or next verifiable cut need convergence | Living Core Design (`docs/core-design.md`), narrow spec (`spec-convergence`), or verification-first rolling-wave Goals (`define-goal`) | `north-star`, `spec-convergence`, `codebase-design`, `define-goal` |
| **Deliver** | A `ready` `<= 1 day` Goal has positive + must-fail proofs and zero blocking unknowns | Merged, gate-verified, exact-head reviewed increment | `gdd` strict stage pipeline (`contract -> implement -> verify -> [simplify -> apply] -> review -> fix -> gates -> PR -> babysit -> merge -> reset`) |
| **Learn** | An increment lands, a signal fires, a premise breaks, or recurring friction/churn accumulates | Updated living Core Design reality, resliced Goals, targeted consolidation/deletion, or distilled lessons | `gdd-consolidate` (evidence-triggered consolidation), `reverse-align`, `Reflect` (`hoa mirror` / `hoa-retro`) |

Simple, obvious fixes stay direct — never route a one-line bugfix through `north-star`,
`define-goal`, or `gdd`.

## 2. Natural Checkpoints, Signals & Three Interrupt Levels

Reassess mode and plan at **natural checkpoints** (after a prototype reaction, before activating a
provisional Goal, after merge/review, or on nonconvergence) and whenever an **evidence signal**
fires: recurring defect family, cycle overrun (approaching/hitting 24h), shared-module churn across
Goals, disproved assumption, or user/production feedback.

**A signal is evidence, never authorization.** Classify every signal into one of three interrupt
levels:

| Interrupt Level | Trigger | Required Action |
|---|---|---|
| `quiet_retain` | Ordinary improvement idea, minor cleanup thought, or distant opportunity unrelated to active acceptance | Log quietly under Core Design opportunities or `TODO.md`; do **not** interrupt active delivery. |
| `checkpoint_surface` | Material evidence (recurring pattern, rising cost/review tail, cross-goal churn/duplication, non-premise stall) | Present concrete evidence and options at the next natural checkpoint (post-merge, pre-activation, or stage stop). Consolidate, simplify, or remove based on evidence. |
| `immediate_pause_affected` | Broken premise (disproved invariant, contradictory contract, corrupted/drifted frozen oracle, safety/red-line breach) | Immediately pause **only** the affected Goal/branch (unrelated clean work may continue); surface exact evidence and get an owner ruling before resuming. |

## 3. Defect Taxonomy & No Reset-By-Handoff

Every review finding or failure belongs to one of four classes:

1. **`implementation_defect`** — code/tests violate the active Goal contract or introduce a
   regression. Fix in the current increment; **never defer a real regression**.
2. **`missing_contract`** — Goal or Core Design left an interface, edge case, or acceptance rule
   ambiguous or contradictory. Pause and amend the contract before spending another coding round.
3. **`scope_expansion`** — requested work adds a distinct new capability or exceeds the Goal's
   1-day boundary. Split into a separate Goal rather than silently widening the PR.
4. **`inherited_debt`** — pre-existing duplication, oversized module, or structural rot outside the
   current Goal's contract. Record the signal for evidence-triggered consolidation (`gdd-consolidate`)
   unless it directly blocks current correctness.

**No reset via handoff:** At two failed rounds in a stage (or any stricter nonconvergence stop such
as `repeated_failure`, `fixes_not_converging`, `diff_growth`, or `frozen_oracle_drift`), **do not
reset the counter by switching agents, worktrees, or sessions.** Analyze the defect family, root
cause, and evidence matrix, then make one explicit decision within authority:
- **Redesign** (re-enter `Design` if a premise broke; the user can run `north-star` for it),
- **Reslice** (narrow into smaller verifiable Goals while preserving acceptance/evidence),
- **Clarify** (settle a `missing_contract` gap with the owner),
- **Justified retry** (explicitly change mechanism/model/oracle epoch via audited `oracle-reopen` or
  `--over-budget`, naming what changed), or
- **Abandon** (close cleanly with evidence if the increment no longer justifies cost).

## 4. Neighbor Skill Ownership (Reuse, Never Duplicate)

| Skill / Capability | Owns | Distinct Standalone Use Preserved |
|---|---|---|
| `north-star` | Project starting point: a design doc and first goals that meet an outcome checklist; evolves a living Core Design; disposable prototypes/spikes | Vague ideas for any project; green/brownfield product & architectural design |
| `grilling` | Relentless Q&A design-tree stress-testing on an already-framed decision | Fast adversarial interrogation without prototypes or living-doc maintenance |
| `spec-convergence` | Locking local scope boundaries, `AC-*`, and one testing seam via capped fact-backed rounds | Pre-implementation boundary spec when product shape is settled |
| `codebase-design` | Deep-module vocabulary (`module`, `interface`, `depth`, `seam`, `adapter`) | Code-level module/interface design anywhere |
| `define-goal` | Verification-first rolling-wave decomposition into `<= 1 day` ready Goals + provisional waves | Turning aligned design/specs into numbered verifiable Goals |
| `gdd` | Strict delivery pipeline, mechanical oracles, exact-head review/merge gates, signal-aware stops | End-to-end autonomous delivery of ready Goals |
| `gdd-consolidate` | Evidence-triggered cross-goal architectural deepening, slop/duplication pruning, test compression with C1 proof | Targeted consolidation triggered by churn/LOC/duplication evidence (not a calendar) |
| `reverse-align` | Post-increment comprehension checkpoint surfacing hidden assumptions & unasked hardening | Human-in-the-loop alignment & learning on small increments |
| `rethink_premise` (`nonconvergence.py`) | Mechanical stop signal when frozen oracle/invariants drift or repeat failures break a premise | Deterministic stop + audited `oracle-reopen` inside GDD |
| `Reflect` (`hoa mirror` / `hoa-retro`) | Passive cost–quality measurement, cross-repo practice retrospectives, and evidence-backed preference proposals | Offline empirical reflection feeding back into `Learn` and `Design` |
