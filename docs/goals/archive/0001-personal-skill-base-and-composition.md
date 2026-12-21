# Goal 0001 — Personal Skill Base, Default-Lean Discovery & Composed User Entry Skill

Status: ready
Sizing: cohesive
Prerequisite: none
Core Design: [`docs/core-design.md`](../../core-design.md)

## Purpose & Intended Advance

Turn HOA from a 36-visible-skill catalog into a **small, portable personal skill base** from which
users immediately compose and evolve their own editable entry skill — with zero historical data,
zero cloud models, and zero skill authoring knowledge.

By default, only a few HOA entry points are discoverable by models (`<= 5` visible base skills).
All other HOA skills do not advertise descriptions or get autonomously selected by default, yet
remain explicitly addressable by name and readable on demand via scoped `Read ../<skill>/SKILL.md`
references. Fresh setup creates a working, user-owned, named entry skill composed by reference to
selected base capabilities with user preferences, sharpened triggers, and conditional loading.

## Material Scope & Constraints

- **Default-lean discovery in HOA's actual catalog, manifests, CLI, and docs**:
  - Fix the default model-visible HOA personal base to exactly 5 entry skills:
    `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`, and `verification-probes`.
  - Hide all remaining non-base HOA skills using the repo's single-source-of-truth mechanism:
    `disable-model-invocation: true` in `SKILL.md` frontmatter paired with
    `agents/openai.yaml` (`policy.allow_implicit_invocation: false`) for Codex parity.
  - Keep already explicit-only workflows (`hoa-mine`, `hoa-retro`, `hoa-reckon`, `hoa-skill-audit`,
    `rubric-judge`, `rubric-tune`, `spin-breaker`) strictly explicit-only.
  - Never set `user-invocable: false`. Preserve standalone install, safety boundaries, and explicit
    authorization inside side-effecting workflows (hidden is not authorization).
  - Regenerate and verify `index.md`, `index.zh-CN.md`, plugin manifests (`.claude-plugin/`,
    `.codex-plugin/`, `.cursor-plugin/`, `package.json`, `.opencode/INSTALL.md`), `llms.txt`,
    `README.md` / `README.zh-CN.md` (including updating `CODEX_DEFAULT_PROMPTS` in
    `.harness/generate_manifests.py` so default prompts do not reference hidden skills) so the
    default-lean catalog is real across site/catalog/CLI/docs.
  - **Trigger-eval & baseline reconciliation**:
    - Trim `evals/trigger-cases.json` so `must_pick` covers 100% of the default-visible base HOA
      skills (`define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`, `verification-probes`)
      plus visible external skills and `none` (zero hidden skills in `must_pick`, satisfying R10).
    - Keep distractors within the visible catalog (or explicitly allow hidden distractors in
      `evals/run_trigger_evals.py` to match `rules/skill-composition.md` while verifying no hidden
      skill is in `must_pick`).
    - Update `evals/test_judge_trigger_evals.py` (and any test pinning formerly-visible skills such
      as `ghc-search`) to assert against the visible base skill set.
    - Remove the stale 56-case `evals/baseline.json` (which `evals/run_trigger_evals.py` permits
      when absent until an operator runs `evals/judge_trigger_evals.py --record` against a live
      judge endpoint) rather than fabricating judge records offline.
