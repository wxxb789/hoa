# Evidence — Passive Cost–Quality Mirror, Attribution & Tradeoff Frontier

Contract: [`docs/goals/archive/0002-passive-cost-quality-mirror.md`](../goals/archive/0002-passive-cost-quality-mirror.md)
Plan: [`docs/plans/2026-12-21-passive-cost-quality-mirror-plan.md`](../plans/2026-12-21-passive-cost-quality-mirror-plan.md)
Date: 2026-12-21 · Host: Windows x64, Python 3.15.3 (`pytest` 9.2.0, `ruff` 0.17.5)
Deliverables: `src/hoa_cli/history/usage.py`, `src/hoa_cli/mirror/` (models, rates, outcomes,
analyze, proposals, invariants, paths, compare, report, commands), `src/hoa_cli/data/mirror_rates.json`,
CLI registration in `src/hoa_cli/cli.py`, fixtures under `tests/fixtures/mirror/`,
`tests/fixtures/hoa.proposal.v1.json`, tests under `tests/hoa_cli/test_mirror_{usage,compare,report}.py`,
`docs/mirror.md`, `docs/plans/2026-12-21-passive-cost-quality-mirror-plan.md`, archived contract +
goals index, core-design status row, `CHANGELOG.md`, this record.

All commands below ran from the worktree root, sequentially, with real exit codes. No network
pricing fetch, model call, hook, background service, telemetry export, or default network call is
part of the Mirror.

## 1. Contract clause audit

