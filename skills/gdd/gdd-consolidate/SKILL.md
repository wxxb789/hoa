---
name: gdd-consolidate
disable-model-invocation: true
description: >-
  Run a human-steered architectural deepening and anti-rot sweep across a landed batch of GDD
  goals: collapse cross-goal duplication, split >1,000 LOC files along deep-module seams, prune AI
  slop, and reconcile Core Design. Not for single-PR cleanup (ce-simplify-code), single-module
  design (codebase-design), or read-only review (hoa-reckon).
metadata:
  revision: "3"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "post-batch human-steered architectural deepening, anti-rot sweep, and Core Design reconciliation after GDD goals land"
  summary_zh: "在多批 GDD goal 合并后执行人类引导的架构深化、反腐化清理与 Core Design 对齐"
  kind: "entry"
  consumes: "git-commit"
  produces: "consolidation-report"
---

# GDD Consolidate (Rhythm 2)

Human-steered post-batch architectural deepening and anti-rot sweep after a batch of Full-Auto GDD
goals lands (typically every 1–2 days or 3–10 merged goals).

**Why separate from Rhythm 1 (`gdd`):** Unattended GDD loops optimize for per-goal velocity and
hard mechanical gates while tolerating moderate cross-goal duplication. `gdd-consolidate` pays zero
overhead during single-goal runs and runs once per batch on a clean `main` branch with human
judgment steering architectural taste.

## Boundary

- **Use for:** Post-batch cross-goal refactoring on a clean branch — collapsing cross-goal helper
  duplication, splitting files approaching or exceeding 1,000 LOC along deep-module seams, pruning
  accumulated AI slop/defensive bloat/excuse comments, compressing duplicated tests with C1
  mutation non-weakening proof, and reconciling `docs/core-design.md` / `.harness/` guards.
- **Not for:** Single-PR local diff cleanup (use `ce-simplify-code`), read-only repository status
  or roadmap reckoning without executing refactors (use `hoa-reckon`), or unattended
  feature delivery (use `gdd`).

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
- Whenever any test file is compressed, table-driven, or refactored, run `probe_mandate.py` (`C1`)
  and verify non-vacuous mutant kills with unique per-mutant red logs so zero contract pins weaken.
- Report LOC delta, max-file-LOC delta, and deleted abstractions honestly (never delete real guards
  to chase a smaller diff).

### Phase 3 — Seal, Review, Merge & Reset Checkpoint

Run an independent read-only review (`ce-code-review` or cross-family reviewer), merge via the
repository's PR / `pr-merge-check.py` gate, and record the consolidation baseline commit SHA so the
next 1–2 day sweep scans only commits after this checkpoint.
