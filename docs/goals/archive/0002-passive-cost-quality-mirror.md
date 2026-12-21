# Goal 0002 — Passive Cost–Quality Mirror, Attribution & Tradeoff Frontier

Status: ready
Sizing: cohesive
Prerequisite: none
Core Design: [`docs/core-design.md`](../../core-design.md)

## Purpose & Intended Advance

Make token efficiency and quality tradeoffs **intuitive, passive, and measurable** for ordinary
agent tasks as well as GDD runs — using purely local, read-only analysis of existing structured
usage logs, GDD stage ledgers, and verified outcome records.

Users get a concise before/after comparison, a Pareto tradeoff frontier, and selectable preference /
budget profiles (never one universal opaque score), plus reflection integration that surfaces
evidence-backed efficiency/quality proposals without ever auto-weakening quality gates.

## Material Scope & Constraints

- **Strictly passive & local read-only**:
  - Reads existing structured usage logs (OMP/Pi JSONL, Claude Code JSONL, Codex rollout JSONL /
    SQLite state, Cursor/Agy when present), GDD stage ledgers (`ledger.tsv` + run `state.json`),
    and verified outcome records (JSONL).
  - Zero mandatory hooks, zero model requests, zero prompt injection, zero background services,
    zero telemetry exports, zero default network calls.
  - Measure and report **idle overhead** (guaranteed zero when unused) and **analysis overhead**
    (wall-clock ms and memory on fixture corpus) separately.
- **Complete, non-double-counted cost attribution**:
  - Attribute full task cost across `parent`, `worker` / subagents, GDD `stages`, `retries`,
    `review`, and `rework` under a unified task/run tree.
  - Deduplicate cumulative usage snapshots (e.g., Codex `token_count` cumulative running totals vs
    per-turn delta records) via explicit `snapshot_mode` handling.
  - Never double-count `cache_read_tokens`, `cache_write_tokens`, or `reasoning_tokens` subsets
    into base `input_tokens` / `output_tokens` totals; report each component explicitly alongside
    `total_tokens`.
  - Report coverage (% of sessions/turns with usage), `provider`, `model`, `input_tokens`,
    `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `latency_ms`,
    and cost broken down by provenance: `priced` (pinned local rate table with source/effective
    date), `estimated`, and `unknown`. **Missing data is never coerced to zero.**
- **Quality & outcome linkage**:
  - Link attributed task cost to verified outcomes when present: `accepted` results, independent
    confirmed unique defects by severity (`critical`/`high`/`medium`/`low`, deduplicated so
    duplicate findings never inflate defect counts), `regressions`, `first_pass` success,
    `rework_count`, and `human_interventions`.
  - Compute:
    - **Cost per accepted result** (explicitly including failed attempts, retries, and rework in the
      numerator).
    - **Marginal tokens and marginal spend per additional verified outcome** only for matched,
      comparable cohorts (comparable task scope, baseline, model/profile, and quality bar).
    - **Distributions** (median, IQR, p90), sample size $n$, uncertainty bounds (e.g. bootstrap
      CI or explicit small-$n$ warning), and explicit limitations.
  - Refuse causal or savings claims when baselines, task scopes, models, or quality bars are
    confounded (emit structured `confounded` / `uncomparable` warning with exact reason).
- **Tradeoff frontier, preferences & reflection integration (`hoa mirror ...`)**:
  - Concise before/after view (terminal text + structured JSON + self-contained HTML visual report
    output into a dedicated bundle subfolder `<artifacts_dir>/<bundle>/` resolved via HOA's
    `workspace_paths` convention in [`docs/generated-artifacts.md`](../../generated-artifacts.md) —
    never inside the git working tree or repo-internal `.tmp-artifacts/` — visually verified).
  - Pareto tradeoff frontier across candidate configurations/workflows and selectable user
    preference/budget profiles (`balanced`, `strict-quality`, `budget-capped`, custom CLI weights/caps)
    rather than one universal scalar score.
  - Reflection integration: emits `hoa.proposal.v1` recommendation objects (matching the shared
    schema pinned in `docs/core-design.md`, including `weakens_gate: false`, `data_origin`,
    `evidence_refs`, `positive_examples`, and `hard_negatives`) so Goal `0004` can wire them
    directly into `hoa personal propose` and `hoa-retro` without schema translation. Hard invariant:
    recommendations **never automatically weaken verification, review, or merge gates**.
- **Required labeled synthetic test scenarios (never reported as personal measured evidence)**:
  - Canonical **labeled synthetic `10x total tokens for 2 extra verified bugs`** scenario (must be
    explicitly tagged `data_origin: "synthetic"` in JSON/text/HTML output and rejected if mislabeled
    as personal measured evidence).
  - Duplicate findings (same defect reported twice must count once).
  - Retries and rework (failed runs included in cost-per-accepted-result).
  - Zero or negative quality gains (marginal cost per extra outcome reported as `undefined` /
    `dominated`, not division-by-zero or fake savings).
  - Missing usage and missing prices (`unknown`, never `0.0`).
  - Unequal / confounded baselines (refuses causal savings claim).

## Out of Scope

- Cloud pricing fetches, telemetry backends, or mandatory runtime hooks.
- Personal skill catalog visibility changes (Goal `0001`).
- Native decision model cascades or Decision Packs (Goals `0003`–`0006`).

## Done When

1. **Structured parsers & exact attribution**: `hoa mirror analyze` / `hoa mirror compare` parse structured fixture logs across OMP/Pi, Claude Code, Codex (including cumulative snapshot dedup), and GDD ledgers/runs without double-counting cumulative snapshots, cache subsets, or reasoning subsets.
2. **Honest provenance & missing-data discipline**: Output reports coverage, provider/model, all token buckets, latency, and `priced` vs `estimated` vs `unknown` spend with provenance; missing usage or unpriced models stay `unknown`/`null` (never `0`).
3. **Matched comparison, distributions & frontier**: `hoa mirror compare` computes cost per accepted result (including failures/retries/rework), marginal tokens/spend per additional verified outcome on matched cohorts, distributions (median/IQR/p90), $n$, uncertainty, explicit limitations, Pareto frontier, and selectable preference/budget profiles; refuses causal claims on confounded baselines.
4. **All required synthetic scenarios verified**: Automated tests verify every named scenario — labeled synthetic `10x tokens / 2 extra verified bugs` (strictly tagged `synthetic`), duplicate findings deduplication, retries/rework inclusion, zero/negative gains, missing usage/prices, unequal baselines, and non-weakening reflection recommendations.
5. **Measured overhead & visual output verification**: Idle overhead (zero hooks/services/prompt tokens) and analysis overhead (measured wall-clock ms and peak memory on fixtures) are reported separately; rendered before/after + frontier output (CLI and self-contained HTML artifact in `<artifacts_dir>/<bundle>/`) is visually verified and free of layout/data defects.
6. **Must-fail controls**: Tests include negative controls that fail if (a) cumulative snapshots or cache/reasoning tokens are double-counted, (b) missing prices are coerced to `0`, (c) a confounded comparison emits a causal savings claim, (d) duplicate findings inflate unique bug count, or (e) a synthetic fixture is unlabeled or emitted as measured personal evidence.
7. **Clean repo gate**: `.harness/check.py` passes on the final tree with zero regressions.

Stop and report immediately if an existing runtime log format in fixtures is ambiguous in a way
that prevents non-double-counted attribution without an explicit schema rule. Take reversible defaults
for local rate-table schema and CLI subcommand names, and report them explicitly.
