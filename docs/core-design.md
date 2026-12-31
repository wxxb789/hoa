# HOA Core Design — Personal Skill Base, Cost–Quality Mirror & Decision Model Product Series

> Enduring architectural invariants, shared contracts, and anti-drift boundaries governing the
> numbered goal series in [`docs/goals/`](goals/README.md).
>
> Baseline: `wxxb789/hoa` (`f5c2ada`, 2026-12-22; reconciled for Goals `0011`–`0014`).

## 1. Product Thesis

HOA is a **small, portable personal skill base** that users evolve into their own workflow skills,
paired with a **passive, measurable cost–quality Mirror** and an **evidence-backed Decision Model
product series** (`Mirror`, `Learn`, `Reflex`, `Sentinel`, `Discover`, `Radar`, `Evolve`,
`Time Machine`, and reusable `Decision Packs`).

Product experiences (`Mirror`, `Learn`, `Reflex`, `Sentinel`, `Discover`, `Radar`, `Evolve`,
`Time Machine`) are **capabilities and CLI/skill experiences**, NOT a mandate to explode the
top-level skill catalog with one visible skill per feature. HOA stays lean at discovery time and
grows depth inside composed user skills, opt-in CLI surfaces, and hidden on-demand capability skills.

HOA's delivery workflow operates as **evidence-driven modes (`Explore`, `Design`, `Deliver`, `Learn`)**
rather than a calendar-driven two-rhythm cadence:

- **`north-star`** turns a vague idea into a project's starting point, a short design document and
  the first goals, for any kind of project, against a seven-point outcome checklist (resources, open
  decisions, fit, reuse, checkable goals, priorities, register); it evolves an existing living Core
  Design document and uses low-cost prototypes and spikes when they settle a question faster. It
  replaced `core-design` on 2026-12-30 after a blinded benchmark (see `CHANGELOG.md`).
- **`define-goal`** performs verification-first rolling-wave decomposition into smallest meaningful,
  independently verifiable, safe-to-merge Goals sized to a **1-day maximum full cycle** (normally
  2–4h; unusual 8–24h justified; predicted >24h work refused as ready).
- **`gdd`** executes the strict delivery pipeline (`contract -> implement -> verify -> [simplify -> apply] -> review -> fix -> gates -> PR -> babysit -> merge -> reset`) with mechanical
  oracles, exact-head review/merge gates, signal-driven interrupt levels, and root-cause
  nonconvergence analysis (no handoff-based round resets).

## 2. Non-Negotiable Invariants

