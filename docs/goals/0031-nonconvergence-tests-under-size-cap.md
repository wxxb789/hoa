# Goal 0031 — GDD nonconvergence tests fit the 1,000-line cap

Status: ready
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

[`TODO.md`](../../TODO.md) dates this 2027-01-31: a code file over 1,000 lines passes the
`file-size` gate only through a dated exception. Remove one of them without weakening the tests.

Observed at `8234ed9e`: the file is 1,577 lines (2,117 after `ruff format`) with 63 passing tests:
249 s with four workers on a shared Windows workstation, and more than 590 s in one process. The
slowest case takes 85 s.

## Material Scope & Non-Goals

- In scope: de-duplicate and table-drive `tests/test_gdd_nonconvergence.py`, split by behaviour
  where that reads better, drop the entry from `.harness/file_size_allow.toml`, and take the name
  out of the `TODO.md` item; whichever of Goals 0025-0031 lands last removes the item.
- A file made by a split is fully annotated: it gets no `ruff.toml` waiver and no
  `.harness/ty-baseline.json` entry.
- Merging cases into one test is bounded by the 120 s per-test timeout in `pytest.ini`.
- Making the suite faster is Goal 0034; this goal only has to keep it from getting slower.
- Non-goals: production code, the other oversized files, and new test coverage.

## Done when

1. **Observable pass condition:**
   - `tests/test_gdd_nonconvergence.py` and every file split from it are at most 1,000 lines by the
     `file-size` check's count, and `.harness/file_size_allow.toml` has no entry for it.
   - The suite proves what it proved before: no covered line or branch is lost, and every removed
     case or assertion is still held by a surviving one.
   - The cap is met by de-duplication, not by layout. Summed over the test files the change edits or
     creates, the `ruff format` line count falls, and it falls by at least as many lines as the
     committed count does. Blank lines are not removed to make room.
2. **Judging artifacts:**
   - `uv run --locked python .harness/check.py` passes.
   - `uv run --locked python -m pytest -n 4 tests/test_gdd_nonconvergence.py` (plus any split files)
     passes.
   - coverage.py with `branch = true` and `patch = subprocess`,
     `--source=skills/change-delivery/gdd/scripts --omit='*/tests/*'`, over the same pytest run:
     every line and branch arc covered in both of two base runs is covered at head. coverage.py is
     not a locked dependency; provide it for the measurement only.
   - Committed and `ruff format` line counts of each such file, base and head: `wc -l <path>` and
     `uv run --locked ruff format --stdin-filename <path> - < <path> | wc -l`.
   - For every case or assertion that disappears instead of moving into a table row, a C1 record
     naming the surviving case that fails on the same predicate:
     `skills/change-delivery/gdd/scripts/probe_mandate.py --verify-c1 <proof.json>` exits 0.
   - The coverage runs pass `--timeout=600`: the slowest case is near the 120 s limit of
     `pytest.ini` before coverage slows it.
   - Wall time of that four-worker pytest command, base and head run back to back on one machine:
     the head is not more than 20% slower.
3. **Must-fail controls.** Each fault below turned the suite red at `8234ed9e`. At head, each must
   still be detected. Run
   `skills/verification/verification-probes/scripts/mutation_check.py --file <file> --anchor <anchor> --replacement <replacement> -- <the pytest command above>`
   in a disposable git worktree:

| File | Anchor | Replacement |
|---|---|---|
| `skills/change-delivery/gdd/scripts/nonconvergence.py` | `if repeated:` | `if False:` |
| `skills/change-delivery/gdd/scripts/nonconvergence.py` | `for kind, paths in _drift(oracle).items()` | `for kind, paths in {}.items()` |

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
