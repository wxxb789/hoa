# Mirror — Passive Cost–Quality Attribution & Tradeoff Frontier

`hoa mirror analyze` and `hoa mirror compare` turn existing local usage logs, GDD ledgers/runs,
and verified outcome records into honest cost attribution, matched before/after comparisons, a
Pareto tradeoff frontier, selectable preference/budget profiles, and `hoa.proposal.v1` reflection
proposals.

The Mirror is strictly passive and local:

- zero mandatory hooks, model requests, prompt injection, background services, telemetry exports,
  or default network calls;
- reads only supplied or discovered local roots/ledgers/outcomes;
- analysis is read-only unless `--html` or `--proposals-out` explicitly asks for a local output;
- idle overhead is zero when unused; analysis overhead is measured separately (wall-clock ms,
  `tracemalloc` peak memory, and input turns).

## Commands

```bash
hoa mirror analyze --logs-root <cohort> --rates-file <rates.json>
hoa mirror analyze --omp-root <dir> --claude-root <dir> --outcomes <outcomes.jsonl> --format text
hoa mirror compare --baseline <cohort> --candidate <cohort> [--candidate <other> ...] \
  --rates-file <rates.json> --html --bundle <bundle-name>
hoa mirror compare --baseline <cohort> --candidate <cohort> \
  --profile strict-quality --profile custom --weights tokens=0.2,cost=0.3,quality=0.5 \
  --budget-cap 0.02 --min-quality-gain 1 --proposals-out <proposals.jsonl>
```

Output defaults to JSON (`--format json`); `--format text` prints a terminal before/after view,
including the data-origin banner, distributions, frontier, and profile summary.

## Inputs

`--logs-root` discovers conventional subdirectories under a cohort directory:

| Path under cohort | Source |
|---|---|
| `omp/` | OMP session JSONL (`message` entries plus `model_usage`; a `<session>/` subdirectory holds subagents) |
| `pi/` | Pi session JSONL (`message` entries plus `usage`, `compaction`, `branch_summary`) |
| `claude/` | Claude Code JSONL (per-assistant messages, `result` fallback) |
| `codex/` | Codex rollout JSONL and `state_5.sqlite` / `state.sqlite` threads |
| `agy/` | Antigravity `brain/<id>/.system_generated/logs/transcript_full.jsonl` only; other JSONL copies are skipped |
| `ledger.tsv` | GDD stage ledger |
| `gdd-runs/` | GDD run `state.json` files |
| `outcomes.jsonl` | Verified outcome records |
| `mirror-fixture.json` | Cohort metadata (`name`, `data_origin`, `task_scope`, `baseline`, `model_profile`, `quality_bar`) |
| `rates.json` | Optional cohort-local rate table |

Cursor has no sourced on-disk usage format, so a cohort `cursor/` directory is never parsed: the
report carries an `unsupported_source` warning naming the directory instead.

Explicit repeatable flags `--omp-root`, `--pi-root`, `--claude-root`, `--codex-root`,
`--agy-root`, `--gdd-ledger`, `--gdd-runs`, and `--outcomes` accept individual paths;
`--manifest` supplies cohort metadata for explicit-root runs. Supplied roots are never
modified. Test fixtures under `tests/fixtures/` require an explicit `synthetic` origin. A CLI
override or replacement manifest cannot relabel an input already marked `synthetic`.

### Canonical token rule

`input_tokens` is the total input count, including `cache_read_tokens` and `cache_write_tokens`
when reported. `output_tokens` is the total output count, including `reasoning_tokens` when
reported. Therefore `total_tokens = input_tokens + output_tokens`; cache and reasoning are
reported alongside and never added again.

Providers that report base input/output inclusively (OpenAI/Codex) are kept as-is; providers whose
raw input excludes cache reads/writes (Claude, OMP/Pi) are normalized once at parse time. Missing
base tokens stay `null`; cache activity alone does not establish input usage. A usage-less turn is
still counted for coverage. Rates require the input/output breakdown; token comparisons and task
distributions exclude incomplete usage. A known subtotal is not evidence of a reduction.
If an input cannot be read completely, coverage percentages and complete spend are `null`;
readable records still contribute observed subtotals. Task latency distributions also exclude
tasks with missing per-turn timings.

### Snapshot deduplication

- Per-message OMP/Pi, Claude assistant, and Codex delta/`last_token_usage` records are `delta`.
- Codex cumulative `token_count` snapshots are `cumulative_deduped`: the latest usable checkpoint
  accounts for preceding usage, and distinct deltas after that checkpoint account for later usage.
  Deltas in the same event as a cumulative checkpoint are not added again. A rollout and an exec
  stream for the same thread are not independent usage sources; missing usage for observed turns
  remains visible after deduplication.
