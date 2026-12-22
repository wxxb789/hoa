# Goal 0012 — Verification-First Rolling-Wave `define-goal` & 1-Day Cycle Guards

Status: completed (PR #279, c30b437)
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: 0011
Core Design: [`docs/core-design.md`](../../core-design.md)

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

## Material Scope & Non-Goals

- **Non-goals:** replacing Two-Rhythm Cadence across `gdd` / `gdd-consolidate` modes (Goal 0013),
  fresh-context multi-arm LLM trials (Goal 0014).

## Done when

1. **Observable pass condition:** `skills/gdd/define-goal/` is rewritten for verification-first
   rolling-wave decomposition with a **1-day (24h) maximum full cycle** (2–4h typical, 8–24h
   justified, >24h refused as ready), sanitized historical cycle calibration reference, and
   mechanical runtime enforcement in `gdd_stage.py`, `gdd.py`, and `delivery-state.py` (refusing
   predicted >24h goals as not ready and separating elapsed active time from external wait).
2. **Judging artifacts:**
   - `skills/gdd/define-goal/SKILL.md` (bumped revision `"11"`, <= 180 lines, visible description
     <= 350 chars) and `skills/gdd/define-goal/references/cycle-calibration.md`.
   - Unit tests covering `goal_cycle_budget_hours()`, oversized >24h dispatch refusal, 8–24h
     justification warning/handling, provisional refusal, and elapsed vs external wait ledger
     reporting in `delivery-state.py` / `gdd.py status`.
   - All static harness checks, `version.py check-revisions`, `ruff`, `trigger-evals`, and GDD
     script tests pass.
3. **Must-fail controls:**
   - A goal file declaring `Status: completed (PR #279, c30b437)` and `Cycle Budget: 36h` (or `2d`, `1.5 days`, `25-30h`)
     is refused fail-closed by `dispatch_problems` / `gdd.py stage --stage implement`.
   - A goal file declaring `Status: provisional` is refused fail-closed.
   - External wait entries (`external_wait=...`) do not inflate reported active elapsed time.
