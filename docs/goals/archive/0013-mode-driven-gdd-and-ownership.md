# Goal 0013 — Mode-Driven GDD (`Explore`/`Design`/`Deliver`/`Learn`), Signal Interrupts & Neighbor Ownership

Status: completed (PR #280, fd00590)
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: 0011, 0012
Core Design: [`docs/core-design.md`](../../core-design.md)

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

## Material Scope & Non-Goals

- **Non-goals:** fresh-context LLM behavioral trial runs (Goal 0014), adding new orchestration
  frameworks or mandatory forms/scores.

## Done when

1. **Observable pass condition:** Two-Rhythm Cadence and old 12h/tier-only sizing prose are retired
   across `skills/gdd/gdd/`, `skills/gdd/gdd-consolidate/`, stage templates, runtime scripts,
   manifests, and bilingual docs, replaced by evidence-driven `Explore`, `Design`, `Deliver`,
   `Learn` modes with 3 signal interrupt levels, defect-family classification, no reset-by-handoff
   round-cap/nonconvergence enforcement, and explicit neighbor ownership.
2. **Judging artifacts:**
   - `skills/gdd/gdd/SKILL.md` (<= 120 lines per R8, revision bumped) + new
     `skills/gdd/gdd/references/modes-and-signals.md` + updated phase refs (`00-contract.md`,
     `03-simplify-apply.md`, `04-review-fix.md`), stage templates (`review.md`, `fix.md`),
     `skills/gdd/gdd-consolidate/SKILL.md` + `scripts/batch_audit.py`, `docs/development-paradigm*.md`,
     `README*.md`, `.harness/generate_manifests.py`, regenerated manifests/`llms.txt`/`index*.md`.
   - Runtime support in `skills/gdd/gdd/scripts/nonconvergence.py` distinguishing repeated finding
     families vs distinct new defects, carrying defect taxonomy & interrupt level in refusal payloads,
     and preventing round/nonconvergence resets via handoff without audited `oracle-reopen`.
   - Passing unit tests in `tests/test_gdd_nonconvergence.py`, `skills/gdd/gdd/scripts/tests/test_verdict_matrix.py`,
     `mutate_verdict_matrix.py`, and all `.harness` static + revision checks.
3. **Must-fail controls:**
   - Repeated same-family failure triggers `repeated_failure` (`NONCONVERGENT`), whereas two
     genuinely separate non-repeating defects across rounds do NOT falsely trigger `repeated_failure`.
   - Premise/oracle drift emits `interrupt_level: "immediate_pause_affected"` while non-premise
     stalls emit `"checkpoint_surface"`.
   - Zero remaining live Two-Rhythm Cadence or "every 1-2 days" calendar-cadence prescriptions
     outside historical archives/changelogs.