| Contract clause | Result | Where |
|---|---|---|
| Strictly passive & local read-only: OMP/Pi, Claude Code, Codex rollout+SQLite, Cursor/Agy, GDD ledgers/runs, verified outcomes; no hooks/model requests/background services/telemetry/default network | met | `src/hoa_cli/history/usage.py` parsers, `src/hoa_cli/mirror/commands.py`; AST import-surface test in `test_mirror_report.py::test_overhead_reported_separately_and_mirror_import_surface_has_no_active_side_effects` rejects networking/subprocess/threading imports; read-only tree digest test |
| Measure idle overhead (zero when unused) and analysis overhead (wall ms + memory) separately | met | `overhead.idle` constant zeros and `overhead.analysis` measured with `time.perf_counter` + `tracemalloc` in `commands._measured`; same test asserts exact idle object, `method=tracemalloc.peak`, wall_ms >= 0, peak_memory_bytes > 0, turns count |
| Full attribution across parent/worker/subagents and GDD stages/retries/review/rework in a unified tree | met | `mirror/analyze.py` task/session resolution and role rollups; `test_mirror_usage.py::test_omp_pi_usage_normalization_and_subagent_worker_attribution`, `::test_gdd_ledger_and_run_state_attribution_roles_retries_review_rework` |
| Deduplicate cumulative usage snapshots via explicit `snapshot_mode` | met | Codex cumulative/delta preference and final-snapshot dedup plus SQLite duplicate-thread skip; `test_mirror_usage.py::test_codex_cumulative_snapshot_dedup_delta_preference_and_sqlite`; Claude result fallback test |
| Never double-count cache_read/cache_write/reasoning subsets; report all buckets explicitly | met | `UsageRecord` canonical token normalization, `total_tokens = input + output`; `test_mirror_usage.py::test_claude_cache_subsets_not_double_counted_and_result_fallback`, canonical Codex stream assertion (`1200`, not `1780`), must-fail tamper test in `test_mirror_report.py::test_invariants_and_must_fail_controls_for_reports` |
| Report coverage, provider, model, latency, and priced/estimated/unknown cost; missing data never zero | met | `analyze.py`, `rates.py`; `test_mirror_usage.py::test_missing_usage_stays_null_and_reports_partial_coverage`, `test_mirror_compare.py::test_missing_price_and_incomplete_usage_never_become_zero`; negative control tampers unknown cost to `0.0` and must raise |
| Link cost to accepted results, deduplicated confirmed unique defects by severity, regressions, first-pass, rework, human interventions | met | `mirror/outcomes.py` dedup by `defect_id` (highest severity retained, unconfirmed ignored), `aggregate_outcomes`; `test_mirror_compare.py::test_duplicate_findings_dedup_and_unconfirmed_ignored`, `::test_cost_per_accepted_result_includes_failures_retries_and_rework` |
| Cost per accepted result includes failed attempts/retries/rework in numerator | met | `analyze._cost_per_accepted_result` uses full task cost and complete-usage guard; `test_cost_per_accepted_result_includes_failures_retries_and_rework` (`450` tokens / `0.00045` USD / `450.0` value_tokens) |
| Marginal tokens and marginal spend per additional verified outcome only for matched comparable cohorts; zero/negative gains `undefined`/`dominated` | met | `compare.py` `_marginal`; canonical fixture `10x/2 bugs` yields `4500` tokens and `$0.0045`; `test_zero_and_negative_quality_gains_are_undefined_or_dominated` |
| Distributions median/IQR/p90, n, uncertainty bounds or small-n warning, explicit limitations | met | `analyze.distribution` (n, median, q1/q3/IQR, p90, min/max, bootstrap median 95% CI when n>=5, small-n warning otherwise) and `limitations` in every analysis report; rendered in HTML distributions table and text/JSON outputs |
| Refuse causal/savings claims on confounded/uncomparable baselines with exact structured warning | met | `compare._compare_metadata`, `_marginal`, `claims`; `test_mirror_compare.py::test_confounded_and_uncomparable_comparisons_refuse_causal_savings_claims`; must-fail tamper of causal flag/claim in report test |
| Before/after terminal text + structured JSON + self-contained HTML bundle in dedicated `<artifacts_dir>/<bundle>/` per workspace_paths convention, never repo/.tmp-artifacts, visually verified | met | `mirror/report.py`, `mirror/paths.py`; `test_mirror_report.py::test_html_bundle_location_self_contained_escaping_and_text_view`, `::test_artifact_root_inside_repo_or_tmp_artifacts_refused`; browser check §4 |
| Pareto frontier over candidate configurations/workflows | met | `compare._frontier`, canonical fixture Pareto ids `["baseline","candidate"]`; incomplete-dimension points are `rankable: false` with `missing_dimensions` |
| Selectable preference/budget profiles (`balanced`, `strict-quality`, `budget-capped`, custom CLI weights/caps), not one universal score | met | `compare._build_profiles`; `test_mirror_compare.py::test_profiles_selectable_custom_budget_and_weights`, canonical profile selections (`strict-quality=candidate`, `balanced=baseline`, `budget-capped=baseline`) |
| Reflection integration emits `hoa.proposal.v1` with `weakens_gate: false`, `data_origin`, `evidence_refs`, positive examples, hard negatives | met | `mirror/proposals.py`, `validate_proposal`; `tests/fixtures/hoa.proposal.v1.json`; `test_mirror_compare.py::test_canonical_proposal_fixture_and_non_weakening_validator`, `::test_canonical_synthetic_10x_tokens_for_2_extra_bugs` (`--proposals-out` JSONL round-trip) |
| Labeled synthetic `10x total tokens / 2 extra verified bugs` scenario visibly tagged `synthetic` in JSON/text/HTML; mislabeled as measured rejected fail-closed | met | `test_canonical_synthetic_10x_tokens_for_2_extra_bugs`, `test_mirror_compare.py::test_synthetic_mislabeling_is_rejected_fail_closed`, `test_mirror_report.py::test_html_bundle_location_self_contained_escaping_and_text_view` (`SYNTHETIC`, `NOT PERSONAL MEASURED EVIDENCE` in HTML/text), `proposals.validate_proposal` measured-with-synthetic-prose rejection |
| Duplicate findings count once; retries/rework included; missing usage/prices `unknown`/`null`; unequal baselines refuse claims | met | tests listed above plus canonical fixture `candidate` defects `high=1, medium=1, low=0` after duplicate `synthetic-bug-a` and unconfirmed `synthetic-bug-c` |
| Must-fail controls (a)-(e) fail closed | met | `test_mirror_report.py::test_invariants_and_must_fail_controls_for_reports` covers double-counted tokens, role-sum tamper, coverage inconsistency, synthetic causal-claim tamper, proposal `weakens_gate=true`, synthetic-labeled-measured; `test_mirror_compare.py::test_missing_price_and_incomplete_usage_never_become_zero` covers zero cost coercion; `test_duplicate_findings_dedup_and_unconfirmed_ignored` covers duplicate inflation; `test_synthetic_mislabeling_is_rejected_fail_closed` covers unlabeled/measured synthetic; confounded claim tamper covers refusal |
| Clean repo gate passes on final tree with zero regressions | increment checks pass; full gate exit 1 only from 8 pre-existing `tmux-agent-watch` stub failures on this Windows host (unchanged files, reproduced alone) — recorded in §2 | `python .harness/check.py` final-tree run output/counts in §2 |

