# Goal 0017 — Python 3.14 baseline

Status: completed
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../../plans/2026-12-27-session-log-decoders-design.md) §2

## Purpose & Intended Advance

Codex compresses older rollouts to `.jsonl.zst`. The standard library reads zstd from Python 3.14
(`compression.zstd`). The repository pins 3.13, so reading compressed rollouts would need a
third-party dependency. Raise the baseline to 3.14 so that Goal 0018 stays stdlib-only.

## Material Scope & Non-Goals

- In scope:
  - `requires-python` in `pyproject.toml`, `uv.lock`, and every curated skill's PEP 723 header that
    pins a Python floor.
  - Ruff `target-version`.
  - Every CI workflow's Python version.
  - User-facing docs that state the Python floor.
- Non-goals:
  - Using any 3.14-only feature beyond what this goal verifies.
  - Reading `.zst` (Goal 0018).

## Done when

1. **Observable pass condition:** Nothing tracked declares a Python floor below 3.14.
   `uv run --locked python .harness/check.py` passes, and CI passes on every required job, all of
   it on 3.14.
2. **Judging artifacts:**
   - `git grep` finds no `3.13` floor in `pyproject.toml`, `ruff.toml`, `.github/workflows/`, PEP
     723 headers, or the README/architecture docs. Historical text such as the CHANGELOG is exempt.
   - The PEP 723 import gate and the skill-revision gate pass. Every curated skill whose header
     changes bumps `metadata.revision`.
3. **Must-fail controls:**
   - A test imports `compression.zstd` and decompresses a small committed `.zst` fixture. Run under
     3.13, it fails.
   - Leaving one skill header at `>=3.13` fails the check that enforces the floor.
4. **Stop & report rules:**
   - Stop if a required CI runner or a curated skill's documented install path cannot provide 3.14.
     Report which.
   - Stop at 24h active; report active time and external wait separately.
