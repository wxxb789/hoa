# HOA Harness

Single repo-local verification entrypoint for `wxxb789/hoa`.

## Entrypoint

```sh
uv run --locked python .harness/check.py                # all default checks (core + evals)
uv run --locked python .harness/check.py --group core   # static gates, ruff, eol, unit & contract suites
uv run --locked python .harness/check.py --group evals  # trigger-eval offline gate + evals pytest suite
uv run --locked python .harness/check.py --list         # list check ids, groups, and titles
uv run --locked python .harness/check.py --json         # machine-readable report (schema_version: 1)
```

CWD-independent: resolves the repository root from `__file__` (works from repo root, any subdirectory, or `$TEMP` via `uv run --locked --project <repo> python <repo>/.harness/check.py`).

## Dependencies

All Python runtime and harness dependencies live in one place: root `pyproject.toml` + committed `uv.lock` (`dev` dependency group provides `pytest`, `pytest-timeout`, `pytest-xdist`, `ruff`). Individual skills under `skills/` and `hermes-skills/` still ship self-contained PEP 723 `# /// script` headers because `npx skills` installs each skill directory standalone.

## Layout

- `.harness/check.py` — Tier B runner (root resolution, registry, dispatch, bounded report, exit `0/1/2`)
- `.harness/checks/` — static gates (`check_*.py`)
- `.harness/lib/` — shared harness helpers (`skill_paths.py`, `skill_metadata.py`, `feed_host.py`)
- `.harness/shared/` — canonical vendored sources copied into skills by `.harness/vendor_shared.py`
- `.harness/tests/` — harness & runner self-tests (including real-YAML CI parity)
- `.harness/waivers/` — committed exceptions (empty by default)
- `.harness/{generate_index.py,vendor_shared.py,version.py}` — catalog/vendoring/revision tooling

## Statuses & Exit Codes

- `PASS` — invariant holds
- `FAIL` — invariant violated (any non-`PASS` on a required check rewrites to `FAIL`)
- `SKIP` / `BOUNDARY` — optional check could not run; emits `GATE: PASS (partial: <ids>)`
- Exit codes: `0` pass, `1` check failure (or zero executed checks), `2` usage or harness setup error

## CI Wiring & Platform Limits

- `.github/workflows/ci.yml`:
  - `test` job (Ubuntu) calls `uv run --locked python .harness/check.py` (runs both `core` and `evals`)
  - `gdd-runner` job (Linux + Windows matrix) runs cross-platform GDD runner/route suites (Linux adds private `tmux` test)
  - `gdd-observer` job (Linux + Windows matrix) runs Paseo Node plugin typecheck and tests
- PR-only checks (`skill-revisions`, `--base` privacy blob scan, `--event` unfettered isolation) activate automatically when `GITHUB_EVENT_NAME` is set.
- Windows local runs cap pytest workers at `-n 4` to avoid CPU-contention timeouts on 5-second process launch guards.
- Packaging: `pyproject.toml` allowlists `packages = ["src/hoa_cli"]`, so `.harness/` is never included in built wheels.
