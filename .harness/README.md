# HOA Harness

Single repo-local verification entrypoint for `wxxb789/hoa`.

## Entrypoint

```sh
uv run --locked python .harness/check.py                        # all default checks (core and evals)
uv run --locked python .harness/check.py --group core           # static gates, gitleaks, ruff, eol, unit suites
uv run --locked python .harness/check.py --group evals          # trigger-eval offline gate + evals pytest suite
uv run --locked python .harness/check.py --group gdd-runner     # cross-platform GDD runner/route pytest contracts
uv run --locked python .harness/check.py --group gdd-observer   # Paseo gdd-observer plugin typecheck and Vitest
uv run --locked python .harness/check.py --group cli-harness    # hoa_cli and .harness/tests fast suite (Windows CI job)
uv run --locked python .harness/check.py --list                 # list check ids, groups, and titles
uv run --locked python .harness/check.py --json                 # machine-readable report (schema_version: 1)
uv run --locked python .harness/check.py --full                 # every check and every test file, as CI runs them
```

## Fast local gate

Outside CI and without `--full`, the gate does only the work the working tree needs:

- **Content addresses.** A scratch index lists every tracked and untracked, non-ignored file, and one
  `git hash-object --no-filters` gives each the blob id of its bytes on disk, with no end-of-line
  conversion or clean filter (the real index and the tree are untouched). Keys are built from blob
  ids, so invalidation is exact: the same bytes give the same key, any edited byte gives a new one,
  and nothing expires by time.
- **Pure checks** (`pure=True` in the registry) read only the working tree and the real index. A pass
  is stored under the tree, the index, the interpreter, the installed distributions, the keyed
  environment and the private denylist, and reused while all of them are unchanged. A check that
  names its `entry` scripts (the verdict matrix, the mutation harness) is keyed by the content of
  everything those scripts reach instead, so an unrelated edit does not re-run it. Editing a checker
  changes its key, because the checker is a file in the tree.
- **Affected tests.** `lib/affected.py` builds a dependency graph from the Python sources (imports,
  files named in string literals, `sys.path`-loaded modules, `conftest.py`), parsing only files whose
  blob changed, and every file again after `affected.py` changes. Some strings are not reads: a
  docstring, a path's step through the file's own directory, the paths and globs in `SCANS` and
  `LISTS`, and a skill's own name inside its package where a path goes on from it or it is the skill
  argument of `skill_config` (anywhere else the name still counts as a module); the module docstring
  states each rule. A test file re-runs when any file it can reach changed since it last passed. Tests
  that scan whole directories are listed in `affected.SCANS` with the globs they read, and tests that
  list directories in `affected.LISTS` (adding or removing a match re-runs them); pytest's
  configuration files above a test are its inputs too. The graph and those lists were checked
  against full-suite runs that logged every file each test opened and every directory it listed
  (zero misses) and against per-test coverage.
- **Checks run concurrently**; results print in registry order.
- Only passes are stored, and only when a second snapshot after the run equals the first, so an
  edit or commit made during a run is never recorded as passing. A run that sets history bounds
  (`PR_BASE_SHA`, `PUSH_BEFORE`, ...) also keys on the commits they and HEAD resolve to.

Not cached (always run): `pep723-imports` (reads the native parser outside the tree) and
`changesets` (compares with `origin/main`). CI-only
locally: `secrets` (gitleaks; CI requires it on every push and PR, and the local privacy scan covers
keys, tokens and home paths). `--list` marks each check's `scope`.

Cache: `${XDG_CACHE_HOME:-~/.cache}/hoa/check/` (Windows: `%LOCALAPPDATA%/cache/hoa/check/`);
`HOA_CHECK_CACHE_DIR` overrides it and an empty value turns it off. Deleting it is always safe.

CWD-independent: resolves the repository root from `__file__` (works from repo root, any subdirectory, or `$TEMP` via `uv run --locked --project <repo> python <repo>/.harness/check.py`).

## Dependencies

Python dependencies live in root `pyproject.toml` and `uv.lock`. Curated skill Python entrypoints require inline metadata in real top-level Python comments. For both required and opt-in metadata, the harness checks that uv selects the authored header and that its dependency names cover all non-local imports. It does not execute scripts, resolve their dependencies, or install anything at check time.

Before running `core`, the default gate, or the `cli-harness` tests, build the harness-only parser.
Install rustup and the platform's native build tools (such as MSVC on Windows); the parser directory
pins the Rust toolchain used by CI and local builds. From the repository root:

```sh
(cd .harness/pep723-native && cargo fetch --locked && cargo build --frozen)
```

The parser uses `uv-scripts` 0.0.110 from the `uv 0.14.0` launcher (`5fa93ac02c84eea0a6dd6eb672562b94d79a75a6`). The crate SHA-256 is `5bfaa2e3d1fbec9265e7ad05ffee13396c82a45ec30d2d2555e82ae2676755c0`; the adapter lock uses the registry versions and checksums from the crate's published `Cargo.lock`. Cargo verifies registry checksums at build provisioning.

The gate looks for the host debug binary in Cargo's configured target directory. The binary checks
its fingerprint against Cargo's current package file list, the Rust toolchain file, and any
crate-local Cargo config. Use the same crate and configuration for building and checking. If Cargo
reused an outdated build, run
`cargo clean -p hoa-pep723-native` in the parser directory before rebuilding. The gate does not build
the parser, download a toolchain, or fall back to another parser. The adapter is not part of any
skill or wheel.

