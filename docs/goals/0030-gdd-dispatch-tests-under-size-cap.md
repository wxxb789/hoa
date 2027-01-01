# Goal 0030 — GDD dispatch and ledger tests fit the 1,000-line cap

Status: ready
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

[`TODO.md`](../../TODO.md) dates this 2027-01-31: a code file over 1,000 lines passes the
`file-size` gate only through a dated exception. Remove one of them without weakening the tests.

Observed at `8234ed9e`: the file is 1,435 lines (2,267 after `ruff format`) with 47 passing tests
(183 subtests), about two minutes with four workers. Four test modules import helpers from it
(`test_run_plan.py`, `test_run_plan_views.py`, `test_gdd_wave2.py`,
`test_gdd_config_and_omp_skills.py`).

## Material Scope & Non-Goals

- In scope: de-duplicate and table-drive `skills/change-delivery/gdd/scripts/tests/test_gdd.py`,
  split by behaviour where that reads better, drop the entry from `.harness/file_size_allow.toml`,
  and take the name out of the `TODO.md` item; whichever of Goals 0025-0031 lands last removes the
  item.
- A file made by a split is fully annotated: it gets no `ruff.toml` waiver and no
  `.harness/ty-baseline.json` entry.
- `GDD_RUNNER_PYTEST_TARGETS` in `.harness/check.py` names this file; it is what runs these tests on
  the Windows runner job. Nothing fails when a new test file is left off that list.
- `stress_windows.py` names `test_gdd.py::LaunchTests::test_live_run_blocks_and_stale_run_does_not`,
  and the flaky-test entry in `TODO.md` names a `LastRunAttributionTests` case. A moved test keeps
  both current.
- The file ships with the `gdd` skill, so the change raises that skill's `metadata.revision` and
  `project.version` (the `skill-revisions` gate checks both).
- Non-goals: production code, the other oversized files, and new test coverage.

## Done when

1. **Observable pass condition:**
   - `skills/change-delivery/gdd/scripts/tests/test_gdd.py` and every file split from it are at most
     1,000 lines by the `file-size` check's count, and `.harness/file_size_allow.toml` has no entry
     for it.
   - The suite proves what it proved before: no covered line or branch is lost, and every removed
     case or assertion is still held by a surviving one.
   - The cap is met by de-duplication, not by layout. Summed over the test files the change edits or
     creates, the `ruff format` line count falls, and it falls by at least as many lines as the
     committed count does. Blank lines are not removed to make room.
   - Every test module the split creates is listed in `GDD_RUNNER_PYTEST_TARGETS`, so the Windows
     runner job still runs those tests.
2. **Judging artifacts:**
   - `uv run --locked python .harness/check.py` passes.
   - `uv run --locked python -m pytest -n 4 skills/change-delivery/gdd/scripts/tests/test_gdd.py`
     (plus any split files) passes.
   - coverage.py with `branch = true` and `patch = subprocess`,
     `--source=skills/change-delivery/gdd/scripts --omit='*/tests/*'`, over the same pytest run:
     every line and branch arc covered in both of two base runs is covered at head. coverage.py is
     not a locked dependency; provide it for the measurement only.
   - Committed and `ruff format` line counts of each such file, base and head: `wc -l <path>` and
     `uv run --locked ruff format --stdin-filename <path> - < <path> | wc -l`.
   - For every case or assertion that disappears instead of moving into a table row, a C1 record
     naming the surviving case that fails on the same predicate:
     `skills/change-delivery/gdd/scripts/probe_mandate.py --verify-c1 <proof.json>` exits 0.
   - `GDD_RUNNER_PYTEST_TARGETS`, imported from `.harness/check.py` at head, contains every file
     split from `test_gdd.py`.
3. **Must-fail controls.** Each fault below turned the suite red at `8234ed9e`. At head, each must
   still be detected. Run
   `skills/verification/verification-probes/scripts/mutation_check.py --file <file> --anchor <anchor> --replacement <replacement> -- <the pytest command above>`
   in a disposable git worktree:

| File | Anchor | Replacement |
|---|---|---|
| `skills/change-delivery/gdd/scripts/gdd_stage.py` | `if hours is not None and hours > MAX_FULL_CYCLE_HOURS:` | `if False:` |
| `skills/change-delivery/gdd/scripts/gdd_launch.py` | `elif agent_run.observed_state(run_dir, state) != "running":` | `elif True:` |

   Deleting an allowlist entry while its file is still over the cap fails the `file-size` check with
   `over-cap`.
4. **Stop and report** if keeping the proof needs a production change, if an anchor above is missing
   or no longer unique, or if a removed predicate has no surviving case. Stop at 24h of active work;
   report active time and external wait separately.

**Evidence plan:** per file, the line count, formatted line count, collected test count, covered
lines and branch arcs, and the result of each fault, at the base and at the head on one machine. The
PR body records both columns.

**Mergeable alone:** yes. The change touches tests and gate bookkeeping only and needs no other
goal.