## 2. Gates and test results

Observed red before implementation (initial fixture/test-first run):

```text
python -m pytest -q tests/hoa_cli/test_mirror_usage.py
ModuleNotFoundError: No module named 'hoa_cli.mirror'  (pytest exit 2)
```

Implemented-tree clause runs:

| Command | Output | Exit |
|---|---|---|
| `python -m pytest -q tests/hoa_cli/test_mirror_usage.py tests/hoa_cli/test_mirror_compare.py tests/hoa_cli/test_mirror_report.py` | `21 passed` | 0 |
| `python -m pytest -q tests/hoa_cli` | `164 passed, 48 subtests passed` | 0 |
| `python -m ruff check src/hoa_cli/mirror src/hoa_cli/history/usage.py tests/hoa_cli/test_mirror_*.py` | `All checks passed!` | 0 |
| `python -m ruff format --check src/hoa_cli/mirror src/hoa_cli/history/usage.py tests/hoa_cli/test_mirror_*.py` | formatted clean | 0 |
| `UV_DEFAULT_INDEX="$PIP_INDEX_URL" python .harness/check.py` | `19 passed, 1 failed, 1 skipped` (`pytest-core` 1190 passed / 9 failed / 10 skipped; 8 failures are unchanged pre-existing `tmux-agent-watch` tests on this Windows host; the ninth was the archived-contract path in `test_no_corporate_feeds`, fixed by staging the rename and re-verified: `13 passed`) | 1 |

The full gate ran after all source, test, fixture, and documentation changes below. Its only
increment-related failure (`test_no_corporate_feeds` reading the old tracked contract path before
the rename was staged) was fixed by staging the rename and re-verified with
`pytest -q .harness/tests/test_no_corporate_feeds.py` (`13 passed`, exit 0). The eight
`tmux-agent-watch` failures reproduce alone on this Windows host (`bash` resolves to a non-working
stub path for that test) and those files are unchanged from `HEAD`.

```text
== Public privacy scan
PASS  Public privacy scan (check_public_privacy: OK) [13.17s]
== Secret scan (gitleaks)
PASS  Secret scan (gitleaks) (gitleaks: no leaks found (1086 files)) [24.72s]
== Skill frontmatter
PASS  Skill frontmatter (check_frontmatter: 43 skills OK) [1.01s]
== Contract graph
PASS  Contract graph (contract graph: 43 skills, 11 artifacts, ok) [0.17s]
== Skill links
PASS  Skill links (sibling references OK; script commands OK) [8.09s]
== PEP 723 isolated script imports
PASS  PEP 723 isolated script imports (check_pep723_imports: 43 script(s) OK) [4.48s]
== External skills manifest
PASS  External skills manifest (external-skills manifest valid: compound-engineering-plugin=7in/32ex, mattpocock-skills=7in/32ex, noodle=0in/29ex, pstack=48in/12ex) [0.04s]
== Skill hygiene
PASS  Skill hygiene (skill hygiene clean: 43 curated skills checked (visible frontmatter: 10568/12000 bytes across 36 visible skills)) [1.58s]
== Document hygiene
PASS  Document hygiene (doc hygiene OK (40 doc(s) scanned; agent files: AGENTS.md=136L/9471B)) [1.19s]
== Catalog index drift
PASS  Catalog index drift (catalog indexes up to date (56 artifacts)) [3.82s]
== Plugin manifests and llms.txt drift
PASS  Plugin manifests and llms.txt drift (plugin manifests and llms.txt up to date (8 files)) [0.48s]
== Vendored shared scripts drift
PASS  Vendored shared scripts drift (vendored shared files up to date (38 copies)) [0.17s]
== PR bumps changed skills revision
SKIP  PR bumps changed skills revision (not a pull_request event) [0.00s]
== Ruff lint passes
PASS  Ruff lint passes (All checks passed!) [0.97s]
== Ruff formatting matches
PASS  Ruff formatting matches (14 files already formatted) [2.84s]
== Tracked text files use LF
PASS  Tracked text files use LF (1059 tracked files LF-clean) [1.68s]
== Core pytest suite passes
FAIL  Core pytest suite passes (exit 1) [1046.40s]
  1190 passed, 10 skipped, 9 failed (8 pre-existing tmux-agent-watch stub tests; 1 archived-contract path in test_no_corporate_feeds, re-verified 13 passed after staging the rename)
== gdd verdict matrix
PASS  gdd verdict matrix (verdict-matrix: 265 verdict cells + 3 stream cells + 1 sh cells + 2 boundary cells = 271 cells, 6 dimensions, 12 golden calls, 0 failed, 0.43s) [1.02s]
== gdd merge-gate mutation harness
PASS  gdd merge-gate mutation harness (mutation-harness: 48 mutations over 271 cells, 0 survived, 21.43s) [22.05s]
== Trigger cases offline gate
PASS  Trigger cases offline gate (PASS: 56 trigger cases valid (36/36 visible HOA skills covered; 98 runtime catalog skills; 'none' allowed in must_pick); baseline consistent (56/56 passed, model recorded-judge, 2026-12-20T10:43:54Z)) [5.70s]
== Evals pytest suite passes
PASS  Evals pytest suite passes (184 passed, 1 skipped, 19 subtests passed in 52.42s) [54.15s]
GATE: FAIL
EXIT:1
```