- **User-owned personal entry skill composer (`hoa personal ...`)**:
  - Fresh setup (`hoa personal init --name <slug> --dest <skills-root> ...`) immediately produces a
    valid, editable, user-owned `SKILL.md` (+ optional `agents/openai.yaml` and
    `.hoa-skill-manifest.json`) in a standalone or scratch host root without historical data,
    cloud models, or manual skill authoring.
  - Composes **by reference** (`Read ../<capability>/SKILL.md`, one level deep, conditional loading
    clauses, must-hold rules kept in the user's parent skill) following `hoa-skill-create`
    (`references/compose.md`) and `writing-for-agents` guidance.
  - Because installed host roots are flat (`<skills-root>/<name>/`), `hoa personal init` validates
    flat-sibling `../<capability>/SKILL.md` closures (both lexical and physical per
    `hoa-skill-create/references/compose.md`), while curated `skills/<category>/` continues to obey
    `.harness/checks/check_skill_links.py`'s same-category rule.
  - Preserves user edits via explicit user-owned block markers and content hashes; supports
    idempotent re-runs, opt-in expanded discovery / migration of existing skills
    (`hoa personal discover`, `hoa personal update --preview/--apply`, `hoa personal rollback`),
    and reversible snapshots.
  - Graph & safety checks: detects name collisions, reference cycles, missing sibling dependencies,
    broken `../` closures, and host visibility mismatches (`disable-model-invocation` vs
    `agents/openai.yaml`).
- **Evidence-backed reflection proposal & safe skill-edit loop (local, offline-capable)**:
  - `hoa personal propose` / `validate` / `apply` / `rollback`: consumes `hoa.proposal.v1` JSON
    records (defined in `docs/core-design.md`, carrying `positive_examples`, `hard_negatives`,
    `evidence_refs`, `data_origin`, and `weakens_gate: false`), validates trigger/composition rules,
    previews a unified diff, requires explicit adoption (`--apply`), preserves a rollback snapshot,
    and records adoption + recurrence tracking metadata locally. No silent rewrites.
- **Host discovery verification (isolated scratch hosts only — never touch owner install)**:
  - Measure visible footprint before vs after (skill count and total description character/token
    footprint).
  - Verify actual host discovery policy semantics across Claude/OMP/Pi (`disable-model-invocation`)
    and Codex (`agents/openai.yaml` `allow_implicit_invocation: false`), including invoking real
    host discovery inspection or isolated scratch host directories where available, and verify
    invocation of composed paths plus non-trigger controls.
- **Zero personal data**: no host paths, personal names, private repo names, or personal model IDs.

## Out of Scope

- Passive cost–quality Mirror and usage/price accounting (Goal `0002`).
- Native decision model endpoint changes or new cloud providers (Goals `0003`–`0006`).
- Modifying the operator's personal installed skills, `~/.agents`, `~/.config/hoa`, or private repos.

## Done When

1. **Default-lean catalog & manifests**: Default visible HOA skills equal the exact 5-skill base (`define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`, `verification-probes`), with `disable-model-invocation: true` + `agents/openai.yaml` on all other 38 HOA skills. Measured visible catalog footprint drops materially from the baseline 36 visible skills (10,013 description chars) and is recorded in the final report. `index.md`, `index.zh-CN.md`, plugin manifests, `llms.txt`, `README.md`, and `evals/trigger-cases.json` reflect the exact default-lean state (stale 56-case `evals/baseline.json` removed pending live `--record`) and pass `.harness/check.py` (default `core` + `evals` groups).
2. **Fresh setup works standalone offline**: Running `hoa personal init` into an empty temporary scratch host directory (with zero history, zero network, zero cloud models) creates a valid, editable, named user entry skill composed by reference to selected HOA capabilities, passes frontmatter/composition/flat-sibling link checks, and cleanly resolves its `../` sibling closure.
3. **Host discovery & policy parity verified**: Automated tests against isolated scratch host roots prove (a) default-visible vs hidden discovery under Claude/OMP/Pi frontmatter rules AND Codex `agents/openai.yaml` policy rules, (b) opt-in expanded discovery/migration surfaces selected skills without mutating upstream HOA skills, and (c) composed path loading + non-trigger controls behave as specified.
4. **Edit preservation, graph safety & reversible reflection loop**: Automated tests prove:
   - Re-running `hoa personal update` preserves user-edited sections intact and is idempotent.
   - Collisions, cycles, and missing dependencies fail closed with exact diagnostic paths.
   - Proposing a skill change validates positive examples and hard negatives, emits a diff preview without writing until `--apply`, supports `rollback` back to byte-identical pre-edit state, and tracks recurrence metadata.
5. **Must-fail controls**: Tests include explicit negative controls that fail when (a) a hidden skill lacks matching `agents/openai.yaml` `allow_implicit_invocation: false` (Codex leak), (b) a composed skill introduces a reference cycle or missing sibling, (c) a silent overwrite attempts to clobber a user-edited block without explicit adoption, or (d) a hard-negative example falsely triggers a proposed change.
6. **Clean repo gate**: `uv run --locked python .harness/check.py` (or the verified equivalent with all checks) passes on the final tree with zero new privacy, frontmatter, link, ruff, or EOL violations.

Stop and report immediately if a required host binary or repo contract creates an unresolvable
conflict with existing CI gates. Take reversible defaults for minor CLI flag names and report them
explicitly. End with a structured report pairing every Done-when clause with its exact command and
observed output.
