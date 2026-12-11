"""Shared CheckResult, CheckSpec, ExecutedCheck, and lazy-cached CheckContext.

Computes git tracked files, working-tree files, curated skill directories, and
parsed SKILL.md frontmatter once per harness run so in-process checks never
repeat `.rglob()` or `git ls-files` spawns.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from lib import skill_paths
from lib.proc import (
    CmdOutcome,
    MAX_LINES_PER_CHECK,
    failure_lines,
    normalize_lines,
    run_cmd,
)

Status = Literal["PASS", "FAIL", "SKIP", "BOUNDARY"]


@dataclass(frozen=True)
class CheckResult:
    status: Status
    detail: str
    lines: tuple[str, ...] = ()
    setup_error: bool = False


@dataclass(frozen=True)
class ParsedFrontmatter:
    """Cached raw text and YAML frontmatter payload for one SKILL.md file."""

    raw_bytes: bytes
    text: str
    frontmatter_text: str | None
    frontmatter_error: str | None
    data: Any
    yaml_error: str | None


def _extract_frontmatter(text: str) -> str:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise ValueError("missing frontmatter opening ---")
    end = 0
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip("\r\n") == "---":
            end = index
            break
    if not end:
        raise ValueError("missing frontmatter closing ---")
    return "".join(lines[1:end])


class CheckContext:
    """Per-run shared state and lazy caches passed to every in-process check."""

    def __init__(self, root: Path, *, ci: bool | None = None) -> None:
        self.root = Path(os.path.realpath(root))
        if ci is None:
            self.ci = os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}
        else:
            self.ci = ci
        self._tracked_files: tuple[str, ...] | None = None
        self._working_tree_files: tuple[str, ...] | None = None
        self._skill_dirs: tuple[Path, ...] | None = None
        self._parsed_frontmatter: dict[Path, ParsedFrontmatter] | None = None

    def tracked_files(self) -> tuple[str, ...]:
        """Repo-relative POSIX paths from `git ls-files -z` (cached once per run)."""
        if self._tracked_files is None:
            outcome = run_cmd(["git", "ls-files", "-z"], cwd=self.root)
            if outcome.setup_error or outcome.returncode != 0:
                msg = (
                    outcome.timeout_detail
                    if outcome.timed_out
                    else (
                        outcome.stderr
                        or f"git ls-files failed (exit {outcome.returncode})"
                    )
                )
                raise RuntimeError(msg)
            self._tracked_files = tuple(
                sorted(p for p in outcome.stdout.split("\0") if p)
            )
        return self._tracked_files

    def working_tree_files(self) -> tuple[str, ...]:
        """Existing tracked + untracked-non-ignored repo-relative POSIX paths."""
        if self._working_tree_files is None:
            tracked = list(self.tracked_files())
            outcome = run_cmd(
                ["git", "ls-files", "--others", "--exclude-standard", "-z"],
                cwd=self.root,
            )
            if outcome.setup_error or outcome.returncode != 0:
                msg = (
                    outcome.timeout_detail
                    if outcome.timed_out
                    else (
                        outcome.stderr
                        or f"git ls-files --others failed (exit {outcome.returncode})"
                    )
                )
                raise RuntimeError(msg)
            untracked = [p for p in outcome.stdout.split("\0") if p]
            combined = sorted(
                {rel for rel in (*tracked, *untracked) if (self.root / rel).is_file()}
            )
            self._working_tree_files = tuple(combined)
        return self._working_tree_files

    def skill_dirs(self) -> tuple[Path, ...]:
        """Curated package directories under `skills/` and `hermes-skills/` (cached)."""
        if self._skill_dirs is None:
            skills_root = self.root / "skills"
            if not skills_root.is_dir():
                self._skill_dirs = ()
            else:
                self._skill_dirs = tuple(skill_paths.skill_dirs(skills_root))
        return self._skill_dirs

    def parsed_frontmatter(self) -> dict[Path, ParsedFrontmatter]:
        """Cached bytes, text, and safe-loaded YAML frontmatter per curated SKILL.md."""
        if self._parsed_frontmatter is None:
            cache: dict[Path, ParsedFrontmatter] = {}
            for pkg in self.skill_dirs():
                skill_md = pkg / "SKILL.md"
                if not skill_md.is_file():
                    continue
                cache[skill_md] = self._parse_one_frontmatter(skill_md)
            self._parsed_frontmatter = cache
        return self._parsed_frontmatter

    def get_frontmatter(self, skill_md: Path) -> ParsedFrontmatter:
        """Return cached ParsedFrontmatter for `skill_md`, parsing on demand if outside cache."""
        cache = self.parsed_frontmatter()
        entry = cache.get(skill_md)
        if entry is not None:
            return entry
        entry = self._parse_one_frontmatter(skill_md)
        cache[skill_md] = entry
        return entry

    @staticmethod
    def _parse_one_frontmatter(skill_md: Path) -> ParsedFrontmatter:
        raw_bytes = skill_md.read_bytes()
        text = raw_bytes.decode("utf-8", errors="replace")
        try:
            fm_text = _extract_frontmatter(text)
        except ValueError as err:
            return ParsedFrontmatter(raw_bytes, text, None, str(err), None, None)
        try:
            data = yaml.safe_load(fm_text)
        except yaml.YAMLError as err:
            return ParsedFrontmatter(raw_bytes, text, fm_text, None, None, str(err))
        return ParsedFrontmatter(raw_bytes, text, fm_text, None, data, None)


@dataclass(frozen=True)
class CheckSpec:
    id: str
    title: str
    group: str
    run: Callable[[CheckContext], CheckResult]
    required: bool = True


@dataclass(frozen=True)
class ExecutedCheck:
    spec: CheckSpec
    status: Status
    detail: str
    ms: int
    lines: tuple[str, ...] = field(default_factory=tuple)
    setup_error: bool = False


def outcome_to_result(
    outcome: CmdOutcome, *, ok_fallback: str, tail: bool = False
) -> CheckResult:
    if outcome.setup_error:
        return CheckResult(
            "FAIL",
            outcome.stderr,
            failure_lines(outcome, tail=tail, limit=MAX_LINES_PER_CHECK),
            setup_error=True,
        )
    if outcome.returncode is None:
        return CheckResult("SKIP", outcome.stderr)
    if outcome.returncode == 0:
        lines = normalize_lines(f"{outcome.stdout}\n{outcome.stderr}")
        summary = lines[-1] if lines else ok_fallback
        return CheckResult("PASS", summary)
    detail = (
        outcome.timeout_detail if outcome.timed_out else f"exit {outcome.returncode}"
    )
    return CheckResult(
        "FAIL",
        detail,
        failure_lines(outcome, tail=tail, limit=MAX_LINES_PER_CHECK),
    )
