"""Ratchet the annotation debt list in `ruff.toml` so it only shrinks.

Ruff's `ANN` rules require type hints everywhere. Files that predate the rule are listed under
`[lint.per-file-ignores]` as annotation debt. The check measures debt directly: it runs Ruff's
`ANN` rules `--isolated` over every tracked Python file, with `--ignore-noqa` for missing
annotations, so no exclude, ignore, option, or `# noqa` comment can hide one, then fails when:

- a file has `ANN` findings but no debt entry (annotate it);
- a debt entry names a file with no `ANN` finding (delete the entry) or an untracked file;
- on a pull request, a debt entry is new relative to `ruff.toml` at `PR_BASE_SHA` (a file git
  reports renamed since then keeps its entry), or that base cannot be read;
- `ANN` is not selected.

`ANN401` (`Any` in a signature) is measured in a second pass that honors `# noqa`, because a
line-level `# noqa: ANN401  <reason>` is its documented escape.
"""

from __future__ import annotations

import json
import os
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
# Ruff's own `extend-exclude` in ruff.toml; isolated runs do not read it.
_EXCLUDED_PREFIXES = ("ref/",)


@dataclass(frozen=True)
class Waivers:
    """What a `ruff.toml` waives for the `ANN` rules."""

    selected: bool
    files: frozenset[str]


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
    return Waivers(selected, frozenset(files))


# Missing annotations: no configuration and no noqa comment may hide them.
_MISSING = ("--ignore-noqa", "--select", RULE, "--ignore", "ANN401")
# `Any` in a signature: a line-level `# noqa: ANN401  <reason>` is its documented escape.
_ANY = ("--select", "ANN401")


def _findings(root: Path, files: list[str], rules: tuple[str, ...]) -> set[str]:
    """Files with a finding for `rules` when no configuration file applies."""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--config",
            "lint.flake8-annotations.mypy-init-return = true",
            *rules,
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
    return {
        Path(os.path.relpath(item["filename"], root)).as_posix()
        for item in json.loads(proc.stdout)
    }


def _dirty(root: Path, files: list[str]) -> set[str]:
    return _findings(root, files, _MISSING) | _findings(root, files, _ANY)


class BaseError(Exception):
    """The pull request base could not be read."""


def _renames(root: Path, base: str) -> dict[str, str]:
    """Files git reports renamed between `base` and the working tree, old path to new."""
    command = [
        "git",
        "diff",
        "--name-status",
        "-z",
        "-M",
        "--diff-filter=R",
        base,
        "--",
    ]
    proc = subprocess.run(
        command, cwd=root, capture_output=True, text=True, encoding="utf-8"
    )
    if proc.returncode != 0:
        raise BaseError(f"git diff renames since {base}: {proc.stderr.strip()}")
    # NUL-separated triples: "R<score>", old path, new path.
    fields = proc.stdout.split("\0")
    return dict(zip(fields[1::3], fields[2::3]))


def _base_waivers(root: Path) -> Waivers | None:
    """Base waivers under today's paths; None outside a pull request."""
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
        waivers = parse_waivers(proc.stdout)
    except tomllib.TOMLDecodeError as error:
        raise BaseError(f"{CONFIG} at {base}: {error}") from error
    renames = _renames(root, base)
    files = frozenset(renames.get(path, path) for path in waivers.files)
    return Waivers(waivers.selected, files)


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
    python = sorted(
        path
        for path in tracked
        if path.endswith(".py") and not path.startswith(_EXCLUDED_PREFIXES)
    )
    try:
        dirty = _dirty(root, python) if python else set()
        base = _base_waivers(root)
    except (OSError, subprocess.CalledProcessError, ValueError, BaseError) as error:
        return CheckResult("FAIL", f"type-hint-debt: {error}")
    problems = [
        f"{path}: missing type hints; annotate it (ruff check --select {RULE} {path})"
        for path in sorted(dirty - listed)
    ]
    problems += [
        f"{path}: listed in {CONFIG} but not tracked"
        for path in sorted(listed - tracked)
    ]
    problems += [
        f"{path}: fully annotated; delete its {CONFIG} waiver"
        for path in sorted((listed & tracked) - dirty)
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
