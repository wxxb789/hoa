# Personal skill base — Goal 0001 evidence

Date: 2026-12-21 · Baseline: `ef106b7` · Contract:
[Goal 0001](../../docs/goals/archive/0001-personal-skill-base-and-composition.md) ·
Plan: [implementation plan](../../docs/plans/2026-12-21-personal-skill-base-plan.md)

## Measured catalog footprint

The baseline used the frontmatter visibility definition of `hoa personal discover --source skills`.
The final footprint was checked by `test_default_lean_catalog_and_checkout_fallback`.

| Metric | Baseline | Final | Delta |
|---|---:|---:|---:|
| Curated HOA skills | 43 | 43 | 0 |
| Model-visible HOA skills | 36 | 5 | -31 |
| Hidden HOA skills | 7 | 38 | +31 |
| Visible description characters | 10,013 | 1,278 | -8,735 |
| Visible name + description characters | 10,568 | 1,343 | -9,225 |
| Estimated visible tokens (`ceil(description chars / 4)`) | 2,504 | 320 | -2,184 |
| Offline trigger cases | 56 | 22 | -34 |

The five default-visible skills are `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`,
and `verification-probes`. The remaining 38 carry `disable-model-invocation: true` and a Codex
sidecar with `policy.allow_implicit_invocation: false`. The stale 56-case judge baseline was
removed; a new live baseline can be recorded independently with `evals/judge_trigger_evals.py
--record`. Offline validation does not measure model routing precision.

## Verification surfaces

| Surface | Evidence command, from the checkout | Observed result |
|---|---|---|
| Personal CLI, checkout setup, graph and proposal controls | `python -m pytest tests/hoa_cli/test_personal.py -v` | 45 passed |
| CLI-only installation outside a checkout | `python .harness/tests/test_wheel_packaging.py` | 2 passed with a cached Hatchling backend in a scratch build environment; the sdist-built wheel installed offline and initialized all five byte-identical base `SKILL.md` files |
| Trigger judge contract, generated index and plugin manifests | `python -m pytest evals/test_judge_trigger_evals.py .harness/tests/test_generate_index.py .harness/tests/test_generate_manifests.py -q` | 79 passed, 57 subtests passed |
| Scoped lint | `python -m ruff check src/hoa_cli/personal src/hoa_cli/cli.py tests/hoa_cli/test_personal.py` | All checks passed |
| Catalog and repository gates | `python .harness/checks/<script>` for `check_frontmatter.py`, `check_contract_graph.py`, `check_skill_links.py`, `check_doc_hygiene.py`, and `check_public_privacy.py` | All passed; 43 curated skills, 11 graph artifacts, 38 documents scanned |
| Offline trigger cases | `python evals/run_trigger_evals.py` | 22 valid cases, 5/5 visible HOA skills covered, 67 runtime catalog skills; no live baseline recorded |

The default wheel build could not fetch the backend from the package registry due to a TLS
handshake failure. The passing run used the same build and install test, with `UV_OFFLINE=1`,
`UV_NO_BUILD_ISOLATION=true`, and `UV_PYTHON` set to a scratch environment containing the cached
backend and its dependencies. The full repository gate was not run for this verification.

## Isolated host and routing controls

The tests use scratch skills roots and real `SKILL.md` / `agents/openai.yaml` files. HOA's host
adapters apply one-level discovery for Claude, OMP and OpenCode, first-`SKILL.md` discovery per
branch for Pi, and recursive discovery plus sidecar visibility for Codex. The tests exercise
nested layout, hidden skills, and the Codex leak when a required sidecar is removed.

`hoa personal route` is an offline lexical diagnostic. The tests exercise capability-specific
load plans, lexical and physical reads, and prompts that must not select the entry. These are
observations of HOA's adapters and actual scratch file paths, not execution of Claude, OMP, Pi,
OpenCode or Codex or evidence of a model following the `Read` instructions. No owner profiles,
host settings or model endpoints are involved.

A scratch run of the README sequence matched `my-flow` and planned to read only
`verification-probes` with path status `ok` for “ship a verified change with a hermetic probe.” It also applied and
rolled back the `spec-convergence` addition and enabled `ghc-search` on a destination copy.

## Write-safety controls

- Discovery rejects source aliases, reserved workflows and invalid batches without modifying
  source or destination packages. Re-enabling the same copy is a no-op.
- Update previews validate the projected graph before any live write. A failed manifest save
  leaves tracked files and installed siblings as they were.
- Rollback verifies all snapshot data before writing. It removes only unchanged siblings
  installed by the reverted update and restores tracked files byte-for-byte.
- Proposal checks reject malformed records, false positives and attempts to alter protected
  rules. Adoption preserves ownership markers and unrelated hashes; identical active proposals
  cannot inflate recurrence counts.
