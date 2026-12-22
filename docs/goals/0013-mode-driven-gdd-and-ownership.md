# Goal 0013 — Mode-Driven GDD (`Explore`/`Design`/`Deliver`/`Learn`), Signal Interrupts & Neighbor Ownership

Status: provisional — revalidate against Goal 0012 before activation
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: 0011, 0012
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

Replace Two-Rhythm Cadence throughout the actual GDD system (`skills/gdd/gdd/`,
`skills/gdd/gdd-consolidate/`, stage templates, runtime scripts, schemas, manifests, tests, and
docs) with flexible **`Explore`, `Design`, `Deliver`, `Learn`** modes driven by uncertainty and
evidence — never a mandatory sequential workflow or calendar — while preserving the strict delivery
pipeline, mechanical checks, authority boundaries, and exact-head gates.

Key capabilities:
- Natural checkpoints and evidence signals (recurrence, cost/overruns, shared churn, disproved
  assumptions, feedback) with 3 explicit interrupt levels: quietly retain ordinary ideas, surface
  material evidence at natural checkpoints, immediately pause only affected work when a premise
  breaks. A signal is never authorization.
- Defect/failure taxonomy distinguishing implementation defects, missing contracts, scope expansion,
  and inherited debt; never deferring real regressions.
- No reset-by-handoff on 2 failed rounds or stricter nonconvergence stop: analyze root cause/family
  and evidence in `nonconvergence.py` / `gdd.py`, choose redesign, reslice, clarify, justified
  retry, or abandon within authority.
- Audited ownership across `core-design`, `grilling`, `spec-convergence`, `codebase-design`,
  `gdd-consolidate`, `reverse-align`, `rethink_premise`, and `Reflect` (`hoa mirror` / `hoa-retro`),
  reusing rather than duplicating while preserving standalone uses and keeping simple fixes direct.
- Complete retirement of contradictory Two-Rhythm Cadence and old 12h/tier-only sizing prose across
  skills, prompts, scripts, schemas, manifests, tests, and bilingual docs.

## Provisional Acceptance & Non-Goals

- **Provisional judging artifacts:** zero contradictory Two-Rhythm Cadence references across live
  repo files; updated `gdd/SKILL.md` (<= 120 lines per R8), phase references, stage templates,
  `gdd-consolidate/SKILL.md`, `nonconvergence.py` / `gdd.py` tests (repeated finding family vs
  separate defects, interrupt levels, no round-cap reset via handoff), green `.harness/check.py`
  and `gdd-mutate-verdict-matrix`.
- **Non-goals:** fresh-context LLM behavioral trial runs (Goal 0014), adding new orchestration
  frameworks or mandatory forms/scores.
- **Revalidation before activation:** confirm compatibility with Goal 0012's dispatch guards and
  cycle-time reporting.
