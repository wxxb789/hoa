# Plan — Passive Cost–Quality Mirror, Attribution & Tradeoff Frontier

Contract: [`docs/goals/archive/0002-passive-cost-quality-mirror.md`](../goals/archive/0002-passive-cost-quality-mirror.md)
Core Design: [`docs/core-design.md`](../core-design.md) §2.3, §3, §3.1
Increment: `0002-passive-cost-quality-mirror` · branch `feat/goal-0002-passive-cost-quality-mirror`

The accepted plan is the goal contract plus Core Design. This record fixes only the implementation
choices those documents leave open, the edge-case semantics they demand, and the evidence plan.
The contract moves to `docs/goals/archive/` unchanged on close; its evidence lives under
`docs/evidence/`.

## 1. Public / API shape

### 1.1 CLI (`hoa mirror ...`)

`src/hoa_cli/mirror/commands.py` registers one `mirror` group on the existing `hoa` CLI:

- `hoa mirror analyze` — parse supplied local logs/ledgers/outcomes, attribute task/run trees, price
  usage from a local rate table, compute coverage/distributions/outcomes, and emit JSON (default) or
  concise terminal text (`--format text`).
- `hoa mirror compare` — analyze one `--baseline` cohort and one or more repeatable `--candidate`
  cohorts, compute before/after deltas, matched-cohort marginal tokens/spend per additional verified
  outcome, Pareto frontier, preference/budget profiles, and `hoa.proposal.v1` reflection proposals.

Shared input flags for `analyze`:

- `--logs-root PATH` — a cohort directory laid out as `<cohort>/<omp|pi|claude|codex|cursor|agy>`,
  `<cohort>/ledger.tsv`, `<cohort>/gdd-runs/`, `<cohort>/outcomes.jsonl`, optional
  `<cohort>/mirror-fixture.json`, optional `<cohort>/rates.json`.
- Explicit repeatable roots: `--omp-root`, `--pi-root`, `--claude-root`, `--codex-root`,
  `--cursor-root`, `--agy-root` (directories), `--gdd-ledger`, `--gdd-runs`, `--outcomes` (files or
  directories), plus `--manifest` for cohort metadata when using explicit roots.
- `--rates-file PATH` resolves in order: flag → `HOA_MIRROR_RATES_FILE` →
  `[mirror] rates_file` in `${XDG_CONFIG_HOME:-~/.config}/hoa/skills.{toml,json,yaml,yml}` →
  cohort-local `rates.json` → bundled empty table `src/hoa_cli/data/mirror_rates.json`.
  No default network call.
- `--data-origin measured|synthetic` asserts/labels the output origin; conflicting with an input
  fixture marker fails closed (exit 2), and a synthetic fixture requested as `measured` is rejected.
- `--html` writes a self-contained bundle `<artifacts_dir>/<bundle>/<bundle>.html` plus
  `_<bundle>.json`; `--bundle NAME` defaults to `mirror-analyze` / `mirror-compare`;
  `--artifacts-dir PATH` overrides the resolved root. Resolution mirrors `.harness/shared/workspace_paths.py`
  (artifact flag → artifact environment variable → artifact config → resolved scratch default)
  and checks the real artifact root, bundle, and output files against the git worktree boundary.
  Analysis is read-only unless output is requested; proposal output cannot alias an input.
- `compare` adds `--baseline PATH`, `--candidate PATH` (repeatable), `--profile
  balanced|strict-quality|budget-capped|custom` (repeatable; default emits all three standard
  profiles plus `custom` when weights are given), `--weights tokens=<w>,cost=<w>,quality=<w>`,
  `--budget-cap USD`, `--min-quality-gain N`, and `--proposals-out PATH` (JSONL).

### 1.2 Canonical record and token rules

`UsageRecord` lives in `src/hoa_cli/mirror/models.py`; extractors live in
`src/hoa_cli/history/usage.py` (Core Design owner split). Every record carries `source`, `session_id`,
`task_id`, `parent_session`, `role`, `stage`, `attempt`, `is_subagent`, `provider`, `model`,
`input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`,
`total_tokens`, `latency_ms`, `snapshot_mode` (`delta` | `cumulative_deduped`), and `has_usage`.

**Canonical token schema (explicit rule for the ambiguity flagged in the contract):**

- `input_tokens` is the **total** input count including `cache_read_tokens` and `cache_write_tokens`
  when those subsets are reported. `output_tokens` is the **total** output count including
  `reasoning_tokens` when reported.
