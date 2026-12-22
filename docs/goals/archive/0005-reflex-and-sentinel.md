# Goal 0005 — Reflex Action-Relevant Retrieval & Skill Selection with Abstention & Sentinel Guard

Status: provisional — refine before activation
Sizing: cohesive
Prerequisite: 0001, 0003, 0004
Core Design: [`docs/core-design.md`](../../core-design.md)

## Purpose & Intended Advance

Deliver **Reflex** (action-relevant preference/vaccine retrieval and skill selection with calibrated
abstention) and **Sentinel** (mechanical-pre-triggered drift, spin, verification-gap, review
convergence, and escalation guard) as composable local-first capabilities that stay silent by
default when nothing is wrong and never act as final authority over deterministic gates.

## Intended Scope (Provisional)

- **Reflex (`hoa reflex ...`)**:
  - Action-relevant retrieval over scoped Learn preferences (Goal `0004`) and the user's composed /
    installed skill catalog (Goal `0001`), respecting `disable-model-invocation: true` boundaries.
  - Two-stage progressive selection with explicit **abstention** (empty result below threshold or on
    ambiguous margin; bounded token budget `<= 300` tokens for context hints).
  - Works deterministically offline (BM25 + scope/stack matching + hard-negative exclusion) and
    optionally uses a configured native decision model endpoint for semantic ranking + abstention.
- **Sentinel (`hoa sentinel ...`)**:
  - Cheap deterministic pre-triggers (repeated error signature, long read streaks, out-of-scope
    diff touches, missing verification commands, non-converging review rounds) — zero cost during
    normal progress.
  - Structured triage classifying `on_track`, `spin`, `drift` (`unasked_hardening`,
    `scope_creep`, `unconfirmed_assumption`), `verification_gap`, `review_non_convergence`, and
    `escalation` recommendation (`stay_silent`, `nudge`, `invoke_spin_breaker`,
    `invoke_reverse_align`, `escalate_human`).
  - Integrates with GDD stage/review state and `spin-breaker` / `reverse-align` without duplicating
    their ownership or acting as a final merge authority (#171).

## Provisional Basis for Acceptance & Refinement Needed Before Activation

- Refine abstention calibration thresholds, negative-control prompt sets, and Sentinel pre-trigger
  definitions against Goals `0001` and `0004`.
- Must include must-fail controls proving abstention on out-of-scope/hard-negative prompts, hidden
  skill non-selection, and Sentinel refusal to act as a merge/verification substitute.
