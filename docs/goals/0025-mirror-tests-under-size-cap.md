# Goal 0025 — Mirror report and compare tests fit the 1,000-line cap

Status: ready
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

[`TODO.md`](../../TODO.md) dates this 2027-01-31: a code file over 1,000 lines passes the
`file-size` gate only through a dated exception. Remove two of them without weakening the tests.

Observed at `8234ed9e`: `test_mirror_report.py` is 1,065 lines (1,094 after `ruff format`) with 96
passing tests, and `test_mirror_compare.py` is 1,307 lines (1,309 after `ruff format`) with 35.

## Material Scope & Non-Goals

- In scope: de-duplicate and table-drive `tests/hoa_cli/test_mirror_report.py` and
  `tests/hoa_cli/test_mirror_compare.py`, split by behaviour where that reads better, drop both
  entries from `.harness/file_size_allow.toml`, and take the two names out of the `TODO.md` item;
  whichever of Goals 0025-0031 lands last removes the item.
- A file made by a split is fully annotated: it gets no `ruff.toml` waiver and no
  `.harness/ty-baseline.json` entry.
- The second fault below lets the CLI write into the checkout and leaves
  `.mirror-artifacts-should-not-exist/` behind, which then fails the next unmutated run. Remove it
  before the next run.
- Non-goals: production code, the other oversized files, and new test coverage.

## Done when

1. **Observable pass condition:**
   - `tests/hoa_cli/test_mirror_report.py`, `tests/hoa_cli/test_mirror_compare.py` and every file
     split from them are at most 1,000 lines by the `file-size` check's count, and
     `.harness/file_size_allow.toml` has no entry for either.
   - The suite proves what it proved before: no covered line or branch is lost, and every removed
     case or assertion is still held by a surviving one.
   - The cap is met by de-duplication, not by layout. Summed over the test files the change edits or
     creates, the `ruff format` line count falls, and it falls by at least as many lines as the
     committed count does. Blank lines are not removed to make room.
2. **Judging artifacts:**
   - `uv run --locked python .harness/check.py` passes.
   - `uv run --locked python -m pytest -n 4 tests/hoa_cli/test_mirror_report.py tests/hoa_cli/test_mirror_compare.py`
     (plus any split files) passes.
   - coverage.py with `branch = true` and `patch = subprocess`, `--source=src/hoa_cli`, over the
     same pytest run: every line and branch arc covered in both of two base runs is covered at head.
     coverage.py is not a locked dependency; provide it for the measurement only.
   - Committed and `ruff format` line counts of each such file, base and head: `wc -l <path>` and
     `uv run --locked ruff format --stdin-filename <path> - < <path> | wc -l`.
   - For every case or assertion that disappears instead of moving into a table row, a C1 record
     naming the surviving case that fails on the same predicate:
     `skills/change-delivery/gdd/scripts/probe_mandate.py --verify-c1 <proof.json>` exits 0.
3. **Must-fail controls.** Each fault below turned the suite red at `8234ed9e`. At head, each must
   still be detected. Run
   `skills/verification/verification-probes/scripts/mutation_check.py --file <file> --anchor <anchor> --replacement <replacement> -- <the pytest command above>`
   in a disposable git worktree:

| File | Anchor | Replacement |
|---|---|---|
| `src/hoa_cli/mirror/invariants.py` | `if total != input_tokens + output_tokens:` | `if False:` |
| `src/hoa_cli/mirror/paths.py` | `if (repo_root is not None and path.is_relative_to(repo_root)) or _checkout_ancestor(` | `if False and _checkout_ancestor(` |
| `src/hoa_cli/mirror/compare.py` | `missing.append("complete_outcomes")` | `pass` |
| `src/hoa_cli/mirror/compare.py` | `if declared is not None and declared != data_origin:` | `if False:` |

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
