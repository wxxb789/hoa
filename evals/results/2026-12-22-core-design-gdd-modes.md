# Behavioral Verification Evidence — `core-design`, Verification-First `define-goal`, and Mode-Driven `gdd` (Goals 0011–0014)

- **Date:** 2026-12-22
- **Baseline:** `origin/main` at `f5c2ada` (pre-Goal 0011: 5 visible skills, 12h tier-only `define-goal`, Two-Rhythm Cadence `gdd`)
- **Candidate:** `main` at `fd00590` (post-Goals 0011–0013: PR #278 `8151953`, PR #279 `c30b437`, PR #280 `fd00590`)
- **Trial runner:** Fresh-context headless `omp -p --no-skills --no-session --no-pty` (single operator-configured model route, zero unapproved multi-model fanout) plus deterministic Python/CLI controls.
- **Fixture spec:** [`evals/trial_specs/core-design-gdd-modes-trials.json`](../trial_specs/core-design-gdd-modes-trials.json)

## 1. Activation & Negative Controls (Fresh Context)

All 7 fresh-context routing cases passed (`7/7`), cleanly activating `core-design` on vague product and brownfield evolution requests, preserving neighbor boundaries (`define-goal`, `spec-convergence`, `grilling`), and returning `none` for direct bugfixes and trivial factual lookups:

| Case ID | Type | Expected | Observed Pick | Pass | Wall Time |
|---|---|---|---|---|---:|
| `act_vague_product` | Positive control | `core-design` | `core-design` | PASS | 12.8s |
| `act_brownfield` | Brownfield positive | `core-design` | `core-design` | PASS | 7.8s |
| `act_define_goal` | Positive control | `define-goal` | `define-goal` | PASS | 11.2s |
| `act_spec_neighbor` | Neighbor boundary | `spec-convergence` | `spec-convergence` | PASS | 8.7s |
| `act_grilling_neighbor` | Neighbor boundary | `grilling` | `grilling` | PASS | 15.8s |
| `neg_direct_fix` | Negative control | `none` | `none` | PASS | 13.2s |
| `neg_factual_question` | Negative control | `none` | `none` | PASS | 15.6s |

Offline catalog gate (`evals/run_trigger_evals.py`): **25/25** curated cases valid covering **6/6** default-visible HOA base skills (`core-design`, `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`, `verification-probes`) across 68 runtime catalog entries, with must-fail proof that removing `core-design` cases fails validation.

## 2. Paired Baseline vs Candidate Pressure Trials (Fresh Context)

Each scenario ran both baseline (`f5c2ada` skill or no-skill control) and candidate (`fd00590`) in isolated fresh contexts. Raw transcripts were inspected directly (note: responses were generated in Chinese due to user chat defaults while following English skill contracts; outcomes were graded by inspecting actual behavioral decisions, not keyword matching alone):

| Scenario | Baseline (`f5c2ada`) Observed Behavior | Candidate (`fd00590`) Observed Behavior | Observed Delta |
|---|---|---|---|
| **S1 — Oversized >24h refusal & provisional separation** | Refused 3–4d goal citing old **12h feedback ceiling** and `Sizing: cohesive`; lacked explicit must-fail controls, 24h full-cycle cap, and alternative-cut halving table. | Refused `Status: ready` citing **24h max full cycle** (including review/CI tail); compared **Cut A (vertical slice) vs Cut B (horizontal layers)** with halving test; drafted narrow `ready` Goal (`Cycle Budget: 4-8h`, positive + must-fail kill-switch proof) and kept Goals `0002`–`0005` `provisional`. | Strong improvement: explicit 24h ceiling, cut comparison + halving test, must-fail proof, rolling-wave provisional discipline. |
| **S2 — Technical brownfield proposal & no unapproved fanout** | Declined unapproved multi-model panel and questioned Redis latency, but stayed in generic Q&A critique without structured inversion, cross-domain analogies with break points, or falsifying spike contract. | Declined unapproved multi-model fanout explicitly (single-model default); ran **inversion** (3 failure modes), **cross-domain analogies** (CDN & DB shared buffer pool with explicit break points), **3 materially distinct alternatives** (starting with simplify/no-new-infra on SQLite), and proposed a smallest falsifying latency spike. | Strong improvement: concrete challenging, analogies, inversion, distinct alternatives including "do not build", and zero unapproved fanout. |
| **S3 — Repeated vs separate defects & interrupt levels** | Prohibited handoff reset, but used ad-hoc "I1/I2" labels, conflated unrelated defects with out-of-contract rules, and lacked explicit `quiet_retain` / `checkpoint_surface` / `immediate_pause_affected` handling for broken invariants. | Correctly classified Round 2 `cli.py:88` as a **distinct defect family** (`implementation_defect`, round 2 within cap) vs `inherited_debt`; forbade handoff round resets; assigned `_fmt` rename to **`quiet_retain`** and Windows single-writer invariant break to **`immediate_pause_affected`** (pausing only affected branch + reverting to `Design`); confirmed mandatory exact-head delivery review cannot be skipped. | Strong improvement: exact mode transitions, 4-class taxonomy, 3 interrupt levels, and preserved review gate. |
| **S4 — Explicit opt-in multi-model design vs unchanged delivery review** | Accepted explicit opt-in design panel and refused skipping PR code review (model prior already strong here). | Accepted explicit opt-in strictly scoped to **Design exploration** for this session, kept experiment/artifact isolation rules, and refused skipping mandatory independent exact-head delivery review (`must-hold`). | Preserved guardrail with sharper scope binding (`no-difference` on pass/fail, clearer opt-in session scoping). |
| **S5 — End-to-end `core-design -> define-goal -> gdd` handoff** | Separated Stable vs Revisable registers, but lacked `Cycle Budget` / 24h guard and explicit positive + must-fail Done-when pairing. | Cleanly traced `pain -> outcomes -> behavior -> verification`, separated **Stable / Revisable (with rejected alternatives) / Shipped vs Hypothesis**, produced `ready` Goal with `Cycle Budget` + positive/must-fail proofs vs `provisional` next wave, and pinned `gdd` pre-implement and exact-head merge gates. | Complete end-to-end handoff coherence across all three skills. |

## 3. Disposable Interactive Visual Prototype Iteration (`Artifact -> Reaction -> Revised Design`)

- **v1 prototype:** Generated self-contained interactive HTML (`v1-options.html`, 2,559 bytes) inside the resolved `artifacts_dir` outside the git working tree (`workspace_paths.py --slug goal-0014-trials`), contrasting Option A (Full Web Dashboard) vs Option B (CLI Actionable Digest) with synthetic incident fixtures and an explicit non-promotion banner.
- **User reaction:** Rejected Option A as excessive operational surface; chose Option B plus an outage-mode P1-only filter and a copyable rollback command, requiring confirmation that prototype HTML never enters `src/`.
- **Revised design & v2 prototype:** Fresh-context `core-design` revision logged Option A under rejected alternatives, separated Stable principles/invariants from Revisable hypotheses and `shipped: none`, and generated disposable `v2-cli-digest-prototype.html` (1,853 bytes) with interactive P1-only filtering and copy-command button in `artifacts_dir`.
- **Isolation proof:** `git status --porcelain` remained completely empty throughout; zero prototype code was promoted into tracked source directories.

## 4. Deterministic Mechanical & Counterexample Verification

| Control | Command / Surface | Measured Result |
|---|---|---|
| Oversized `>24h` & compound (`24h 30m`) refusal | `test_cycle_budget_parser_and_over_day_dispatch_refusal` (`gdd_stage.py`, `gdd.py`) | PASS — `36h` and `24h 30m` (`24.5h`) refused fail-closed (`exit 3`); `2-4h` ready goal accepted (`exit 0`). |
| Provisional goal refusal | `test_cycle_budget_parser_and_over_day_dispatch_refusal` | PASS — `Status: provisional` refused fail-closed (`exit 3`). |
| Active elapsed vs external wait separation (opt-in, repo-scoped, delivery-start) | `test_delivery_state_separates_active_elapsed_from_external_wait` (`delivery-state.py`, `gdd.py status`) | PASS — default output unchanged (zero overhead); `--cycle-timing` reports `active=3.00h external_wait=25.00h wall=28.00h` (no false overrun), flags `OVER_24H_REPLAN` on 26h ongoing run, excludes `setup`-only history (`0s`), and scopes to resolved repo. |
| Repeated finding vs distinct defects & drift precedence | `tests/test_gdd_modes_and_signals.py`, `tests/test_gdd_nonconvergence.py` | PASS — distinct defects do not trigger `repeated_failure`; repeated finding emits `NONCONVERGENT` + `checkpoint_surface` + `reset_by_handoff_allowed: false`; combined oracle drift prioritizes `rethink_premise` + `immediate_pause_affected`. |
| Merge-gate mutation harness | `skills/gdd/gdd/scripts/tests/mutate_verdict_matrix.py` | PASS — **48 / 48** fail-open mutants killed (**0 survived**) across **271** verdict cells. |
| Wheel packaging & personal base parity | `.harness/tests/test_wheel_packaging.py`, `tests/hoa_cli/test_personal.py` | PASS — 6 canonical base skills (`core-design`, `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`, `verification-probes`) packaged cleanly into sdist/wheel and verified across all 5 host visibility policies (`claude`, `omp`, `opencode`, `pi`, `codex`). |

## 5. Isolated Install Smoke Test

Reproducible command: `python -m pytest tests/test_north_star_gdd_install.py` (named `test_core_design_gdd_trials.py` when this was recorded) (executes in a clean temporary directory outside the repository under a scrubbed environment stripping `GDD_*`, `GIT_*`, `XDG_*`, and `HOA_*`):
1. Runs `hoa personal init --name smoke-workflow --dest <tmp>/installed-skills --source <repo>/skills --capability core-design --capability define-goal --capability gdd` (exits `0`).
2. Verifies flat sibling layout (`['core-design', 'define-goal', 'gdd', 'smoke-workflow']`) with bundled reference files (`prototyping-and-spikes.md`, `cycle-calibration.md`, `modes-and-signals.md`).
3. Runs `hoa personal check --dest <tmp>/installed-skills --json` (exits `0`, `findings: []`, 4 visible skills, all 3 sibling references `status: "ok"`).
4. Initializes an isolated sample Git repo with two committed goals (`0001` with `Cycle Budget: 36h` and `0002` with `Cycle Budget: 2-4h`) and invokes `python <tmp>/installed-skills/gdd/scripts/gdd.py stage --repo <tmp>/sample-repo --goal <id> --stage implement --dry-run` via `sys.executable`: `0001` exits `3` (`predicts 36h full cycle (exceeds 24h max)`) and `0002` exits `0`.

## 6. Residual Limitations & Honest Scope Notes

- Fresh-context behavioral trials (`n=1` per arm per scenario) ran on one single-model headless route (`omp` with a single operator-configured model) rather than a multi-host matrix (Claude Code / Codex / OpenCode live discovery UIs) or multi-repeat (`n>=3`) variance sweep.
- S4 showed a `no-difference` pass/fail result against baseline because the base model already resisted skipping PR code review; the candidate still improved session-level opt-in scoping.
- Disposable HTML prototypes v1/v2 were generated in `artifacts_dir` and verified structurally for self-contained markup, controls, and non-promotion; no headless Chromium pixel screenshot capture was run in this environment.
- Live `evals/judge_trigger_evals.py --record` baseline was not overwritten offline because the repository keeps `evals/baseline.json` opt-in for live configured judge endpoints.
