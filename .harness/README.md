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
```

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
- `.harness/tests/` — harness self-tests (runner, real-YAML CI parity, wheel exclusion proof, lockfile hygiene)
- `.harness/waivers/` — committed exceptions (empty by default)
- `.harness/{generate_index.py,generate_manifests.py,vendor_shared.py,version.py}` — catalog/manifest/vendoring/revision tooling

## Statuses & Exit Codes

- `PASS` — invariant holds
- `FAIL` — invariant violated (any non-`PASS` on a required check rewrites to `FAIL`)
- `SKIP` — optional check could not run; emits `GATE: PASS (partial: <ids>)`
- `secrets` (`gitleaks`) is optional locally (`SKIP` if absent) and required under `CI=true` or `--ci`; missing `.gitleaks.toml` fails closed (exit `2`).
- Each `CheckSpec` declares when it is required with `required_when(ctx)` (default: always). `CheckContext` reads `CI` and
  `GITHUB_EVENT_NAME` once; `--list` and the verdict both use the same predicate.
- Exit codes: `0` pass, `1` check failure (or zero executed checks), `2` usage or harness setup error

## CI Wiring & Platform Limits

- `.github/workflows/ci.yml` (all GitHub Actions SHA-pinned):
  - `test` job (Ubuntu): installs pinned `gitleaks` (SHA-256 verified) and runs `uv run --locked python .harness/check.py`
  - `windows-cli` job (Windows): runs `uv run --locked python .harness/check.py --group cli-harness`
  - `gdd-runner` job (Linux + Windows matrix): runs `uv run --locked python .harness/check.py --group gdd-runner` (Linux adds private `tmux` test)
  - `gdd-observer` job (Linux + Windows matrix): installs pnpm deps and runs `uv run --locked python .harness/check.py --group gdd-observer`
  - `gdd-runner-macos` / `gdd-windows-stress` jobs: opt-in `workflow_dispatch` inputs (`run_macos`, `run_windows_stress`)
- PR-only checks (`skill-revisions`, `--base` privacy blob scan) activate when `GITHUB_EVENT_NAME` is set.
- Parallel tests: `pytest -n 4` on Windows (avoids CPU-contention on 5s launch guards) and `-n auto` on Linux.
- Packaging: `.harness/tests/test_wheel_packaging.py` builds a real wheel and asserts `hoa_cli` is present with zero `.harness/` entries.
