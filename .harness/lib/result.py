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
from typing import Literal

from lib import skill_metadata, skill_paths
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


class CheckContext:
    """Per-run shared state and lazy caches passed to every in-process check."""

    def __init__(
        self, root: Path, *, ci: bool | None = None, skills_root: Path | None = None
    ) -> None:
        self.root = Path(os.path.realpath(root))
        self.skills_root = self.root / "skills" if skills_root is None else skills_root
        if ci is None:
            self.ci = os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}
        else:
            self.ci = ci
        self._tracked_files: tuple[str, ...] | None = None
        self._working_tree_files: tuple[str, ...] | None = None
        self._skill_dirs: tuple[Path, ...] | None = None
        self._parsed_frontmatter: dict[Path, skill_metadata.ParsedSkill] = {}
        self._catalog_loaded = False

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
        """Curated package directories under `skills/` (cached)."""
        if self._skill_dirs is None:
            self._skill_dirs = tuple(skill_paths.skill_dirs(self.skills_root))
        return self._skill_dirs

    def parsed_frontmatter(self) -> dict[Path, skill_metadata.ParsedSkill]:
        """Load any unread curated manifests into the shared per-run cache."""
        if not self._catalog_loaded:
            for skill_md in skill_paths.skill_manifests(self.skill_dirs()):
                self.get_frontmatter(skill_md)
            self._catalog_loaded = True
        return self._parsed_frontmatter

    def get_frontmatter(self, skill_md: Path) -> skill_metadata.ParsedSkill:
        """Read and parse an individual manifest only on its first request."""
        cache = self._parsed_frontmatter
        entry = cache.get(skill_md)
        if entry is None:
            entry = cache[skill_md] = skill_metadata.read_skill(skill_md)
        return entry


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
