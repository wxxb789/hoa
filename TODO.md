# Maintenance

- **Compatibility candidates:** Check external callers before removing the hidden `start` flags
  registered in `main` in [agent_run.py](skills/change-delivery/gdd/scripts/agent_run.py). The
  [OMP route](skills/change-delivery/gdd/scripts/routes/omp.py) accepts `--backend` (warns)
  and forwards `--profile`; the [DSH route](skills/change-delivery/gdd/scripts/routes/dsh.py)
  accepts `--session-id` as a resume alias. The tracked direct calls are in
  `test_legacy_start_flags` in the respective route suites.
- **Keep the OMP forwarder:** `skills/change-delivery/gdd/scripts/omp-run.sh` is a documented POSIX
  entry point in [gdd's OMP route dispatch rules](skills/change-delivery/gdd/references/routes/omp.md#dispatch).
  See `test_t15_omp_headless_forwarder_resolves_the_sibling_runner` in
  [test_agent_run.py](skills/change-delivery/gdd/scripts/tests/test_agent_run.py).
- **2027-04: Ubuntu 22.04 leaves standard support.** Raise `TMUX_MIN_VERSION` to 24.04's 3.4
  in [agent_run.py](skills/change-delivery/gdd/scripts/agent_run.py). Update the 3.2a documentation in
  [transport.md](skills/change-delivery/gdd/references/transport.md#headless-platform-rules),
  [run-failure-modes.md](skills/change-delivery/gdd/references/run-failure-modes.md) (detach-mode table),
  [omp.md](skills/change-delivery/gdd/references/routes/omp.md#dispatch),
  and [dsh/configuration.md](skills/change-delivery/gdd/references/routes/dsh/configuration.md). Update the default version
  in `SUPERVISOR` and the cases in `test_tmux_version_floor` in
  [test_detach_supervisors.py](skills/change-delivery/gdd/scripts/tests/test_detach_supervisors.py).
- **2027-01: Test files over 1000 lines.** Shrink each test file listed with `due = 2027-01-31` in
  [file_size_allow.toml](.harness/file_size_allow.toml) by de-duplication and table-driven cases,
  then drop its entry: tests/test_gdd_nonconvergence.py, skills/change-delivery/gdd/scripts/tests/test_gdd.py,
  tests/hoa_cli/test_mirror_compare.py, tests/hoa_cli/test_decision_cascade.py,
  tests/hoa_cli/test_decisions.py,
  tests/hoa_cli/test_reflect_learn_evolve.py, tests/hoa_cli/test_reflex_distill_sentinel.py,
  tests/hoa_cli/test_mirror_report.py, evals/test_judge_trigger_evals.py,
  skills/change-delivery/gdd/scripts/tests/test_review_evidence.py.
- **2027-02: GDD runner modules over 1000 lines.** Split skills/change-delivery/gdd/scripts/nonconvergence.py,
  skills/change-delivery/gdd/scripts/gdd.py and skills/change-delivery/gdd/scripts/agent_run.py by behavior once the
  session-log decoder and live-view goals have landed, then drop their entries in
  [file_size_allow.toml](.harness/file_size_allow.toml).
- **Known flaky test (2026-12-29):**
  `LastRunAttributionTests::test_last_run_reports_observed_state_and_maps_others_to_unknown` in
  [test_gdd.py](skills/change-delivery/gdd/scripts/tests/test_gdd.py) can fail on the `gdd-runner
  (windows-latest)` CI job when temp-dir cleanup raises `OSError: [WinError 145] The directory is
  not empty` on `gdd-test-*/state`. The root [conftest.py](conftest.py) now turns off gh telemetry,
  whose detached child was the likely writer (inference, 2026-12-31). Drop this entry after a month
  of CI runs without the failure; if it recurs, the writer is something else.
- **Pre-existing defects found by the PR #377 cross-model review (2026-12-31).** Each was
  reproduced and is unchanged from before the category move; fix each with a must-fail test:
  - [agent_run.py](skills/change-delivery/gdd/scripts/agent_run.py) (P2): a content block whose
    `text` is not a string raises `TypeError` in `text_parts` through `LiveView.observe`. The stdout
    reader thread dies, the pipe stops draining, and the completion event is never folded. Keep only
    string parts, and keep the reader alive on an observe error.
  - agent_run.py (P3): `kill` reports success from the `finalized` marker even when the runner
    noted that the agent survived TERM and KILL; check the recorded agent pid's liveness.
  - [gdd_commit.py](skills/change-delivery/gdd/scripts/gdd_commit.py) (P3): a gate found through a
    relative `PATH` entry resolves against the caller's directory, not `--repo`.
  - [batch_audit.py](skills/repo-engineering/gdd-consolidate/scripts/batch_audit.py) (P3, advisory
    output): an added line starting with `++` is taken for a file header, so its marker is lost and
    later line numbers shift; merge commits add no touched files; an added file in an existing
    module area is reported as a new module area; a quoted `diff --git` header keeps the previous
    file's path.
- **Managed resume deferred:** `gdd.py stage --resume-run` is not implemented; the design is in the
  2026-11-21 GDD resume-cap pre-review.

<a id="architecture-debt-goal-0010-consolidation-candidates"></a>

## Architecture Debt (Goal 0010 Consolidation)

| Location | Disposition | Evidence |
|---|---|---|
| `src/hoa_cli/history/usage.py` | **Resolved.** The public facade delegates to `usage_common.py`, `usage_hosts.py`, `usage_codex.py`, `usage_codex_reconcile.py`, and `usage_gdd.py`. Cross-package callers now use promoted public names instead of private imports. The AST guard covers all usage modules and their reachable Mirror and History dependencies. | PR #274 (`83c1b03`) |
| `src/hoa_cli/decisions/cascade.py` | **Resolved.** Sanitized outcome export moved to `outcome_export.py`; cascade and shadow evaluation remain in `cascade.py`. | PR #274 (`83c1b03`) |
| `src/hoa_cli/mirror/analyze.py` | **Resolved.** Cohort discovery and GDD session reconciliation moved to `cohort.py`; rollup analysis remains in `analyze.py`. | PR #274 (`83c1b03`) |
| `evals/next_change_eval.py` | **Resolved.** Reverse-alignment comprehension scoring moved to `comprehension_eval.py`; shared change evidence moved to `_change_evidence.py`. | PR #274 (`83c1b03`) |
| `src/hoa_cli/mirror/profile_sources.py`, `src/hoa_cli/personal/skillfile.py`, and `src/hoa_cli/reflex/retrieve.py` | **Resolved.** The consolidation shares strict JSON parsing, canonical JSON hashing, and advisory locking through `io.py` (`loads_strict_json`, `loads_quoted_strict_json`, `sha256_canonical_json`, `advisory_file_lock`), and uses GDD readers from `history/usage_gdd.py` (`read_gdd_ledger`, `read_gdd_run_states`). It renamed the history record to `ExternalOutcome` and expanded `RUFF_FORMAT_TARGETS`. Reflex now shares Learn's [journal projection and scope matching](docs/core-design.md#32-learn-journal-retrieval). | PR #275 (`80557a1`) and the Goal 0010 Learn↔Reflex seal |
| `skills/change-delivery/gdd/scripts/agent_run.py` (1,025 LOC) | **Retained unchanged.** The standalone PEP 723 script stayed outside the batch rather than being split for size alone. | Goal 0010 scope |
| `.harness/shared/challenge.py` (994 LOC), `skills/change-delivery/gdd/scripts/gdd.py` (995 LOC), and `skills/change-delivery/gdd/scripts/nonconvergence.py` (966 LOC) | **Retained unchanged.** None of these Goal 0008 files violates the 1,000 LOC scan threshold. | PR #267 (`1a9a2f1`); unchanged in Goal 0010 |
