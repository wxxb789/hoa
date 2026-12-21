# Goal 0006 — Evaluated Decision Packs, Adaptive Cascade vs Dual-Run Shadow & Cost Attribution

Status: provisional — refine before activation
Sizing: cohesive
Prerequisite: 0002, 0003
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

Turn HOA's decision rubrics into reusable, self-evaluating **Decision Packs** with typed questions,
hard negatives, calibration, abstention, and bounded suggestions — plus an **adaptive Tier-1 ->
Tier-2 cascade** with **dual-run shadow comparison**, **sampled negative auditing**, **cost
attribution** (linked to Goal `0002`), **outcome export**, and periodic/active/runtime reflection
consumption.

## Intended Scope (Provisional)

- **Decision Pack contract & CLI (`hoa pack ...`)**:
  - Portable pack schema: typed questions (`predicate`, `choice`, `score`), labeled positive and
    hard-negative fixtures, calibration profile, abstention thresholds, bounded suggestion schema,
    privacy scope (`local-only` vs `cloud-safe`), and offline structural/evaluation runner.
  - Ship evaluated packs covering personal, runtime, GDD delivery, skills, research, and multimodal
    triage use cases on demand (extending existing presets without duplicating owners or adding
    visible top-level skills).
- **Adaptive Cascade vs Dual-Run Shadow (`hoa decide` / `hoa mine`)**:
  - Tier-1 fast screening -> auto-admit / auto-reject / grey-zone-or-conflict escalation to Tier-2 ->
    explicit abstain queue.
  - Dual-run shadow comparison mode quantifying agreement, disagreement buckets, recall/precision
    deltas, latency, and attributed cost vs single-tier and full dual-pass baselines.
  - Stratified **sampled negative audit stream** (e.g. 5% deterministic seeded sample of deep
    negatives) to guard against selection bias and silent recall drift.
- **Outcome export & multi-cadence consumption**:
  - Unified outcome exporter (GDD ledgers, PR/CI receipts, user decisions) and incremental evidence
    snapshots consumable by periodic (`hoa-retro`), active (`hoa mirror`), and runtime (`hoa reflex`
    / `hoa sentinel`) reflection with scoped privacy and reversible recommendations.

## Provisional Basis for Acceptance & Refinement Needed Before Activation

- Refine multimodal input representation (image/screenshot reference descriptors for native
  decision payloads without bundling binary bloat) and pack directory layout after Goal `0003`.
- Must include must-fail controls for uncalibrated/overconfident pack thresholds, broken abstention
  on OOD/negative fixtures, unseeded/zero negative sampling, and local-only data leaking to cloud
  endpoints.
