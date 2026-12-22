# Goal 0012 — Verification-First Rolling-Wave `define-goal` & 1-Day Cycle Guards

Status: provisional — revalidate against Goal 0011 before activation
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: 0011
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

Rewrite `skills/gdd/define-goal/` for verification-first rolling-wave decomposition:
- A capability can span many Goals; one ready Goal is the smallest meaningful, independently
  verifiable, safe-to-merge advance — not a horizontal task, LOC quota, or entire subsystem.
- Compare alternative cuts, critique value, adversarial evidence, risks, reviewability,
  dependencies, and whether scope can be halved without losing final intent; preserve acceptance
  and accumulated evidence on reslice.
- Mark only near-term outcomes with self-contained positive + must-fail proof and zero blocking
  unknowns as `ready`; keep future capabilities `provisional` and revalidate before activation.
- Enforce a **1-day (24h) maximum full cycle** per Goal (implementation, simplify, verify,
  review/fix, CI, and merge): normally aim at 2–4h, justify unusual 8–24h work, treat estimates as
  planning aids (not success criteria), refuse predicted >24h work as `ready`, forecast trouble
  early, stop and replan (or report external wait) at 24h instead of adding retries or lowering
  gates, and report elapsed active time vs external wait separately.
- Ship sanitized calibration guidance referencing aggregate historical patterns (HOA, Symmetry,
  ghcp review tails) that clearly distinguishes observed data from assumptions and contains zero
  private material.
- Wire real mechanical dispatch/budget guards in `skills/gdd/gdd/scripts/` (`gdd_stage.py`,
  `gdd_plan.py`, `gdd.py`, `delivery-state.py`) so predicted >24h goals fail closed as not ready and
  cycle elapsed vs external wait is tracked/surfaced cleanly using real parsers.

## Provisional Acceptance & Non-Goals

- **Provisional judging artifacts:** updated `define-goal/SKILL.md` + `references/cycle-calibration.md`,
  real parser & dispatch guard unit tests (positive + must-fail controls for oversized `>24h` goal
  refusal, provisional refusal, elapsed vs external wait separation), and green `.harness/check.py`.
- **Non-goals:** replacing Two-Rhythm Cadence across `gdd` / `gdd-consolidate` modes (Goal 0013),
  fresh-context multi-arm LLM trials (Goal 0014).
- **Revalidation before activation:** verify `define-goal` consumes `core-design` cleanly in
  `.harness/contract_graph_registry.yaml` without breaking standalone goals.
