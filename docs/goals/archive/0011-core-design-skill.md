# Goal 0011 — Portable `core-design` Skill & Catalog Integration

Status: completed (PR #278, 8151953)
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../../core-design.md)

## Purpose & Intended Advance

Add `core-design` (`skills/gdd/core-design/`) as a first-class, portable, default-visible HOA
entry skill acting as an active AI product and engineering design partner. It handles vague ideas,
technical proposals, and existing product evolution; adapts to demonstrated expertise; proactively
surfaces product blind spots; challenges the original problem (including reframing or not building);
brings actual usage/research evidence, analogies, inversion, materially distinct alternatives, and
trade-offs; and iterates through concrete low-cost artifacts (`artifact -> reaction -> revised design`)
such as interactive UI/vision prototypes, journeys, CLI prototypes, simulations, or technical spikes
instead of questionnaires.

Experiments remain isolated, reversible, free of real data/external side effects, and never silently
promote prototype code. Independent multi-model design exploration is strictly explicit opt-in
(default: current-model creativity and self-challenge) while never weakening mandatory independent
delivery review. The skill maintains a progressive living design document (`docs/core-design.md` or
project convention) tracing pain -> outcomes -> behavior -> decisions -> invariants -> verification
-> capabilities while separating stable principles/commitments/invariants from revisable decisions,
hypotheses, opportunities, open questions, and shipped reality.

## Material Scope & Non-Goals

- **In scope:**
  - `skills/gdd/core-design/SKILL.md` (<= 180 lines, <= 16,384 bytes, model-visible description <= 350
    chars, `metadata.kind: "entry"`, `produces: "core-design"`), `agents/openai.yaml`, and focused
    one-level `references/` (`prototyping-and-spikes.md`, `living-design-contract.md`,
    `challenge-and-alternatives.md`).
  - Contract graph registration (`.harness/contract_graph_registry.yaml` terminal/consumer wire-up),
    catalog/manifest/index/packaging updates (`pyproject.toml`, `src/hoa_cli/personal/skillfile.py`,
    `.harness/generate_index.py`, `.harness/generate_manifests.py`, `evals/trigger-cases.json`,
    `tests/hoa_cli/test_personal.py`, `.harness/tests/test_wheel_packaging.py`,
    `evals/test_judge_trigger_evals.py`, `README.md`, `README.zh-CN.md`, `docs/architecture.md`,
    `docs/architecture.zh-CN.md`, regenerated `index.md`, `index.zh-CN.md`, `llms.txt`, plugin
    manifests).
  - Clear ownership boundaries distinguishing `core-design` from `grilling`, `spec-convergence`,
    `codebase-design`, `define-goal`, `reverse-align`, and `Reflect`.
- **Non-goals (out of scope for Goal 0011):**
  - Rewriting `define-goal` sizing/rolling-wave rules (Goal 0012).
  - Replacing Two-Rhythm Cadence in `gdd` / `gdd-consolidate` runtime and docs (Goal 0013).
  - Running fresh-context multi-arm LLM behavioral trial suites (Goal 0014).
  - Modifying PR #277 (`pleco`) or any personal `~/.config/hoa` / user install.

## Done when

1. **Observable pass condition:** `skills/gdd/core-design/` is a valid, complete, portable,
   default-visible HOA skill packaged in the canonical 6-skill base (`core-design`, `define-goal`,
   `gdd`, `hoa-skill-create`, `spec-convergence`, `verification-probes`) with zero privacy leaks,
   valid contract graph, regenerated manifests/indexes, trigger cases (positive + near-miss
   distractors), and passing wheel packaging + personal composer tests.
2. **Judging artifacts:**
   - `.venv/Scripts/python.exe .harness/check.py` exits `0` across all `core` and `evals` checks
     (including `public-privacy`, `frontmatter`, `contract-graph`, `skill-links`, `skill-hygiene`,
     `doc-hygiene`, `catalog-index`, `manifests`, `ruff-lint`, `ruff-format`, `eol`, `trigger-evals`,
     `pytest-core`, `pytest-evals`).
   - `.venv/Scripts/python.exe .harness/version.py check-revisions` exits `0`.
   - `.venv/Scripts/python.exe -m pytest .harness/tests/test_wheel_packaging.py tests/hoa_cli/test_personal.py evals/test_judge_trigger_evals.py` exits `0`.
3. **Must-fail controls:**
   - Removing `core-design` from `evals/trigger-cases.json` causes `evals/run_trigger_evals.py` to
     fail (proving default-visible coverage gate catches missing trigger cases).
   - Exceeding the 350-char visible description cap or breaking a `references/` link causes
     `check_frontmatter.py` / `check_skill_links.py` to fail.
   - `hoa personal init` in a temporary directory from the wheel/repo resolves `core-design` cleanly
     and fails closed when an unknown capability is requested.
4. **Stop & report rules:** Stop immediately if any existing check fails for an unexplained reason,
   if an invariant conflicts with `docs/core-design.md`, or if active work approaches the 1-day
   ceiling. Record elapsed active time vs external wait separately.
