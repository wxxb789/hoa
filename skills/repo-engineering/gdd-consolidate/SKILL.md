---
name: gdd-consolidate
disable-model-invocation: true
description: >-
  Run an evidence-triggered architectural deepening and anti-rot consolidation sweep when shared
  churn, cross-goal duplication, or >1,000 LOC growth signals accumulate: deepen modules, prune
  bloat, compress tests with C1 proof, and reconcile Core Design. Not for single-PR cleanup
  (ce-simplify-code), single-module design (codebase-design), or read-only review (hoa-reckon).
metadata:
  revision: "10"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "evidence-triggered architectural deepening, anti-rot consolidation, and Core Design reconciliation when churn or duplication signals warrant"
  summary_zh: "由共享抖动、重复或腐化证据触发的架构深化、反腐化整合与 Core Design 对齐"
  kind: "entry"
  consumes: "git-commit"
  produces: "consolidation-report"
---

# GDD Consolidate (Learn-Mode Consolidation)

Evidence-triggered, human-steered architectural deepening and anti-rot sweep in GDD's **Learn**
mode — invoked when concrete signals accumulate (shared-module churn, recurring defect families,
cross-goal duplication, files crossing LOC caps, or Core Design drift), never on a mandatory
calendar schedule.

**Why separate from Deliver (`gdd`):** Single-goal delivery keeps diffs tightly scoped to the
Goal's contract and exact-head gates; `gdd-consolidate` pays zero overhead during single-goal runs
and activates on a clean branch only when measured structural signals justify consolidation,
simplification, or deletion.

## Boundary

- **Use for:** Post-batch cross-goal refactoring on a clean branch — collapsing cross-goal helper
  duplication, splitting files approaching or exceeding 1,000 LOC along deep-module seams, pruning
  accumulated AI slop/defensive bloat/excuse comments, compressing duplicated tests with C1
  mutation non-weakening proof, and reconciling `docs/core-design.md` / `.harness/` guards.
- **Not for:** Single-PR local diff cleanup (use `ce-simplify-code`), read-only repository status
  or roadmap reckoning without executing refactors (suggest the user run `hoa-reckon`), or
  unattended feature delivery (suggest the user run `gdd`).

## Workflow (4 Phases)

### Phase 0 — Mechanical Batch Inventory (Zero-LLM Pre-Scan)

Run the bundled batch scanner over the landed batch range (`<batch-start-sha-or-tag>` or `<N>d`):

```sh
uv run scripts/batch_audit.py --repo <path> --since <rev-or-days> --json
```

Inspect the structured dossier before proposing any refactor:
1. **LOC cap & growth hotspots:** files exceeding `--loc-threshold` (default `1000`) and fast-growing
   files exceeding `--hotspot-threshold` (default `750`) touched in `--since..HEAD`.
2. **Churn & cross-goal coupling clusters:** files modified across `>= 3` commits in `--since..HEAD`.
3. **Newly introduced debt markers:** `TODO` / `FIXME` / `HACK` lines added in `--since..HEAD` hunks.
4. **Core Design & doc drift:** broken relative Markdown links in `docs/core-design.md` / `AGENTS.md`
   and drift hints when new top-level modules landed while `docs/core-design.md` stayed untouched.

### Phase 1 — Human + Frontier Architectural Triage (Read-Only)

Walk [references/consolidation-checklist.md](references/consolidation-checklist.md) and classify
findings into 4 ranked buckets (present the top 5 highest-leverage items first):

1. **Deepen shallow modules & collapse cross-goal duplication**
2. **Prune AI slop, defensive bloat & excuse comments**
3. **Compress duplicated tests with C1 mutation non-weakening proof**
4. **Reconcile Core Design & promote repeat failures to `.harness/` guards**

Pause at a **human decision checkpoint**: the human selects which items to execute now, defers the
rest to `TODO.md`, and approves one bounded consolidation branch (`chore/consolidate-<YYYY-MM-DD>`).

### Phase 2 — Behavior-Preserving Execution & Mutation-Safe Verification

Execute accepted refactors on a clean branch from freshly fetched `origin/main`:
- Run the repository's full verification gate (`.harness/check.*` or project test/lint suite).
- Whenever any test file is compressed, table-driven, or refactored, prove each compressed test still
  kills its mutants (`C1`) with non-vacuous, unique per-mutant red logs so zero contract pins weaken.
  Any mutation check that gives each mutant its own red log will do. When installed, gdd's
  `probe_mandate.py` selects and checks but runs no mutant:
  `--repo <repo> --base <base> --head HEAD` reports the probe classes the committed diff triggers,
  and `--verify-c1 <proof.json>` checks the proof records you write from your mutation runs
  ([record fields](references/consolidation-checklist.md)).
- Report LOC delta, max-file-LOC delta, and deleted abstractions honestly (never delete real guards
  to chase a smaller diff).

### Phase 3 — Seal, Review, Merge & Reset Checkpoint

Run an independent read-only review (`ce-code-review` or cross-family reviewer), merge through the
repository's PR gate (`gdd-pr-land`'s `pr-merge-check.py` is one), and record the consolidation
baseline commit SHA so the next evidence-triggered sweep scans only commits after this checkpoint.
