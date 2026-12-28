"""Ratchet the annotation debt list in `ruff.toml` so it only shrinks.

Ruff's `ANN` rules require type hints everywhere. Files that predate the rule are listed under
`[lint.per-file-ignores]` with `["ANN"]`. This check fails when:

- a listed file is already fully annotated (delete its line), or is no longer tracked;
- a pull request adds a file to the list (annotate it instead).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib.result import CheckContext, CheckResult  # noqa: E402

CONFIG = "ruff.toml"
RULE = "ANN"


def debt_files(config_text: str) -> set[str] | None:
    """Files whose per-file-ignores entry waives `ANN`; None when `ANN` is not selected."""
    lint = tomllib.loads(config_text).get("lint", {})
    if RULE not in lint.get("select", []):
        return None
    ignores = lint.get("per-file-ignores", {})
    return {path for path, codes in ignores.items() if RULE in codes}


def _annotated(root: Path, files: list[str]) -> set[str]:
    """Return the listed files that have no `ANN` finding once the waiver is lifted."""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--config",
            str(root / CONFIG),
            "--config",
            "lint.per-file-ignores = {}",
            "--select",
            RULE,
            "--output-format",
            "json",
            "--exit-zero",
            *files,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    dirty = {
        Path(os.path.relpath(item["filename"], root)).as_posix()
        for item in json.loads(proc.stdout)
    }
    return set(files) - dirty


def _base_config(root: Path) -> str | None:
    """`ruff.toml` at the pull request base, or None outside a pull request."""
    base = os.environ.get("PR_BASE_SHA", "").strip()
    if not base:
        return None
    proc = subprocess.run(
        ["git", "show", f"{base}:{CONFIG}"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout if proc.returncode == 0 else None


def run(ctx: CheckContext) -> CheckResult:
    root = ctx.root
    try:
        listed = debt_files((root / CONFIG).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        return CheckResult("FAIL", f"{CONFIG}: {error}")
    if listed is None:
        return CheckResult("FAIL", f"{CONFIG}: lint.select must include {RULE!r}")
    tracked = set(ctx.tracked_files())
    problems = [
        f"{path}: listed in {CONFIG} but not tracked"
        for path in sorted(listed - tracked)
    ]
    present = sorted(listed & tracked)
    try:
        clean = _annotated(root, present) if present else set()
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        return CheckResult("FAIL", f"ruff: {error}")
    problems += [
        f"{path}: fully annotated; delete its {CONFIG} waiver" for path in sorted(clean)
    ]
    base_text = _base_config(root)
    base = debt_files(base_text) if base_text else None
    if base is not None:  # the base already enforced ANN, so its list is the ceiling
        added = listed - base
        problems += [
            f"{path}: new {RULE} waiver; annotate the file instead"
            for path in sorted(added)
        ]
    if problems:
        return CheckResult(
            "FAIL", f"{len(problems)} annotation-debt problem(s)", tuple(problems)
        )
    return CheckResult("PASS", f"{len(listed)} files carry annotation debt")