- `total_tokens = input_tokens + output_tokens` (when both are known). Cache and reasoning are
  reported alongside and are never added again to base or total. This is one uniform rule across
  providers: OpenAI/Codex raw input/output already include cache/reasoning subsets; Anthropic/Claude
  and OMP/Pi raw input excludes cache reads/writes, so `input_tokens` is normalized to
  `raw_input + cache_read + cache_write` once at parse time.
- `reasoning_tokens` is always treated as a subset of `output_tokens` where reported.
- Missing fields stay `null`, including when cache counters are present without base input. An
  absent/empty object (or a GDD all-zero placeholder) has no usage; an incomplete input/output
  record cannot be treated as a complete token breakdown or priced.

**Snapshot rules:**

- OMP/Pi per-message usage and Claude per-assistant-message usage are `delta`; Codex `turn.completed`
  and `last_token_usage` usage are `delta`.
- Codex rollout `token_count`/`token_usage_record` cumulative `total_token_usage` snapshots are
  `cumulative_deduped`: the latest usable checkpoint covers prior usage; distinct later deltas
  extend it. Rollout and stream views of one thread do not count twice.
- Claude Code `result` aggregate usage is only used when the session has no per-assistant usage
  (`cumulative_deduped`), otherwise ignored. GDD run `state.json` usage is one
  `cumulative_deduped` record per run. Codex SQLite `threads.tokens_used` is a
  `cumulative_deduped` total-only fallback when there is no usable JSONL usage. Immutable SQLite
  reads do not create sidecars or incorporate uncheckpointed WAL updates.
- Latency comes from explicit `latency_ms`/`duration_ms`/`durationMs` fields (GDD run
  `duration_s * 1000`); missing latency is `null`, never `0`.

**GDD ledger/run attribution:** `ledger.tsv` rows group by `(repo, goal)` and link to
`gdd-runs/**/state.json` through `note` token `run=<name>` when the name is unique. Completion
rows do not count as dispatches. Runner session IDs deduplicate state usage against raw logs;
Codex cache is inclusive and unknown runner cache conventions are not guessed. Each
record receives one primary role: `review` for stage `review`, `rework` for `simplify`/`apply`/`fix`,
`retries` for repeated stage rows beyond the first, `stages` otherwise; JSONL records explicitly carry
`role` or default to `worker` (subagent/child) or `parent`. Role buckets in a task are disjoint and
sum to the task total; `stages` additionally keeps per-stage attempt detail.

### 1.3 Local rate table (reversible default schema)

`schema_version: "hoa.mirror.rates.v1"`, required `source` (non-empty), `effective_date` (ISO
`YYYY-MM-DD`), `unit: "per_million_tokens"`, and `currency` (only `USD`, case-insensitive; also the
default). `models` (exact `provider/model` or `model` keys) and `estimated_models` (exact keys plus
trailing `*` wildcards) map to
`{"input", "output", optional "cache_read", "cache_write", "reasoning"}` non-negative rates.
Provenance: exact `models` entry = `priced`; `estimated_models` entry = `estimated`; missing model,
missing token breakdown, missing rate for a nonzero bucket, or cache tokens exceeding input = `unknown`
with `cost_usd: null` and a reason. Cost formula: uncached input × input rate + cache_read ×
cache_read rate + cache_write × cache_write rate + (output − reasoning) × output rate + reasoning ×
(optional reasoning rate, else output rate), divided by 1,000,000. Cost aggregation reports priced,
estimated, and unknown separately; `unknown.usd` is always `null`, and `total_usd` is `null` unless
every record is priced/estimated (`total_known_usd` carries the known sum).

### 1.4 Verified outcomes & cohort metadata schemas

`outcomes.jsonl` rows: required `task_id` (unique per file), `accepted` (bool), `findings` (list with
`defect_id`, `severity` in `critical|high|medium|low`, `confirmed` bool), `regressions` (int or list),
`first_pass` (bool), `rework_count` (int), `human_interventions` (int); optional `data_origin`.
Confirmed findings deduplicate by `defect_id` across the cohort (highest confirmed severity
retained); `regressions` lists deduplicate. `verified_outcomes = accepted_results +
unique_confirmed_defects`, with both components reported.

`mirror-fixture.json` cohort metadata: `name`, `data_origin` (`measured|synthetic`), `task_scope`,
`baseline`, `model_profile`, `quality_bar`. `compare` requires equal `data_origin` (mixed origins fail
closed), equal non-empty `task_scope`/`baseline`/`model_profile`/`quality_bar`, equal observed
provider/model proportions, and aligned task and outcome IDs. Mismatched or missing evidence
gets a structured warning. All observational comparisons set `causal_claims_allowed: false`;
confounded, uncomparable, or synthetic comparisons do not emit savings claims. Matched synthetic
comparisons can still show descriptive marginal arithmetic (zero gain → `undefined`, negative
gain → `dominated`). Output JSON schemas: `hoa.mirror.analyze.v1`, `hoa.mirror.compare.v1`.