## 3. Canonical synthetic scenario measurements

Fixture: `tests/fixtures/mirror/canonical-synthetic/` (`baseline` and `candidate` each carry
`mirror-fixture.json` with `data_origin: "synthetic"`, one OMP session, and one verified outcome;
`rates.json` prices `acme/fixture-model` at input 1.0 / output 1.0 per million tokens).

| Metric | Baseline | Candidate | Result |
|---|---|---|---|
| canonical tokens | 1000 (input 600 + output 400) | 10000 (input 6000 + output 4000) | 10x ratio; delta 9000 |
| cost | `$0.001` priced | `$0.010` priced | delta `$0.009`; provenance `priced`, source `synthetic-fixture-rates`, effective date `2026-12-21` |
| accepted results | 1 | 1 | delta 0; cost per accepted result `$0.001` -> `$0.010` |
| unique defects by severity | high 0, medium 0, low 0 | high 1, medium 1, low 0 | duplicate `synthetic-bug-a` counted once; unconfirmed `synthetic-bug-c` excluded |
| verified outcomes | 1 | 3 | delta +2 |
| marginal tokens / +verified outcome | — | — | `4500.0` (`status: computed`) |
| marginal spend / +verified outcome | — | — | `$0.0045` (`status: computed`, provenance `priced`) |
| Pareto frontier | optimal | optimal | `pareto_ids: ["baseline","candidate"]` |
| profiles | balanced selects baseline; budget-capped selects baseline (baseline cost cap); strict-quality selects candidate | — | three selectable profiles with criteria |
| proposals | — | — | 1 proposal, `data_origin: synthetic`, `weakens_gate: false`, schema-valid |
| claims | — | — | `causal_claims_allowed: false`, `savings_claim: null`, warning `synthetic_data` |

Representative measured overhead from the canonical compare run (`--html`, bundle
`mirror-canonical-synthetic-20261221`):

```json
{
  "idle": {
    "hooks_registered": 0,
    "background_services": 0,
    "prompt_tokens": 0,
    "model_requests": 0,
    "network_calls": 0
  },
  "analysis": {
    "wall_ms": 12.024,
    "peak_memory_bytes": 51488,
    "method": "tracemalloc.peak",
    "turns": 2
  }
}
```

## 4. HTML bundle and visual verification

The canonical compare run wrote a self-contained bundle through the workspace-path resolver:

```text
<artifacts_dir>/mirror-canonical-synthetic-20261221/
  mirror-canonical-synthetic-20261221.html
  _mirror-canonical-synthetic-20261221.json
```

The resolved `artifacts_dir` is outside the git working tree (no files tracked in the repository
root or `.tmp-artifacts`). The bundle's data JSON is non-empty, the HTML contains inline `<style>`,
no external `http://`/`https://` links, no external script/stylesheet tags, and escapes hostile
cohort metadata (tests in `test_mirror_report.py`).

