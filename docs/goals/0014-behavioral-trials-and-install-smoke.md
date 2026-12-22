# Goal 0014 — Fresh-Context Behavioral Trials, Prototype Iteration & Isolated Install Smoke

Status: provisional — revalidate against Goal 0013 before activation
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: 0011, 0012, 0013
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

Prove actual end-to-end behavior (not merely text presence) of `core-design`, rewritten
`define-goal`, and mode-driven `gdd` via reproducible fresh-context baseline vs candidate trials,
counterexample/pressure fixtures, a real disposable interactive visual prototype + feedback
iteration, and an isolated install smoke test.

Required behavioral coverage:
1. Activation and negative controls (including positive control + near-miss neighbors + simple
   direct-fix restraint).
2. End-to-end `core-design -> define-goal -> gdd` delivery handoff.
3. Real disposable interactive HTML/UI prototype + simulated user reaction -> revised design
   (isolated in scratch/artifacts, never silently promoted).
4. Technical proposal spike and brownfield product evolution cases.
5. Oversized (>1 day) goal refusal and near-term `ready` vs future `provisional` separation.
6. Repeated findings vs separate defects classification, interrupt levels (quiet retain / checkpoint /
   immediate affected-only pause), no unapproved multi-model fanout, explicit opt-in multi-model
   design exploration, and unchanged mandatory independent delivery review gates.
7. Isolated clean-directory install smoke test verifying flat sibling layout, visibility, and
   `hoa personal` / `gdd` CLI behavior.

## Provisional Acceptance & Non-Goals

- **Provisional judging artifacts:** checked-in pressure/counterexample fixtures under `evals/`,
  honest recorded evidence report in `evals/results/` with baseline vs candidate transcripts/metrics
  and observed outcomes (distinguishing measured runs from limits), isolated install smoke proof,
  and green `.harness/check.py`.
- **Non-goals:** modifying personal `~/.config/hoa`, touching PR #277 (`pleco`), or releasing.
- **Revalidation before activation:** confirm every scenario exercises the final Goal 0011–0013
  artifacts on clean `origin/main`.
