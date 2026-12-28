"""Ratchet the annotation debt list in `ruff.toml` so it only shrinks.

Ruff's `ANN` rules require type hints everywhere. Files that predate the rule are listed under
`[lint.per-file-ignores]` with `["ANN"]`. This check fails when:

- a listed file is already fully annotated (delete its line), or is no longer tracked;
- a pull request adds a file to the list (annotate it instead), whatever ANN code or prefix the
  new entry names and whether it sits in `per-file-ignores` or `extend-per-file-ignores`;
- `ANN` is not selected, a global `ignore`/`extend-ignore` names an ANN code or `ALL`, or a file
  waives ANN with a file-level `# ruff: noqa` comment;
- on a pull request, `ruff.toml` at `PR_BASE_SHA` cannot be read.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib.result import CheckContext, CheckResult  # noqa: E402

CONFIG = "ruff.toml"
RULE = "ANN"
_PER_FILE_KEYS = ("per-file-ignores", "extend-per-file-ignores")
_GLOBAL_KEYS = ("ignore", "extend-ignore")
# A file-level ruff noqa directive, bare or naming an ANN code, waives a whole file.
_FILE_NOQA = re.compile(r"^#\s*ruff\s*:\s*noqa(?::\s*(?P<codes>.*))?$", re.IGNORECASE)


@dataclass(frozen=True)
class Waivers:
    """What a `ruff.toml` waives for the `ANN` rules."""

    selected: bool
    files: frozenset[str]
    global_codes: tuple[str, ...]


def _waives(code: str) -> bool:
    """True when an ignore entry such as `ANN`, `ANN0`, `ANN001`, or `ALL` silences ANN."""
    code = code.strip().upper()
    return code == "ALL" or code.startswith(RULE)


def parse_waivers(config_text: str) -> Waivers:
    """Read ANN waivers from `[lint]` and the legacy top-level keys alike."""
    config = tomllib.loads(config_text)
    tables = [config, config.get("lint", {})]
    selected = any(
        RULE in table.get(key, [])
        for table in tables
        for key in ("select", "extend-select")
    )
    files = {
        path
        for table in tables
        for key in _PER_FILE_KEYS
        for path, codes in table.get(key, {}).items()
        if any(_waives(code) for code in codes)
    }
    global_codes = tuple(
        code
        for table in tables
        for key in _GLOBAL_KEYS
        for code in table.get(key, [])
        if _waives(code)
    )
    return Waivers(selected, frozenset(files), global_codes)


def _file_noqa(root: Path, files: list[str]) -> list[str]:
    """Tracked Python files that waive ANN with a file-level `# ruff: noqa` comment."""
    found: list[str] = []
    for rel in files:
        try:
            lines = (
                (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
            )
        except OSError:
            continue
        for line in lines:
            match = _FILE_NOQA.match(line.strip())
            if match and (
                match["codes"] is None
                or any(
                    _waives(code)
                    for code in re.split(r"[\s,]+", match["codes"])
                    if code
                )
            ):
                found.append(rel)
                break
    return found


def _annotated(root: Path, files: list[str]) -> set[str]:
    """Return the listed files that have no `ANN` finding once the waiver is lifted."""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            # Isolated: no waiver in any config applies; keep the init-return option.
            "--isolated",
            "--config",
            "lint.flake8-annotations.mypy-init-return = true",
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


class BaseError(Exception):
    """The pull request base's `ruff.toml` could not be read."""


def _base_waivers(root: Path) -> Waivers | None:
    """Waivers at the pull request base; None outside a pull request."""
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
    if proc.returncode != 0:
        raise BaseError(f"git show {base}:{CONFIG}: {proc.stderr.strip()}")
    try:
        return parse_waivers(proc.stdout)
    except tomllib.TOMLDecodeError as error:
        raise BaseError(f"{CONFIG} at {base}: {error}") from error


def run(ctx: CheckContext) -> CheckResult:
    root = ctx.root
    try:
        waivers = parse_waivers((root / CONFIG).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        return CheckResult("FAIL", f"{CONFIG}: {error}")
    if not waivers.selected:
        return CheckResult("FAIL", f"{CONFIG}: lint.select must include {RULE!r}")
    listed = set(waivers.files)
    tracked = set(ctx.tracked_files())
    problems = [
        f"{CONFIG}: global ignore {code!r} silences {RULE}; waive per file instead"
        for code in waivers.global_codes
    ]
    problems += [
        f"{path}: file-level `# ruff: noqa` silences {RULE}; list it in {CONFIG} instead"
        for path in _file_noqa(root, sorted(p for p in tracked if p.endswith(".py")))
    ]
    problems += [
        f"{path}: listed in {CONFIG} but not tracked"
        for path in sorted(listed - tracked)
    ]
    present = sorted(listed & tracked)
    try:
        clean = _annotated(root, present) if present else set()
        base = _base_waivers(root)
    except (OSError, subprocess.CalledProcessError, ValueError, BaseError) as error:
        return CheckResult("FAIL", f"type-hint-debt: {error}")
    problems += [
        f"{path}: fully annotated; delete its {CONFIG} waiver" for path in sorted(clean)
    ]
    if (
        base is not None and base.selected
    ):  # the base enforced ANN: its list is the ceiling
        problems += [
            f"{path}: new {RULE} waiver; annotate the file instead"
            for path in sorted(listed - base.files)
        ]
    if problems:
        return CheckResult(
            "FAIL", f"{len(problems)} annotation-debt problem(s)", tuple(problems)
        )
    return CheckResult("PASS", f"{len(listed)} files carry annotation debt")