### 2.1 Zero-Overhead & Default-Lean Discovery
- **Only a few entry points are discoverable by default** (model-visible): the personal base entry
  points (`<= 6` visible HOA base entry points in default install / catalog profile —
  `north-star`, `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`,
  `verification-probes` — plus the user's own composed named entry skill when created).
- **Other HOA skills must not advertise even descriptions or be autonomously selected by default**,
  while remaining **explicitly addressable** by name (`/skill:<name>`, `/<name>`, `$<name>`,
  `@<name>`) and **readable on demand** via scoped `Read ../<skill>/SKILL.md` or explicit user-owned
  skill composition.
- **Explicit-only workflows stay explicit-only** (`hoa-mine`, `hoa-retro`, `hoa-reckon`,
  `hoa-skill-audit`, `rubric-judge`, `rubric-tune`, `spin-breaker` keep
  `disable-model-invocation: true` + `agents/openai.yaml` `policy.allow_implicit_invocation: false`).
- **Hidden is not authorization.** Every side-effecting step retains its own explicit confirmation
  or mechanical gate inside the workflow.
- **Zero idle overhead**: unused features incur zero runtime cost, zero extra prompt/context tokens,
  zero mandatory hooks, zero background services, zero default network calls, and zero telemetry
  exports.

### 2.2 User-Owned Skill Composition & Safe Evolution
- **Fresh setup works out of the box** with zero historical data, zero cloud models, and zero skill
  authoring knowledge: it creates a working, user-owned, editable, named entry skill composed **by
  reference** to selected HOA base capabilities with user preferences, sharpened triggers, and
  conditional loading (following `hoa-skill-create` composition and `writing-for-agents` rules).
- **Ownership boundary**: HOA never silently rewrites user-edited sections. User edits are preserved
  via explicit ownership markers/hashes; updates are idempotent, previewed as diffs, opt-in, and
  reversible (rollback).
- **Graph hygiene**: composition detects name collisions, reference cycles, missing sibling
  dependencies, and host-specific discovery conflicts (including Codex `agents/openai.yaml` vs
  `disable-model-invocation: true`).
- **Reflection-to-skill loop**: proposed changes to user skills must be evidence-backed, validated
  with positive examples and hard negatives, previewed as a diff, explicitly adopted by the user,
  reversible via rollback, and tracked for recurrence reduction.

### 2.3 Passive, Honest Cost–Quality Measurement
- **Local read-only analysis** of existing structured usage logs (OMP, Pi, Claude Code, Codex,
  Agy), GDD stage ledgers, and verified outcome records. No mandatory hooks, model calls, or prompt
  injection.
- **Complete attribution without double-counting**: attribute full task cost across parent, worker,
  stages, retries, review, and rework. Explicitly deduplicate cumulative snapshots (e.g. Codex
  `token_count` cumulative totals vs per-turn deltas), never double-count cache read/write or
  reasoning token subsets into base input/output totals.
- **Honest provenance**: separate `priced` (verified rate table with effective date/source),
  `estimated` (explicit heuristic/fallback), and `unknown` (missing usage or price). **Missing data
  is never zero.**
- **Fairness & causal discipline**: link cost to verified accepted results, independent confirmed
  unique defects by severity, regressions, first-pass success, rework, and human intervention when
  supported. Require comparable task scope, baseline, model, and quality bar before computing
  marginal tokens/spend per additional verified outcome. Report distributions (median/IQR/p90),
  sample size $n$, uncertainty, and explicit limitations. Never make causal or savings claims from
  confounded comparisons. Never auto-weaken gates.
- **Synthetic vs measured separation**: labeled synthetic scenarios (including the canonical
  10x-total-tokens-for-2-extra-verified-bugs scenario, duplicate findings, retries, zero/negative
  gains, missing usage/prices, unequal baselines) must be visibly labeled `synthetic` and never
  reported as personal measured evidence.

### 2.4 Mechanical Facts vs Native Decision Inference
- **Pure engineering facts stay mechanical** (AST, schema, git SHA, exit codes, token arithmetic,
  path/privacy boundaries, dedup hashes, CI/merge gates). Never delegate deterministic checks to a
  model.
- **No native decision model as final authority** (per HOA Issue #171): native decision inference
  ranks, routes, screens, and abstains; deterministic gates and/or raw-evidence verification own
  final acceptance and mutations.
- **No default network**: every CLI command works offline without network calls unless the operator
  explicitly configures a decision endpoint or passes provider/base-url flags. Analysis commands
  (such as `hoa mirror analyze` / `compare`) stay read-only over source logs and only write
  explicitly requested local output bundles; authoring commands (`hoa personal init/apply/rollback`)
  only write to explicitly specified local targets with reversible snapshots. No provider expansion for its
  own sake; keep existing wire APIs clean, accurate, and cache/usage-complete.
- **Public repo privacy & portability**: zero personal data, host paths, private repo names,
  personal handles, or private model IDs in tracked files. All environment values resolve via
  `CLI flag -> env var -> <repo>/.hoa/skills.* (allowlisted) -> ${XDG_CONFIG_HOME:-~/.config}/hoa/skills.* -> documented default`.
  `<repo>/.hoa/skills.*` only accepts explicitly allowlisted repo-contained layout keys (never
  endpoints, models, credentials, or arbitrary host paths).
- **Language**: public repo code, docs, commits, and PRs in English; Chinese mirrors/reports where
  the repo already maintains bilingual docs or when requested.

### 2.5 Mode-Driven GDD, Active Design & Verification-First Sizing
- **Active design before premature decomposition**: `north-star` gives the model the outcome a
  great starting point has (resources known or marked unknown, open decisions labelled with options,
  a first scope that fits the resources, reuse or not building considered, goals a third party can
  judge with a counterexample each, ordered priorities, and the person's register) and leaves the
  method to the model; a blinded benchmark found this beat both prescribed process skills and plain
  prompting. Prototypes stay isolated and reversible and are never silently promoted, and any
  independent multi-model design exploration needs explicit owner opt-in (zero unapproved fanout;
  mandatory independent delivery review remains non-negotiable).
- **Verification-first rolling-wave Goals**: one ready Goal is the smallest meaningful,
  independently verifiable, safe-to-merge advance with positive and must-fail controls and no
  blocking unknowns. Future capabilities remain `provisional` until revalidated. Maximum full cycle
  is **1 day (24h)** including implementation, simplify, verify, review/fix, CI, and merge (typical
  target 2–4h; unusual 8–24h justified; predicted >24h work refused as ready). Elapsed active time
  and external wait are tracked separately.
- **Modes, not calendar cadences**: replace Two-Rhythm Cadence with `Explore`, `Design`, `Deliver`,
  and `Learn` transitions driven by uncertainty and evidence. Signals (recurrence, overruns, shared
  churn, disproved assumptions, user feedback) are never authorization: ordinary ideas are retained
  quietly, material evidence is presented at natural checkpoints, and only affected work pauses
  immediately when a premise breaks.
- **No reset-by-handoff on failure**: hitting the two-round cap or stricter nonconvergence stop
  requires root-cause/family classification (implementation defect, missing contract, scope
  expansion, or inherited debt) and an explicit choice (redesign, reslice, clarify, justified retry,
  or abandon within authority). Real regressions are never deferred.
- **Clear neighbor ownership**: reuse rather than duplicate across `north-star`, `grilling`,
  `spec-convergence`, `codebase-design`, `gdd-consolidate`, `reverse-align`, nonconvergence
  `rethink_premise`, and `Reflect` (`hoa mirror` / `hoa-retro`), preserving each standalone skill's
  distinct job.

## 3. Shared Data & CLI Contracts

CLI modules live under `src/hoa_cli/` (stdlib + existing `pyyaml`, `markdown-it-py` only — no new
third-party runtime dependencies unless justified and lockfile-verified).

| Contract | Owner Module | Schema / Key Guarantees |
|---|---|---|
| **Personal Skill Base & Composer** | `src/hoa_cli/personal/` (`hoa personal ...`) + `index.md` / plugin manifests / `llms.txt` | Default-lean visibility profile (`default-visible` <= 6 base entries including `north-star`; all other curated skills hidden via `disable-model-invocation: true` + `agents/openai.yaml`, opt-in expanded discovery). Composed user skill manifest (`.hoa-skill-manifest.json` inside user skill dir) tracks base refs, user-owned blocks, content hashes, rollback snapshots, collision/cycle/missing-dep checks. |
| **Active Core Design & Rolling-Wave Goal Pipeline** | `skills/change-delivery/north-star/`, `skills/change-delivery/define-goal/`, `skills/change-delivery/gdd/`, `skills/repo-engineering/gdd-consolidate/` | `north-star` produces the `core-design` artifact (registered as `terminal` in `.harness/contract_graph_registry.yaml` so standalone `define-goal` does not require a `north-star` predecessor); `define-goal` produces verification-first `goal-contract` with 1-day max full cycle and provisional future waves; `gdd` enforces readiness, opt-in cycle-time/external-wait reporting (`GDD_CYCLE_TIMING` / `--cycle-timing`), signal interrupt levels, and root-cause nonconvergence without weakening exact-head merge/review gates. |
| **Passive Cost–Quality Mirror** | `src/hoa_cli/mirror/` (`hoa mirror ...`) + history usage extractors in `src/hoa_cli/history/` | Read-only task/session usage records (`UsageRecord`: `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `latency_ms`, `provider`, `model`, `cost_usd`, `cost_provenance` in `{priced, estimated, unknown}`, `snapshot_mode` in `{delta, cumulative_deduped}`). Task rollups link parent + workers + stages + retries + outcomes (`accepted`, `unique_defects_by_severity`, `regressions`, `first_pass`, `rework_count`, `human_interventions`). Tradeoff frontier & selectable preference/budget profiles (`balanced`, `strict-quality`, `budget-capped`, custom). |
| **Reflection Proposal Record (`hoa.proposal.v1`)** | Shared between `src/hoa_cli/mirror/` / `src/hoa_cli/reflex/` (producers) and `src/hoa_cli/personal/` (validator/consumer) | Exact JSON object schema pinned in Section 3.1 below plus closed bounded preference grammar (`src/hoa_cli/personal/rules.py`) for actionable proposals (`mirror propose`) and non-adoptable `pending_suggestions` for free-text advisory proposals (`mirror compare`, `reflex distill`). Unverified prose never enters active executable instructions; `weakens_gate: false` is mandatory. |
| **Evidence & Incident Identity** | `src/hoa_cli/rubrics/` + `src/hoa_cli/history/` | Deterministic `incident_id` (normalized mechanism + rule/target + error signature hash), `origin_fingerprint`, single-key `locator`, `evidence_hash`. Shared `decisions.jsonl` feedback schema (`accepted`, `rejected`, `done`, `deferred`, `rolled_back`). Bridge from `hoa mine` signals to `hoa-retro` Retrieval Bundle format. |
| **Decision Engine & Packs** | `src/hoa_cli/decisions/` (`hoa decide pack`, `cascade`, `export-outcomes`) + `src/hoa_cli/data/decision_packs/` | 6 evaluated Decision Packs with typed questions (`predicate`, `choice`, `score`), hard negatives, calibration profiles, explicit abstention, bounded suggestions, SQLite WAL / structured cache + prompt-cache/usage accounting, adaptive Tier-1 -> Tier-2 cascade vs dual-run shadow comparison, sampled negative audit stream. |
| **Product Experiences** | `src/hoa_cli/personal/`, `src/hoa_cli/mirror/`, `src/hoa_cli/reflex/`, `src/hoa_cli/rubrics/` (`hoa personal`, `hoa mirror`, `hoa reflex`, `hoa hillclimb`, `hoa mine`) | Composable CLI experiences over shared evidence/decision contracts: Setup (`personal init`), Reflect (`mirror profile`, `compare`, `propose`, folded attention triage), Learn/Evolve (`personal learn`, `evolve`), On-Demand Reflex (`reflex retrieve`, `distill`, `sentinel`), Discover/Time Machine/Autonomy (`hillclimb discover`, `replay`, `autonomy`). See [Learn journal retrieval](#32-learn-journal-retrieval). |
| **Standalone Verification & Reproducible Evals** | `.harness/shared/challenge.py`, `skills/change-delivery/gdd/scripts/nonconvergence.py`, `evals/` (`three_way_eval.py`, `ablation_eval.py`, `challenge_eval.py`, `next_change_eval.py`) | [Local Challenge and independent scoring](#33-local-challenge-and-independent-scoring), GDD 2.0 dirty-tree-bound nonconvergence premise reopen without bypassing hard gates, and reproducible three-way / ablation / next-change / reverse-align evaluation harnesses. |

### 3.1 Canonical `hoa.proposal.v1` JSON Schema

Every reflection proposal produced by `hoa mirror` (Goal `0002`) and consumed by `hoa personal
propose` (Goal `0001`) MUST be a UTF-8 JSON object with these exact required keys and types:

```json
{
  "schema_version": "hoa.proposal.v1",
  "proposal_id": "string (kebab-case unique ID)",
  "title": "string (non-empty concise title)",
  "rationale": "string (non-empty evidence-backed reason)",
  "target_skill": "string | null (slug of target user skill, or null for any composed skill)",
  "target_section": "string (exact Markdown heading name, e.g. 'Preferences' or 'Conditional Capabilities')",
  "proposed_markdown": "string (non-empty Markdown block to insert/replace in target_section)",
  "positive_examples": [
    {"prompt": "string (non-empty user prompt)", "expected_match": true}
  ],
  "hard_negatives": [
    {"prompt": "string (non-empty out-of-scope prompt)", "expected_match": false}
  ],
  "evidence_refs": [
    {"source": "string (e.g. 'mirror', 'mine', 'retro')", "ref": "string (opaque locator/ID)", "summary": "string"}
  ],
  "data_origin": "measured | synthetic",
  "weakens_gate": false
}
```

- `positive_examples`, `hard_negatives`, and `evidence_refs` must each be non-empty arrays.
- `weakens_gate` MUST be boolean `false`; any record with `weakens_gate: true` (or missing/non-bool)
  is rejected fail-closed by both producer validation and consumer adoption.
- Both Goal `0001` and Goal `0002` must include an automated contract test validating conformance
  against a canonical `hoa.proposal.v1` JSON fixture matching this exact schema.

### 3.2 Learn Journal Retrieval

`hoa personal learn` records preference decisions in the store's append-only `decisions.jsonl`.
Pass the same store directory or the `decisions.jsonl` file to `hoa reflex retrieve --prefs-store`.
Reflex reads the journal without modifying it. It ranks only the active, unexpired preferences
that Learn resolves for the request context. Overridden or conflicting preferences never become
candidate hints. Legacy Reflex JSON files with `preferences` and/or `incidents` arrays are still
supported, but `decisions.jsonl` is reserved for Learn journals regardless of case. An alternate
spelling is accepted only if it identifies the same file as the canonical `decisions.jsonl`.

Both inputs use the same four scope fields: `repo`, `path`, `stack`, and `workflow`, supplied to
retrieval as `--repo`, `--path`, `--stack`, and `--workflow`. Legacy JSON retrieval strips leading
and trailing whitespace from all four selectors in both the store and the request; Learn preserves
it. A set `repo`, `stack`, or `workflow` must match exactly after that handling. A set `path`
matches the same path or a descendant by case-sensitive anchor and component comparison, not by
string prefix. A leading ASCII drive letter and colon select Windows path semantics, for both
rooted paths like `C:/src` and drive-relative paths like `C:src`. A bare drive such as `C:` matches
only an identical normalized path, not `C:src` or `C:/src`. Other paths use POSIX components, so
`.` matches only POSIX relative paths. Either slash is accepted, and `..` components are rejected.
Omitting a request field never matches a candidate that constrains that field.

### 3.3 Local Challenge and Independent Scoring

The [standalone Challenge engine](../.harness/shared/challenge.py) (`hoa harness challenge`)
compares old and new tests on identical head production code under isolated pytest configuration.
Its `--trial-manifest` mode is designed for offline feasibility checks against trusted local
checkouts supplied with `--trial-checkout`. Challenge does not run `git fetch` itself. Fully
materialize partial clones before running offline: Git commands such as `git rev-parse` can
trigger a lazy fetch from a configured promisor remote. Executed cases can report
`WEAKENED`, `PRESERVED`, `INVALID_ORACLE`, `INVALID_FAULT`, or `INCONCLUSIVE_CONTRACT_CHANGE`;
missing checkouts or pins report `UNAVAILABLE_EXTERNAL`. These receipts do not attest public
provenance and are not merge verdicts.

The offline scorer [`evals/challenge_eval.py`](../evals/challenge_eval.py) (`score_challenge`)
accepts `measured_public_pinned` evidence, not local feasibility receipts as-is. It requires
distinct category reviewer and result assessor attribution. A frozen provenance manifest and its
independently trusted SHA-256 bind the receipts, including that attribution, to verified public
repository and change pins. The scorer does not fetch or verify publication itself, and its
results do not authorize blocking or merging a change.

## 4. Goal Series Map & Dependency Order

| Goal | Title | Prerequisite | Status | Sizing |
|---|---|---|---|---|
| `0001` | Personal Skill Base, Default-Lean Discovery & User-Owned Composed Entry Skill | none | `done` (PR #264, `e10acb2`, [evidence](../evals/results/2026-12-21-personal-skill-base.md)) | `cohesive` |
| `0002` | Passive Cost–Quality Mirror, Attribution & Tradeoff Frontier | none | `done` (PR #265, `c89b713`, [evidence](evidence/2026-12-21-0002-passive-cost-quality-mirror.md)) | `cohesive` |
| `0003` | Decision Pipeline Defect Fixes, Usage/Cache/Eval Gaps & Mine-to-Retro Bridge | `0001`, `0002` | `done` (PR #266, `39822b0`) | `cohesive` |
| `0004` | Reflect Passive Profiler, Folded Attention Triage, Learn & Closed Evolve Loop | `0001`, `0002`, `0003` | `done` (PR #272, `7d1512e`) | `cohesive` |
| `0005` | On-Demand Reflex Abstention Selection, Failure Distillation & Sentinel Guard | `0001`, `0003`, `0004` | `done` (PR #270, `60e1525`) | `cohesive` |
| `0006` | Evaluated Decision Packs, Adaptive Cascade vs Dual-Run Shadow & Cost Attribution | `0002`, `0003` | `done` (PR #268, `932d8ab`) | `cohesive` |
| `0007` | Discover Residuals, Temporal-Group Split, Time Machine Replay & Autonomy Caps | `0004`, `0005`, `0006` | `done` (PR #269, `3d5810c`) | `cohesive` |
| `0008` | Standalone Challenge Engine & GDD 2.0 Verification / Nonconvergence Loop | `0003` | `done` (PR #267, `1a9a2f1`) | `cohesive` |
| `0009` | Reproducible Three-Way Eval, Ablation, Challenge Real-Trial Scorer & Next-Change Maintainability | `0002`, `0007` | `done` (PR #271, `2770e13`) | `cohesive` |
| `0010` | Final Architecture Improvements & Code Simplification Campaign (`gdd-consolidate` + `ce-simplify-code`) | `0001`–`0009` | `done` (PR #274, `83c1b03`; PR #275, `80557a1`; Learn↔Reflex integration and docs seal) | `cohesive` |
| `0011` | Portable `core-design` Skill (Active AI Product & Engineering Design Partner) & Catalog Integration | none | `done` (PR #278, `8151953`) | 2–4h |
| `0012` | Verification-First Rolling-Wave `define-goal` Rewrite, 1-Day Max Cycle & Runtime Dispatch/Budget Guards | `0011` | `done` (PR #279, `c30b437`) | 2–4h |
| `0013` | Mode-Driven GDD (`Explore`/`Design`/`Deliver`/`Learn`), Signal Interrupts, Nonconvergence Root-Cause & Neighbor Ownership | `0011`, `0012` | `done` (PR #280, `fd00590`) | 2–4h |
| `0014` | Fresh-Context Behavioral Trials, Prototype Iteration Proof, Counterexample Fixtures & Isolated Install Smoke | `0011`, `0012`, `0013` | `done` ([evidence](../evals/results/2026-12-22-core-design-gdd-modes.md)) | 2–4h |

Goals `0001`–`0014` are complete. The [goal index](goals/README.md) records the completion
evidence; the [architecture debt table](../TODO.md#architecture-debt-goal-0010-consolidation)
records what the consolidation resolved and what it retained.

## 5. Integration & Quality Gates

- **One integration owner** coordinates shared catalog (`index.md`, manifests, `llms.txt`,
  `evals/trigger-cases.json`), `src/hoa_cli/cli.py`, shared evidence schemas, and installer surfaces.
- Every goal PR must pass:
  1. `uv run --locked python .harness/check.py` (default `core` and `evals` groups). The gate includes
     `public-privacy`, `frontmatter`, `contract-graph`, `skill-links`, `catalog-index`,
     `manifests`, `ruff-lint`, `ruff-format`, `eol`, `trigger-evals`, `pytest-core`,
     `pytest-evals`. Run `--group cli-harness` where targeted.
  2. Each goal's own observable `Done when` evidence and **must-fail control** (proving the test
     or gate fails when the invariant is violated).
  3. Independent exact-head code review (different model from author, 0 unresolved P0/P1 findings;
     P2 findings recorded and non-blocking; exact 40-hex `commit_sha` marker) and green GitHub CI
     before squash merge.
