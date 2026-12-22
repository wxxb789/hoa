# Goal 0007 — Discover, Radar, Evolve & Time Machine Counterfactual Replay

Status: provisional — refine before activation
Sizing: cohesive
Prerequisite: 0004, 0005, 0006
Core Design: [`docs/core-design.md`](../../core-design.md)

## Purpose & Intended Advance

Complete the Decision Model product series with the four compounding intelligence experiences:
**Discover** (unknown-unknowns beyond fixed taxonomies), **Radar** (evidence-based attention triage),
**Evolve** (create/merge/improve/retire skills & rules by measured outcomes), and **Time Machine**
(counterfactual replay distinguishing surface matches from verified avoided losses).

## Intended Scope (Provisional)

- **Discover (`hoa discover ...`)**:
  - Residual / OOD clustering over uncategorized friction spans, semantic feature extraction
    (deterministic + optional decision-head probes), falsifiable hypothesis generation, explicit
    counterexample search, and **temporal holdout** validation (`--strategy temporal-group` in
    `hillclimb` / discovery) so discovered patterns are tested on future unseen windows before
    promotion.
- **Radar (`hoa radar ...`)**:
  - Evidence-based attention triage over multi-repo/multi-domain queues (PRs, GDD runs, review
    receipts, mirror/sentinel alerts, non-engineering items via structured inbox fixtures) with
    three tiers (`act-now`, `batch-ready`, `collapsed-silent`), strict false-interruption budget,
    and explicit abstention/uncertainty tags.
- **Evolve (`hoa evolve ...`)**:
  - Outcome-driven lifecycle governance for user-owned skills, preferences, and Decision Packs:
    `create`, `merge`, `improve`, and `retire` recommendations backed by recurrence counts, cost–
    quality deltas (Goal `0002`), and ablation checks (proving removing a rule degrades or does not
    degrade measured outcomes), always previewed and reversible.
- **Time Machine (`hoa replay ...`)**:
  - Counterfactual replay of proposed skills, preferences, or Decision Pack rule changes against
    historical session/outcome corpora, strictly separating **surface matches** (rule would have
    fired) from **verified avoided losses** (evidence-linked failure/rework/defect that the
    intervention plausibly addresses, with explicit confidence & limitations — never fake
    counterfactual certainty).

## Provisional Basis for Acceptance & Refinement Needed Before Activation

- Refine exact temporal holdout windowing, ablation contract, and counterfactual replay evidence
  requirements after Goals `0004`–`0006` land and produce real fixture corpora.
- Must include must-fail controls for temporal leakage in Discover, false-interruption budget
  overflow in Radar, unverified retirement/merge in Evolve, and conflating surface matches with
  avoided losses in Time Machine.
