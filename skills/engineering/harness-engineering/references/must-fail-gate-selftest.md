# Must-Fail Gate Test Pattern

A programmatic guard or drift gate should prove two things in its public CLI tests:

1. **Must-fail proof**: a deliberately broken fixture (ideally distilled from a real past
   mistake) causes the gate to exit non-zero and name the exact offending file, line, or key.
2. **Must-pass proof**: a valid fixture exits zero with zero false positives, including edge
   cases (symlinks, fenced code blocks, allowlisted fixtures, external URLs).

A gate that has only been run against a clean repository is unverified — a broken glob,
regex typo, or silent early return passes forever while providing zero protection.

## Scope & Restraint

- **Default (ordinary gates)**: put must-fail and must-pass cases in a normal public-CLI unit
  test file (`test_check_<domain>.py`) collected by the test runner (`python -m pytest`). Do
  not build a custom verification envelope, standalone `--self-test` harness, or self-tests of
  test infrastructure for reversible checks.
- **Exception (irreversible-harm gates)**: a dedicated standalone self-test or mutation
  harness is justified **only** when a fail-open gate causes irreversible harm (for example, an
  unattended merge gate, destructive retention/deletion, or irreversible production publish).
  In this repository, the `gdd` merge-gate mutation harness clears that bar; ordinary doc or
  hygiene checks stay in plain `test_*.py` tests.

## Contract

For a gate script (`check_<domain>.py`), its public CLI tests (`test_check_<domain>.py` — or a
standalone runner when the gate clears the irreversible-harm bar) should:

- Runs each case in an **isolated temporary directory** (`tempfile.TemporaryDirectory()`),
  never mutating the working tree or depending on host-specific paths.
- Registers at least one **must-fail fixture** per rule the gate enforces and at least one
  **must-pass fixture** covering realistic valid inputs.
- Asserts both the **exit code** (`0` for must-pass, non-zero for must-fail) and the
  **diagnostic contract** (exact rule/kind, offending path/line/key, or structured JSON field)
  so a gate cannot pass a must-fail case by crashing with an unrelated `KeyError` or syntax
  error.
- When a standalone matrix runner is warranted by the irreversible-harm bar, emits a
  deterministic summary: `PASS N cases (M must-fail, K must-pass)`.

## Minimal Zero-Dependency Runner Pattern (Irreversible-Harm Gates)

```python
#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Minimal self-test matrix for a CLI gate script."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class GateCase:
    name: str
    expect_fail: bool
    setup: Callable[[Path], None]
    expect_token: str  # substring required in stdout/stderr when expect_fail is True


def run_matrix(gate_script: Path, cases: list[GateCase]) -> int:
    must_fail = sum(1 for c in cases if c.expect_fail)
    must_pass = len(cases) - must_fail
    failures: list[str] = []

    for case in cases:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            case.setup(repo)
            proc = subprocess.run(
                [sys.executable, str(gate_script), "--repo", str(repo)],
                capture_output=True,
                text=True,
                check=False,
            )
            combined = proc.stdout + proc.stderr
            if case.expect_fail:
                if proc.returncode == 0:
                    failures.append(f"{case.name}: expected failure, got exit 0")
                elif case.expect_token and case.expect_token not in combined:
                    failures.append(
                        f"{case.name}: exited {proc.returncode} but missing diagnostic {case.expect_token!r}"
                    )
            elif proc.returncode != 0:
                failures.append(f"{case.name}: expected exit 0, got {proc.returncode}: {combined.strip()}")

    if failures:
        for line in failures:
            print(f"FAIL: {line}", file=sys.stderr)
        return 1

    print(f"PASS {len(cases)} cases ({must_fail} must-fail, {must_pass} must-pass)")
    return 0
```

## Concrete Examples in This Repository

- **Workspace hygiene guard**: `scripts/check_workspace_hygiene.py` paired with
  `scripts/test_check_workspace_hygiene.py` (must-fail on forbidden repo-internal paths and
  parent sibling clutter; must-pass on clean repo, allowlisted fixtures, and configured
  destinations).
- **Document budget & citation guard**: `scripts/check_doc_hygiene.py` paired with
  `scripts/test_check_doc_hygiene.py` (must-fail on oversized `AGENTS.md`, broken relative
  links, anchor-stripped missing paths, and escaping links; must-pass on clean repo,
  symlinked `CLAUDE.md -> AGENTS.md`, fenced code blocks, and external URLs).

## Checklist Before Merging a New Gate

- [ ] Every enforced rule has at least one must-fail fixture derived from a concrete failure mode.
- [ ] Every must-fail assertion verifies both non-zero exit and a specific diagnostic identifier (not just `returncode != 0`).
- [ ] Valid-path edge cases (symlinks, code fences, allowlists, config overrides) have must-pass fixtures.
- [ ] Fixtures run in isolated temporary directories with zero network or host-path dependencies.
- [ ] The test file is collected automatically by `python -m pytest` (named `test_*.py`).