### 1.5 Profiles, frontier and reflection proposals

- Frontier over baseline + candidates uses three objectives: minimize `total_tokens`, minimize complete
  `total_cost_usd`, maximize `verified_outcomes`; points with incomplete usage/cost/outcomes are
  `rankable: false` with `missing_dimensions` and no Pareto claim.
- Profiles exclude unmatched candidates and expose their criteria/weights rather than one score:
  `balanced` (equal min-max-normalized weights, overridable via `--weights`), `strict-quality`
  (requires `verified_outcomes >= baseline`, `accepted_results >= baseline`, regressions not worse,
  first-pass rate not worse; ranks quality then cost), `budget-capped` (cost ≤ `--budget-cap`, default
  baseline cost; non-degrading verified outcomes; lowest cost first), `custom` (explicit weights/caps).
- `compare` emits `hoa.proposal.v1` objects per Core Design §3.1, only for matched candidates with
  complete usage, no loss in verified outcomes, and a quality/token/cost improvement. Synthetic
  origin propagates to `data_origin`. `weakens_gate` is structurally `false`; the validator rejects
  `weakens_gate != false`, missing/extra keys, empty example/evidence arrays, slug/origin violations,
  synthetic proposals labeled measured, and gate-weakening prose in `proposed_markdown`. No proposal
  can alter verification, review, or merge gates.

### 1.6 Report & state invariants

`mirror/invariants.py` validates both emitted report shapes before printing/writing: token sums,
role-to-task equality, null-not-zero cost discipline, coverage percentages, confounded/synthetic
claim suppression, marginal status/value consistency, and exact proposal schema. Violations raise
`ValueError` (exit 2) rather than emitting misleading evidence (must-fail control).

## 2. Edge-case semantics

- Missing usage: turn exists with `has_usage: false`; coverage < 100%; aggregate ratios requiring usage
  return `null` with `status: "incomplete_usage"` rather than summing a partial denominator.
- Missing price: `cost_usd: null`, `cost_provenance: "unknown"`, `unknown.records > 0`,
  `complete: false`, `total_usd: null`.
- Zero accepted results: cost per accepted result `null` with `status: "undefined"`; zero accepted
  outcome records entirely → outcomes `null` / ratio `null` with `no_outcomes`.
- Duplicate findings: same `defect_id` counted once; unconfirmed findings ignored.
- Synthetic mislabeling: conflicting origin declarations fail closed before an override can
  replace an existing label. Test fixtures under `tests/fixtures/` must be explicitly synthetic.
  HTML and text outputs carry a visible synthetic banner.
- Overhead: `overhead.idle` is a constant zero proof (0 hooks/services/prompt tokens/model requests/
  network calls); unrelated CLI groups do not import analysis, comparison, or report modules.
  `overhead.analysis` is measured around the work with `time.perf_counter` and
  `tracemalloc` (`wall_ms`, `peak_memory_bytes`, `method`, `turns`).

## 3. Evidence plan

1. Tests added first under `tests/hoa_cli/test_mirror_*.py`, with fixtures under
   `tests/fixtures/mirror/` (`canonical-synthetic/` labeled `synthetic`, `rates.json`) plus runtime
   temp fixtures for each source format and negative control. Initial run must fail (module/CLI
   absent) before implementation.
2. Clause tests cover: parser totals per source + coverage/provenance; cumulative dedup; cache/
   reasoning non-double-count; missing usage/price null discipline; duplicate findings; retries/rework
   in cost-per-accepted-result; zero/negative gain; confounded/uncomparable refusal; matched marginal
   tokens/spend; distributions (median/IQR/p90/n/CI/small-n); frontier & three profiles; proposal
   schema + canonical fixture + non-weakening rejection; HTML bundle path/self-containment/escaping/
   synthetic banner; overhead measurement & import-surface zero-overhead proof; invariant
   must-fail controls.
3. Evidence record records actual commands/exits/counts, measured fixture overhead numbers, generated
   bundle location (outside repo), and browser visual verification result.

## 4. Out of scope (unchanged from contract)

Cloud pricing fetches/telemetry/mandatory hooks; skill catalog visibility changes (Goal 0001);
decision cascades/packs (Goals 0003–0006); reading arbitrary paths outside supplied roots;
automatic edits to skills/targets (Goal 0004 consumes the emitted proposals).