- Claude `result` aggregate usage is used only when no assistant message in the session carried
  valid usage, even when the session spans multiple files. An all-zero assistant message does not
  displace a positive result. Claude Code subagent files and OMP/Pi parent session paths link
  workers to parents.
- Terminal GDD `state.json` usage is one cumulative-deduped record per execution; a non-terminal
  snapshot has incomplete usage. Codex SQLite `threads.tokens_used`
  is a total-only cumulative-deduped fallback for threads without usable log usage. SQLite is
  opened read-only and immutable, so uncheckpointed WAL updates are not included.

### GDD attribution

`ledger.tsv` rows group by `(repo, goal)` and link to `gdd-runs/**/state.json` through the `note`
token `run=<name>`. Completion rows are not new attempts; an ambiguous run name is not linked
to a dispatch. Distinct GDD executions are counted separately even when a resume reuses the runner
session ID. Mirror does not add overlapping raw session usage to GDD totals; it uses raw usage
as a fallback only for a single terminal execution with missing usage. Codex GDD input already
includes cache reads; only runners known to report additive cache inputs add those buckets.
Roles are disjoint and sum to the task total: `review` (stage `review`),
`rework` (`simplify`/`apply`/`fix`), `retries` (repeated stages beyond the first), `stages`
(otherwise), while parent/worker roles come from session metadata or subagent linkage. Per-stage
attempt counts are reported alongside role rollups.

### Verified outcomes

`outcomes.jsonl` rows require `task_id`, `accepted`, `findings`, `regressions` (integer or list),
`first_pass`, `rework_count`, and `human_interventions`. Confirmed findings deduplicate by
`defect_id` across the cohort (highest confirmed severity retained); unconfirmed findings never
count. `verified_outcomes = accepted_results + unique_confirmed_defects`, with the breakdown
reported separately. Cost per accepted result includes all attempts, retries, rework, and failed
runs in the numerator.

## Local rate table

The rate table schema is `hoa.mirror.rates.v1`:

```json
{
  "schema_version": "hoa.mirror.rates.v1",
  "source": "local-pinned-rates",
  "effective_date": "2026-12-21",
  "currency": "USD",
  "unit": "per_million_tokens",
  "models": {
    "provider/model": {"input": 1.0, "output": 2.0, "cache_read": 0.1, "cache_write": 1.25, "reasoning": 2.0}
  },
  "estimated_models": {
    "provider/family-*": {"input": 1.5, "output": 3.0}
  }
}
```

Resolution order: `--rates-file` -> `HOA_MIRROR_RATES_FILE` -> `[mirror] rates_file` in
`${XDG_CONFIG_HOME:-~/.config}/hoa/skills.{toml,json,yaml,yml}` -> cohort-local `rates.json` ->
bundled empty table (all costs `unknown`; no network fetch). Missing models, missing token
breakdowns, missing rates for nonzero buckets, or cache tokens exceeding input produce
`cost_usd: null` with `cost_provenance: "unknown"` and an explicit reason. Cost aggregation always
reports `priced`, `estimated`, and `unknown` separately; `unknown.usd` is always `null` and
`total_usd` is `null` when any record is unknown (`total_known_usd` carries the known subtotal).
Only USD rate tables are accepted (case-insensitive).

## Reports

### `hoa mirror analyze` (`hoa.mirror.analyze.v1`)

- `summary`: tasks, sessions, turns, coverage percentages, canonical token buckets, provider/model
  breakdowns (including joint observed counts), latency (records/total/median/p90), and cost provenance.
- `tasks`: attributed sessions/records with role token/cost rollups, per-stage attempts, and
  outcome linkage when present.
- `outcomes`: accepted results, unique defect counts by severity, regressions, first-pass rate,
  rework, human interventions, and cost per accepted result.
- `distributions`: `task_total_tokens`, `task_cost_usd`, and `task_latency_ms` with `n`, median,
  Q1/Q3/IQR, p90, min/max, bootstrap median 95% CI when `n >= 5`, explicit small-sample warnings,
  and excluded-unknown counts.
- `limitations`, `warnings`, `sources` (per-source file/line/error statistics), and `overhead`.

### `hoa mirror compare` (`hoa.mirror.compare.v1`)

- `before_after`: baseline and candidate metrics, deltas, matched/confounded/uncomparable flags,
  structured warnings, and marginal metrics:
  - `tokens_per_additional_verified_outcome` and `spend_usd_per_additional_verified_outcome`;
  - computed as descriptive arithmetic only for matched comparable cohorts; zero extra outcomes
    report `undefined`, negative gains report `dominated`, and incomplete usage does not yield a
    token reduction. Observational comparisons do not authorize causal claims. Synthetic,
    confounded, or uncomparable comparisons do not emit savings claims.
