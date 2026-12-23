# HOA Harness

Single repo-local verification entrypoint for `wxxb789/hoa`.

## Entrypoint

```sh
uv run --locked python .harness/check.py                        # all default checks (core + evals)
uv run --locked python .harness/check.py --group core           # static gates, gitleaks, ruff, eol, unit suites
uv run --locked python .harness/check.py --group evals          # trigger-eval offline gate + evals pytest suite
uv run --locked python .harness/check.py --group gdd-runner     # cross-platform GDD runner/route pytest contracts
uv run --locked python .harness/check.py --group gdd-observer   # Paseo gdd-observer plugin typecheck and Vitest
uv run --locked python .harness/check.py --group cli-harness    # hoa_cli and .harness/tests fast suite (Windows CI job)
uv run --locked python .harness/check.py --group dsv41f-enhance # dsv41f-enhance Node/Bun tests and TypeScript typecheck
uv run --locked python .harness/check.py --list                 # list check ids, groups, and titles
uv run --locked python .harness/check.py --json                 # machine-readable report (schema_version: 1)
```

CWD-independent: resolves the repository root from `__file__` (works from repo root, any subdirectory, or `$TEMP` via `uv run --locked --project <repo> python <repo>/.harness/check.py`).

## Dependencies

All Python runtime and harness dependencies live in one place: root `pyproject.toml` (explicit public PyPI `[[tool.uv.index]]`) + committed `uv.lock`. Curated skill Python entrypoints (`if __name__ == "__main__"`) require a self-contained PEP 723 `# /// script` comment block because `npx skills` installs each folder standalone. Repository-only scripts need not declare a block, but any declared block must be valid and account for the script's third-party imports.

The index EOL check requires Git 2.38 or later for `git ls-files --format`. It checks staged contents, not working-tree line endings, and fails on unmerged entries or index evidence exceeding the harness's 4 MB capture limit.

See [LOC scanner declarations](shared/loc-scan-inputs.md) for carried inputs, historical evidence, and Git attributes.

## Layout

- `.harness/check.py` — data-driven Tier B runner (in-process static checks + shared `CheckContext`)
- `.harness/checks/` — check modules (`check_*.py`, including `check_secrets.py` using `.gitleaks.toml`)
- `.harness/lib/` — shared plumbing (`proc.py`, `result.py`, `worktree.py`, `shell_tokens.py`, `skill_paths.py`, `skill_metadata.py`, `feed_host.py`)
- `.harness/shared/` — canonical vendored sources copied into skills by `.harness/vendor_shared.py`
- `.harness/tests/` — harness self-tests (runner, real-YAML CI parity, wheel exclusion proof, lockfile hygiene)
- `.harness/waivers/` — committed exceptions (empty by default)
- `.harness/{generate_index.py,generate_manifests.py,vendor_shared.py,version.py}` — catalog/manifest/vendoring/revision tooling

## Statuses & Exit Codes

- `PASS` — invariant holds
- `FAIL` — invariant violated (any non-`PASS` on a required check rewrites to `FAIL`)
- `SKIP` / `BOUNDARY` — optional check could not run; emits `GATE: PASS (partial: <ids>)`
- `secrets` (`gitleaks`) is optional locally (`SKIP` if absent) and required under `CI=true`; missing `.gitleaks.toml` fails closed (exit `2`).
- Exit codes: `0` pass, `1` check failure (or zero executed checks), `2` usage or harness setup error

## CI Wiring & Platform Limits

- `.github/workflows/ci.yml` (all GitHub Actions SHA-pinned):
  - `test` job (Ubuntu): installs pinned `gitleaks` (SHA-256 verified) and runs `uv run --locked python .harness/check.py`
  - `windows-cli` job (Windows): runs `uv run --locked python .harness/check.py --group cli-harness`
  - `gdd-runner` job (Linux + Windows matrix): runs `uv run --locked python .harness/check.py --group gdd-runner` (Linux adds private `tmux` test)
  - `gdd-observer` job (Linux + Windows matrix): installs pnpm deps and runs `uv run --locked python .harness/check.py --group gdd-observer`
  - `dsv41f-enhance` job (Linux + Windows matrix): installs pnpm/Bun deps and runs `uv run --locked python .harness/check.py --group dsv41f-enhance`
  - `gdd-runner-macos` / `gdd-windows-stress` jobs: opt-in `workflow_dispatch` inputs (`run_macos`, `run_windows_stress`)
- PR-only checks (`skill-revisions`, `--base` privacy blob scan) activate when `GITHUB_EVENT_NAME` is set.
- Parallel tests: `pytest -n 4` on Windows (avoids CPU-contention on 5s launch guards) and `-n auto` on Linux.
- Packaging: `.harness/tests/test_wheel_packaging.py` builds a real wheel and asserts `hoa_cli` is present with zero `.harness/` entries.