The index EOL check requires Git 2.38 or later for `git ls-files --format`. It checks staged contents, not working-tree line endings, and fails on unmerged entries or index evidence exceeding the harness's 4 MB capture limit.

See [LOC scanner declarations](shared/loc-scan-inputs.md) for carried inputs, historical evidence, and Git attributes.

The `file-size` check runs the same scanner over the whole repository: a tracked code file, tests
included, over 1000 lines fails unless `.harness/file_size_allow.toml` declares it with a `reason` and a
`due` date (an unquoted TOML date); the matching dated item in `TODO.md` is for people, not parsed. An entry whose file is back under the cap
fails too, so delete it in the change that shrinks the file.

## Layout

- `.harness/check.py` — data-driven Tier B runner (in-process static checks + shared `CheckContext`)
- `.harness/checks/` — check modules (`check_*.py`, including `check_secrets.py` using `.gitleaks.toml`
  and `check_type_hint_debt.py`, which keeps the `ANN` waivers in `ruff.toml` shrinking)
- `ty-baseline.json` — existing `ty` errors; the `type-check` gate fails on a new error or a stale
  entry. Refresh with `uv run --locked python -m ty check --update-baseline` after fixing errors.
  Entries carry a rule and columns but no line number, so a fix and a new error of the same rule at
  the same columns in one file cancel out; the gate cannot tell them apart.
- `.harness/lib/` — shared plumbing (`proc.py`, `result.py`, `worktree.py`, `shell_tokens.py`, `skill_paths.py`, `skill_metadata.py`, `catalog.py` for the catalog rules that generators, checks, and trigger evals share, `markdown_doc.py`, the Markdown citations with line numbers that the link checks read, and `generated.py`, the drift check and write mode shared by the three generators)
- `.harness/shared/` — canonical vendored sources copied into skills by `.harness/vendor_shared.py`
- `.harness/pytest/` — the suite plugin that `pytest.ini` loads (`-p hoa_suite`): it turns off `gh`
  telemetry and, on Windows, puts the test process and its Python children under the no-window guard
  in `pytest/nowindow/`. Never add `pytest/__init__.py`: the folder would then replace the installed
  `pytest` wherever `.harness` is on `sys.path`
- `.harness/tests/` — harness self-tests (runner, real-YAML CI parity, wheel exclusion proof, lockfile hygiene)
- `.harness/waivers/` — committed exceptions (empty by default)
- `.harness/{generate_index.py,generate_manifests.py,vendor_shared.py,changesets.py}` — catalog/manifest/vendoring/release tooling

## Statuses & Exit Codes

- `PASS` — invariant holds
- `FAIL` — invariant violated (any non-`PASS` on a required check rewrites to `FAIL`)
- `SKIP` — optional check could not run; emits `GATE: PASS (partial: <ids>)`
- `secrets` (`gitleaks`) is optional locally (`SKIP` if absent) and required under `CI=true` or `--ci`; missing `.gitleaks.toml` fails closed (exit `2`).
- Each `CheckSpec` declares when it is required with `required_when(ctx)` (default: always). `CheckContext` reads `CI` and
  `GITHUB_EVENT_NAME` once; `--list` and the verdict both use the same predicate.
- Exit codes: `0` pass, `1` check failure (or zero executed checks), `2` usage or harness setup error
- `CI=true`, `--ci` and `--full` run every check and every test file with no cache.

## CI Wiring & Platform Limits

- `.github/workflows/ci.yml` (all GitHub Actions SHA-pinned):
  - `test` job (Ubuntu): installs pinned `gitleaks` (SHA-256 verified) and runs `uv run --locked python .harness/check.py`
  - `windows-cli` job (Windows): runs `uv run --locked python .harness/check.py --group cli-harness`
  - `gdd-runner` job (Linux + Windows matrix): runs `uv run --locked python .harness/check.py --group gdd-runner` (Linux adds private `tmux` test)
  - `gdd-observer` job (Linux + Windows matrix): installs pnpm deps and runs `uv run --locked python .harness/check.py --group gdd-observer`
  - `gdd-runner-macos` / `gdd-windows-stress` jobs: opt-in `workflow_dispatch` inputs (`run_macos`, `run_windows_stress`)
- `.github/workflows/release.yml`: `workflow_dispatch` only; pushes `release/v<version>` (see
  [Releasing](#releasing)).
- PR-only checks (`changesets`, `--base` privacy blob scan) activate when `GITHUB_EVENT_NAME` is set.
- Parallel tests: `pytest -n 4` on Windows (avoids CPU-contention on 5s launch guards) and `-n auto` on Linux.
- Packaging: `.harness/tests/test_wheel_packaging.py` builds a real wheel and asserts `hoa_cli` is present with zero `.harness/` entries.

## Releasing

Nothing releases by itself. With your own `gh` login:

1. `gh workflow run release.yml`, then wait for the run. It refuses without `changes/*.md` or
   without a successful CI run on the tip of `main`, and pushes `release/v<version>`.
2. `gh pr create --base main --head release/v<version> --title "chore(release): v<version>"`,
   then pass the usual merge gate.
3. `gh pr merge <n> --squash --match-head-commit <head sha>`.
4. `git fetch origin main`, then
   `git tag v<version> <merge sha> && git push origin v<version>`.

If `main` moves before the merge, close the PR, delete the branch and start again.