- `frontier`: Pareto frontier over minimize `total_tokens`, minimize complete `total_cost_usd`, and
  maximize `verified_outcomes`; points with missing dimensions or outcomes not linked to usage
  tasks are `rankable: false` with `missing_dimensions`.
- `profiles`: selectable criteria, eligible sets, selected point, and scores, never one universal
  opaque score. Only the baseline and matched candidates can win:
  - `balanced` — equal min-max-normalized weights over rankable points (`--weights` overrides);
  - `strict-quality` — verified outcomes and accepted results at least baseline, regressions not
    worse, first-pass rate not worse; ranks quality then complete cost/tokens;
  - `budget-capped` — cost at or under `--budget-cap` (default baseline cost), verified outcomes at
    least baseline, lowest cost first;
  - `custom` — explicit `--weights tokens=..,cost=..,quality=..`, `--budget-cap`, and
    `--min-quality-gain`.
- `proposals`: schema-valid `hoa.proposal.v1` objects emitted only for matched non-confounded
  candidates with complete usage, no loss in verified outcomes, and an improvement in verified
  outcomes, tokens, or cost.

Matching requires the same origin, non-empty and equal `task_scope`, `baseline`, `model_profile`,
and `quality_bar`, equal observed provider/model proportions at cohort and task level, and aligned
task IDs and outcome records. Differing metadata or observed cohorts get structured warnings
identifying the mismatch; missing comparison evidence is `uncomparable`.

## Reflection proposals

Proposals conform to the shared `hoa.proposal.v1` schema pinned in
[`docs/core-design.md`](core-design.md): `schema_version`, `proposal_id` (kebab-case), `title`,
`rationale`, `target_skill`, `target_section`, `proposed_markdown`, positive examples, hard
negatives, non-empty `evidence_refs`, `data_origin`, and `weakens_gate: false`. Validation rejects
missing/extra keys, empty examples/evidence, invalid slugs/origins, gate-weakening prose, and any
attempt to label a synthetic proposal as measured. Proposals never edit skills or targets
automatically; Goal 0004 owns adoption through explicit user confirmation.

## Outputs and artifacts

- JSON is the default stdout format; `--format text` prints a terminal view; `--proposals-out PATH`
  writes proposal JSONL to that explicit path and refuses to overwrite input files, including aliases.
- `--html` writes a self-contained bundle under the configured `artifacts_dir`:
  `<artifacts_dir>/<bundle>/<bundle>.html` and `_<bundle>.json`. The HTML embeds CSS and data,
  escapes all cohort metadata, shows a visible synthetic banner when `data_origin` is `synthetic`,
  and makes no external requests.
- `--bundle` names the bundle folder (default `mirror-analyze` / `mirror-compare`);
  `--artifacts-dir` overrides the root. Resolution follows the HOA workspace-paths convention
  (`--artifacts-dir` -> `HOA_ARTIFACTS_DIR` -> `artifacts_dir` in `hoa/workspace.*` ->
  `{scratch}/artifacts`; `HOA_SCRATCH_ROOT` overrides the scratch root, not an explicit artifact
  location). See [Generated Artifacts Output](generated-artifacts.md). The artifact root, bundle,
  and output paths are checked before writing; they must resolve outside the entire git worktree.

## Overhead

Every report includes:

- `overhead.idle`: constant proof of zero registered hooks, background services, prompt tokens,
  model requests, and network calls. Non-Mirror commands do not load Mirror analysis, comparison,
  or rendering modules. HTML output uses local Git discovery to find the worktree boundary.
- `overhead.analysis`: measured around the analysis work with `time.perf_counter` and
  `tracemalloc` (`wall_ms`, `peak_memory_bytes`, `method: "tracemalloc.peak"`, and input `turns`).

## Guardrails and limits

- Report invariants are validated before emission: token sums, role-to-task sums, null-not-zero
  cost discipline, coverage percentages, claim suppression, marginal status/value consistency,
  and proposal schema. Violations fail closed with exit code 2.
- Synthetic scenarios are always labeled `synthetic` in JSON, text, and HTML and are never
  presented as personal measured evidence.
- The Mirror does not fetch prices, call models, infer causality, or prove savings; it reports
  descriptive arithmetic over the supplied local data and labels confounded/incomplete cases.

See the [Goal 0002 contract](goals/archive/0002-passive-cost-quality-mirror.md) and its
[evidence record](evidence/2026-12-21-0002-passive-cost-quality-mirror.md).
