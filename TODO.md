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
| `src/hoa_cli/history/usage.py` (2,321 LOC) | Oversized single module mixing six host-specific usage parsers, cumulative snapshot deduplication, and GDD ledger ingestion; slows targeted review and change localization. | OMP, Claude, Codex cumulative `token_count`, Pi, Cursor/Agy, and GDD ledger extractors share one 2.3k-LOC file (pricing already lives separately in `mirror/rates.py`). | Split host-specific parsers into focused sibling modules behind the existing public façade in `usage.py` without changing parser contracts. | `pytest tests/hoa_cli/test_mirror_usage.py tests/hoa_cli/test_mirror_report.py` + Standalone Challenge `PRESERVED` |
| `src/hoa_cli/decisions/cascade.py` (1,062 LOC) | Combines Tier-1/Tier-2 cascade evaluation, dual-run shadow metrics, sampled negative selection, and sanitized outcome export in one >1k-LOC file. | Cascade scoring/shadow comparison and sanitized outcome snapshot export are interleaved in one module. | Separate pure cascade/shadow math from sanitized outcome export serialization; keep CLI command entry surface unchanged. | `pytest tests/hoa_cli/test_decision_cascade.py tests/hoa_cli/test_decisions.py` + Challenge `PRESERVED` |
| `src/hoa_cli/mirror/analyze.py` (1,053 LOC) | Combines cohort input discovery, GDD session reconciliation, coverage/latency/distribution aggregation, and rollup construction in one >1k-LOC file (Pareto comparison and report rendering already live in `compare.py` and `report.py`). | `discover_cohort`, `_reconcile_gdd_sessions`, distribution stats, and outcome rollup assembly share one file. | Separate cohort discovery / GDD reconciliation from rollup distribution analytics while preserving exact JSON rollup output. | `pytest tests/hoa_cli/test_mirror_compare.py tests/hoa_cli/test_mirror_report.py` + Challenge `PRESERVED` |
| `evals/next_change_eval.py` (1,006 LOC) | Slightly exceeds 1,000 LOC; bundles git diff/workspace evidence helpers, follow-up change evaluation, and reverse-alignment comprehension scoring in one script. | Git evidence extraction, follow-up change scoring, and reverse-align checks share one 1,006-LOC file. | Extract reverse-align comprehension scoring or shared git-evidence validation into a focused helper so each file stays well under 1,000 LOC. | `pytest evals/tests/test_next_change_eval.py` + Challenge `PRESERVED` |
| `skills/gdd/gdd/scripts/agent_run.py` (1,025 LOC) | Exceeds 1,000 LOC; combines route loading, detached supervisor lifecycle, NDJSON event-stream folding, and CLI subcommands (not vendored by `.harness/vendor_shared.py`). | `fold_message_events`, route loading, `start_locked`, and CLI command handlers share one file. | Extract pure event-stream folding / usage accounting helper only if net LOC and complexity drop cleanly without breaking route tests. | `pytest skills/gdd/gdd/scripts/tests/test_agent_run.py` + Challenge `PRESERVED` |
| `src/hoa_cli/mirror/profile_sources.py` (952 LOC) / `src/hoa_cli/personal/skillfile.py` (980 LOC) / `src/hoa_cli/reflex/retrieve.py` (930 LOC) | Near the 1,000 LOC boundary after Goal 0004/0005 safety hardening. | Bounded grammar, directive parsing, and host transcript scanning grew across review rounds. | Audit for dead helpers or duplicated normalization across `personal/`, `mirror/`, and `reflex/` during `ce-simplify-code` pass; do not churn stable public APIs. | Full `uv run --locked python .harness/check.py` + Challenge `PRESERVED` |
