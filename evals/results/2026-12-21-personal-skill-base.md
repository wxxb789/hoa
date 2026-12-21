# Personal skill base — Goal 0001 evidence

Date: 2026-12-21 · Baseline: `ef106b7` · Contract:
[Goal 0001](../../docs/goals/archive/0001-personal-skill-base-and-composition.md) ·
Plan: [implementation plan](../../docs/plans/2026-12-21-personal-skill-base-plan.md)

## Measured footprint (before → after)

The baseline was captured before any edits using the same visibility definition as
`hoa personal discover --source skills`; final values come from that command and
`tests/hoa_cli/test_personal.py::test_default_lean_catalog_and_footprint`.

| Metric | Baseline | Final | Delta |
|---|---:|---:|---:|
| Curated HOA skills | 43 | 43 | 0 |
| Model-visible HOA skills | 36 | 5 | -31 |
| Hidden HOA skills | 7 | 38 | +31 |
| Visible description characters | 10,013 | 1,278 | -8,735 |
| Visible name + description characters | 10,568 | 1,343 | -9,225 |
| Estimated visible tokens (`ceil(chars/4)`) | 2,504 | 320 | -2,184 |
| Trigger cases (`evals/trigger-cases.json`) | 56 | 22 | -34 |
| `evals/baseline.json` | present (56 cases) | absent pending live `--record` | removed |

Final visible base: `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`,
`verification-probes`. Host-visible names are identical on Claude/OMP/Pi/Codex. All other 38 skills
carry `disable-model-invocation: true` and `agents/openai.yaml` with
`policy.allow_implicit_invocation: false`.

## Done-when evidence

| Clause | Green command / test | Result | Proof |
|---|---|---|---|
| 1. Default-lean catalog & manifests | `pytest tests/hoa_cli/test_personal.py::test_default_lean_catalog_and_footprint tests/hoa_cli/test_personal.py::test_generated_docs_and_manifests_reflect_default_lean_state`; `evals/run_trigger_evals.py`; full gate | exit 0; 22/22 offline cases valid; full gate PASS | exact 5 visible / 38 hidden, sidecar parity, no `user-invocable: false`, footprint 5 / 1,278 chars, generated docs/manifests/llms/index, 22 trigger cases (hidden distractors only, no hidden `must_pick`), baseline absent |
| 2. Fresh setup standalone offline | `pytest tests/hoa_cli/test_personal.py::test_personal_init_standalone_offline_and_harness_checks` | exit 0 (test) | Temp scratch host with no history/network: valid `SKILL.md`, frontmatter, `../cap/SKILL.md` links, must-hold rules before links, manifest/block hashes, lexical+physical closure, repo `check_frontmatter`/`check_skill_links`/`check_contract_graph` clean; idempotent rerun byte-identical; foreign name collision fails closed |
| 3. Host discovery & policy parity | `pytest tests/hoa_cli/test_personal.py::test_host_policy_parity_and_expanded_discovery tests/hoa_cli/test_personal.py::test_composed_path_loading_and_non_trigger_controls` | exit 0 (tests) | Claude/OMP/Pi frontmatter + Codex sidecar visibility parity on scratch hosts; `discover --enable ghc-search` un-hides only selected skill in dest while source tree hash unchanged; composed route loads `alpha-cap` + hidden `hidden-cap` via `../` links and non-trigger prompt yields no match |
| 4. Edit preservation, graph safety & reversible loop | `pytest tests/hoa_cli/test_personal.py::test_personal_update_preserves_user_edits_and_is_idempotent tests/hoa_cli/test_personal.py::test_graph_fail_closed_collisions_cycles_missing_and_visibility tests/hoa_cli/test_personal.py::test_proposal_preview_adoption_rollback_and_recurrence` | exit 0 (tests) | User block edits preserved and hashes refreshed; preview writes nothing; apply snapshots; rerun unchanged; add-capability preview/apply; rollback restores byte-identical files + manifest state; collisions (directory + declared name), reference cycle (`cycle-a -> cycle-b -> cycle-a` and self-cycle), missing sibling, linked-root lexical/physical `broken sibling closure`, and Codex leak all fail closed with paths; proposal validation/preview/apply/rollback and recurrence count |
| 5. Must-fail controls | `pytest tests/hoa_cli/test_personal.py::test_proposal_must_fail_controls tests/hoa_cli/test_personal.py::test_graph_fail_closed_collisions_cycles_missing_and_visibility` | exit 0 (tests) | Codex leak fails when sidecar missing; missing sibling and self-cycle fail propose with paths and no write; hard-negative false trigger fails validate/apply with no file/manifest change; silent overwrite of user-edited block fails without `--adopt` and succeeds only with `--adopt`, then rolls back byte-identically |
| 6. Clean repo gate | `python .harness/check.py` from the repo root with the repository venv (default `core` + `evals`; host environment adjustments below) | exit 0; 20 passed, 0 failed, 1 skipped (`skill-revisions`, not a pull_request event); `GATE: PASS (partial: skill-revisions)` | `pytest-core` 1188 passed / 10 skipped; `pytest-evals` 185 passed / 1 skipped / 16 subtests; trigger-evals 22 cases, 5/5 visible HOA covered, 67 runtime catalog skills; skill hygiene 43 skills, visible frontmatter 1,343/12,000 bytes across 5; doc hygiene 38 docs; ruff 14 files; EOL 1,058 tracked files; privacy OK; gitleaks 1,099 files |

## Must-fail and negative-control details

- Hidden skill without `agents/openai.yaml` `allow_implicit_invocation: false` is visible on Codex
  and `hoa personal check` exits 1 naming the missing sidecar path; restoring the sidecar makes
  check exit 0.
- Composed skill with `Read ../missing-cap/SKILL.md`, cycle, or self-reference fails with
  `missing sibling dependency` / `reference cycle` diagnostics and leaves the target unchanged.
- `proposal apply` without `--apply` prints a unified diff to stdout, exits nonzero, and does not
  modify `SKILL.md` or `.hoa-skill-manifest.json`.
- Hard-negative prompt matching trigger terms is rejected by `validate` and `apply`; `weakens_gate:
  true` is rejected fail-closed before any write.

## Residual risks and limits

- The live LLM judge baseline is intentionally absent until an operator runs
  `evals/judge_trigger_evals.py --record` against an authorized endpoint; offline CI validates case
  structure and visible-base coverage only.
- Host discovery measurement is scratch-root policy simulation plus real frontmatter/sidecar
  inspection; no owner-installed host profile is touched.
- `hoa personal route` is a deterministic lexical trigger matcher (no model inference), matching
  the offline contract.
- The gate above was run with two host-environment adjustments, neither written into the repo:
  the Git for Windows MSYS `bin` directory prepended to `PATH` so bash-stub tests use MSYS bash
  instead of the Windows System32 WSL `bash.exe` shim, and `UV_DEFAULT_INDEX` set to the host's
  configured package index so `uv build --wheel` resolves the build backend through that index
  after direct `files.pythonhosted.org` fetches hit a TLS handshake failure. With the default
  shell environment, those two pre-existing environment-sensitive groups fail independently of
  this change (8 tmux stub cases + 1 wheel build case).