Visual verification used Chromium at 1440x1000 CSS pixels against the generated local file
(`file://.../mirror-canonical-synthetic-20261221.html`):

- Page title: `HOA Mirror — Cost–Quality Comparison`.
- Rendered body text includes `SYNTHETIC`, `SYNTHETIC LABELED SCENARIO — NOT PERSONAL MEASURED
  EVIDENCE`, `Baseline`, `Candidate`, `Pareto Frontier`, `balanced`, `strict-quality`,
  `budget-capped`, `4500`; raw JSON key `modality` is absent.
- DOM/layout metrics: `viewport=[1440,1000]`, `scrollWidth=1440` (no horizontal overflow),
  `scrollHeight=3562`, `sectionCount=9`, `tableCount=4`, `barCount=4`, `stylesheets=0`,
  `scripts=0`, `overflowElements=[]`, `badText=[]` (no NaN/undefined/Infinity/None text),
  synthetic banner visible with bounding rect `top=130, left=130, width=1180, height=49`.
- Browser console errors: `[]`; page errors: `[]`.
- Full-page screenshot captured by the browser (808x2000 preview reported by the browser; no layout
  or data defects observed in DOM and screenshot capture succeeded).

## 5. Must-fail controls and negative proofs

- **Double counting**: tampering `summary.tokens.total_tokens` so cache/reasoning subsets are added
  again fails `validate_analysis_report` (`total_tokens` mismatch); role-bucket tamper fails
  role-sum invariant; coverage tamper fails coverage invariant.
- **Missing price -> zero**: tampering `summary.cost.unknown.usd` to `0.0` fails invariant; real
  unpriced model report stays `unknown`, `complete: false`, `total_usd: null`, ratio
  `unknown_cost`.
- **Confounded causal claim**: tampering synthetic report `causal_claims_allowed` to `true` fails
  `validate_compare_report`; real confounded/uncomparable cohorts produce `confounded`/
  `uncomparable` warnings and null marginal/claims.
- **Duplicate findings inflation**: canonical duplicate `synthetic-bug-a` deduplicates to one
  high defect; test also checks duplicate across outcome rows; unconfirmed ignored.
- **Synthetic mislabeling**: `--data-origin measured` on synthetic inputs exits 2; tampered proposal
  `data_origin: measured` fails validator; tampered comparison proposal fails validator;
  `weakens_gate: true`/missing/non-bool fails validator.
- **Read-only**: baseline/candidate fixture tree digests are identical before/after compare;
  `--proposals-out` writes exactly the requested target and no sibling files.
- **Artifact boundary**: artifacts root inside the git working tree or with `.tmp-artifacts`
  segment exits 2 before any write.

## 6. Residual risks and limits

- Rate tables are supplied locally; the bundled default has no model rates, so an unconfigured
  installation reports `unknown` costs rather than fetching prices. Operators must maintain a
  pinned local `rates.json` (and `effective_date`) for priced spend comparisons.
- Bootstrap CIs are deterministic (`seed=0`, 200 resamples) and only emitted for `n >= 5`; small
  samples report an explicit warning and `ci_low`/`ci_high` null.
- Synthetic fixtures are illustrative arithmetic only; the report intentionally withholds causal
  or savings claims for synthetic, confounded, or uncomparable cohorts.
- The Mirror reads only supplied/discovered local files; it does not inspect arbitrary paths or
  provider cloud APIs. Its parsers cover the structured formats exercised by fixtures and tests;
  unknown future provider formats remain additive work.
- `hoa mirror` does not edit skills or adopt proposals; Goal 0004 owns explicit user-confirmed
  adoption and rollback.
- Host gate note: `uv build --wheel` in the unrelated wheel-packaging test needs a reachable
  Python package index or populated uv cache; on this host direct pypi.org handshakes failed, so
  the final gate was run with `UV_DEFAULT_INDEX` pointed at the operator's configured package feed
  (no repository files changed).
- Host gate note: the eight `skills/engineering/tmux-agent-control/scripts/tests/test_tmux_agent_watch.py`
  failures are pre-existing on this Windows host (`bash` resolves to `C:\Windows\system32\bash.exe`
  in the test runner environment and the stub exits before writing `watch.log`); no file in that
  skill is modified by this increment.
