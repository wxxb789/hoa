# Maintenance

- **Compatibility candidates:** Check external callers before removing the hidden `start` flags
  registered in `main` in [agent_run.py](skills/gdd/gdd/scripts/agent_run.py). The
  [OMP route](skills/gdd/gdd/scripts/routes/omp.py) accepts `--backend` (warns)
  and forwards `--profile`; the [DSH route](skills/gdd/gdd/scripts/routes/dsh.py)
  accepts `--session-id` as a resume alias. The tracked direct calls are in
  `test_legacy_start_flags` in the respective route suites.
- **Keep the OMP forwarder:** `skills/gdd/gdd/scripts/omp-run.sh` is a documented POSIX
  entry point in [gdd's OMP route dispatch rules](skills/gdd/gdd/references/routes/omp.md#dispatch).
  See `test_t15_omp_headless_forwarder_resolves_the_sibling_runner` in
  [test_agent_run.py](skills/gdd/gdd/scripts/tests/test_agent_run.py).
- **2027-04: Ubuntu 22.04 leaves standard support.** Raise `TMUX_MIN_VERSION` to 24.04's 3.4
  in [agent_run.py](skills/gdd/gdd/scripts/agent_run.py). Update the 3.2a documentation in
  [transport.md](skills/gdd/gdd/references/transport.md#headless-platform-rules),
  [run-failure-modes.md](skills/gdd/gdd/references/run-failure-modes.md) (detach-mode table),
  [omp.md](skills/gdd/gdd/references/routes/omp.md#dispatch),
  and [dsh/configuration.md](skills/gdd/gdd/references/routes/dsh/configuration.md). Update the default version
  in `SUPERVISOR` and the cases in `test_tmux_version_floor` in
  [test_detach_supervisors.py](skills/gdd/gdd/scripts/tests/test_detach_supervisors.py).
- **Managed resume deferred:** `gdd.py stage --resume-run` is not implemented; the design is in the
  2026-11-21 GDD resume-cap pre-review.

## Architecture Debt (Goal 0010 Consolidation Candidates)

Tracked for the post-feature Architecture Improvements & Code Simplification campaign
(`gdd-consolidate` + `ce-simplify-code`, Goal `0010`). Each entry records observed file size /
coupling friction, concrete location, proposed simplification, and mechanical proof bar.

| Location | Observed Friction / Impact | Concrete Example | Proposed Simplification | Proof Bar |
|---|---|---|---|---|
| `src/hoa_cli/history/usage.py` (2,321 LOC) | Oversized single module mixing multi-host transcript parsers, snapshot deduplication, and pricing attribution; slows targeted review and change localization. | Codex cumulative `token_count`, Claude/OMP/Pi/Cursor/Agy extractors, and pricing tables share one 2.3k-LOC file. | Split along deep-module boundaries (`usage_models.py`, per-host extractors, `pricing.py`) behind one stable public façade in `usage.py`. | `pytest tests/hoa_cli/test_mirror_usage.py tests/hoa_cli/test_mirror_report.py` + Standalone Challenge `PRESERVED` |
| `src/hoa_cli/decisions/cascade.py` (1,062 LOC) | Combines cascade routing, dual-run shadow comparison, sampled negative auditing, and outcome export orchestration in one >1k-LOC file. | Pack execution, Tier-1/Tier-2 routing, shadow comparison, and JSONL outcome export interleaved. | Separate pure routing/shadow math from outcome export I/O; keep CLI command entry surface unchanged. | `pytest tests/hoa_cli/test_decision_cascade.py tests/hoa_cli/test_decisions.py` + Challenge `PRESERVED` |
| `src/hoa_cli/mirror/analyze.py` (1,053 LOC) | Aggregates rollup loading, Pareto frontier computation, profile rendering, and CLI formatting in one >1k-LOC module. | Synthetic 10x/2 fixture generation and rollup statistics sit beside report formatting. | Split rollup analytics from report/frontier presentation while preserving exact JSON/text output schema. | `pytest tests/hoa_cli/test_mirror_compare.py tests/hoa_cli/test_mirror_report.py` + Challenge `PRESERVED` |
| `evals/next_change_eval.py` (1,006 LOC) | Slightly exceeds 1,000 LOC threshold; bundles hidden next-change maintainability harness and reverse-align comprehension checks together. | Maintainability runner and reverse-align scorer share one script. | Split reverse-align comprehension scorer into a focused helper or tighten shared subprocess/fixture helpers. | `pytest evals/test_eval_harness.py` + Challenge `PRESERVED` |
| `skills/gdd/gdd/scripts/agent_run.py` (1,025 LOC) | Exceeds 1,000 LOC; combines route loading, detached supervisor lifecycle, event stream parsing, and CLI subcommands. | `start_locked`, stream accounting, and CLI parser share one script (also vendored). | Extract pure event/stream accounting helper (keeping `vendor_shared.py --check` 0-drift) only if net LOC and complexity drop cleanly. | `pytest skills/gdd/gdd/scripts/tests/test_agent_run.py` + `vendor_shared.py --check` |
| `src/hoa_cli/mirror/profile_sources.py` (952 LOC) / `src/hoa_cli/personal/skillfile.py` (980 LOC) / `src/hoa_cli/reflex/retrieve.py` (930 LOC) | Near the 1,000 LOC boundary after Goal 0004/0005 safety hardening. | Bounded grammar, directive parsing, and host transcript scanning have grown organically across review rounds. | Audit for dead helpers or duplicated normalization across `personal/`, `mirror/`, and `reflex/` during `ce-simplify-code` pass; do not churn stable public APIs. | Full `uv run --locked python .harness/check.py` + Challenge `PRESERVED` |
