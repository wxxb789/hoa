# Goal 0014 — Fresh-Context Behavioral Trials, Prototype Iteration & Isolated Install Smoke

Status: completed
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: 0011, 0012, 0013
Core Design: [`docs/core-design.md`](../../core-design.md)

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

## Done when & Completion Evidence

- **Judging artifacts:**
  - Checked-in trial & counterexample fixture spec: [`evals/trial_specs/core-design-gdd-modes-trials.json`](../../../evals/trial_specs/core-design-gdd-modes-trials.json)
  - Recorded behavioral evidence report: [`evals/results/2026-12-22-core-design-gdd-modes.md`](../../../evals/results/2026-12-22-core-design-gdd-modes.md)
  - Automated isolated install smoke test: [`tests/test_north_star_gdd_install.py`](../../../tests/test_north_star_gdd_install.py) (named `test_core_design_gdd_trials.py` until 2026-12-30)
- **Non-goals:** modifying personal `~/.config/hoa`, touching PR #277, or releasing.
