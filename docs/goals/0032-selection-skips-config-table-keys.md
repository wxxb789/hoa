# Goal 0032 — Test selection ignores the skill names in the config module's per-skill tables

Status: ready
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

The local gate re-runs a test file when a file it can reach changed. Inside the `gdd` package,
`.harness/lib/affected.py` counts the string `"gdd"` as the module `gdd.py` unless its position shows
it is only the skill's name. The keys of `REPO_ALLOWED_KEYS` and `OPERATOR_STRUCTURED_TABLES` in
`skill_config.py` are skill names too, but they still count. So a test that reaches the config
module also appears to reach `gdd.py` and what it imports.

Measured at `8234ed9e` (124 test files), with and without those keys skipped:

| Changed script (in `gdd/scripts/`) | Test files selected now | With the keys skipped |
|---|---|---|
| `gdd.py` | 61 | 33 |
| `gdd_stage.py` | 61 | 33 |
| `nonconvergence.py` | 61 | 33 |
| `agent_run.py` | 61 | 48 |

29 test files lose inputs and none gains one. A full-suite trace of file opens and directory listings,
made while the current rule was developed (#381), showed the same misses with and without this change.

## Material Scope & Non-Goals

- In scope: those keys make no read; the module docstring and `.harness/README.md` state the rule;
  `.harness/tests/test_affected_graph.py` gets rows for it.
- Non-goals: the other places where a skill name still counts (`SKILL = "gdd"`, an argument of
  `env_path`), and the `SCANS` and `LISTS` registries.

## Done when

1. **Observable pass condition:**
   - A key of either module-level table in a file named `skill_config.py` adds no dependency on the
     module of that name. The same literal elsewhere in that file, and the same tables in a file of
     another name, still count.
   - Each of the four counts in the table is lower at head than on the base.
2. **Judging artifacts:**
   - `uv run --locked python .harness/check.py` passes.
   - `uv run --locked python -m pytest .harness/tests/test_affected_graph.py` passes.
   - The counts, base and head, from a POSIX shell at the repository root with the tree committed:

     ```sh
     uv run --locked python -c '
     import subprocess, sys
     sys.path.insert(0, ".harness/lib")
     import affected
     rows = subprocess.run(["git", "ls-files", "-s", "-z"], capture_output=True, check=True).stdout.decode().split("\0")
     blobs = {row.split("\t", 1)[1]: row.split()[1] for row in rows if row}
     graph = affected.build(blobs, blobs, lambda path: open(path, "rb").read(), {})
     for name in ("gdd.py", "gdd_stage.py", "nonconvergence.py", "agent_run.py"):
         target = "skills/change-delivery/gdd/scripts/" + name
         print(name, sum(target in affected.inputs(graph, test).read for test in graph.tests), "of", len(graph.tests))
     '
     ```

   - A trace of the whole suite at head, with an audit hook on `open`, `os.listdir`, `os.scandir` and
     `_winapi.CopyFile2` recording (test file, path) pairs. No traced pair that the base's
     `affected.inputs` covers is missing from the head's.
3. **Must-fail controls:**
   - removing the rule turns a new row of `test_affected_graph.py` red;
   - widening it to the keys of every dict, or to every file, turns a row that expects the read red.
4. **Stop and report** if the trace finds a test that opens a file the new graph no longer reaches,
   or at 24h of active work. Report active time and external wait separately.

**Evidence plan:** the four counts and the trace's uncovered pairs, base and head; the failing row
for each must-fail control.

**Mergeable alone:** yes. It changes the local selection only; CI runs the whole suite either way.
