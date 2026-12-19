"""Shared stdlib-only listing of curated skill packages.

Curated skills live at `skills/<category>/<name>/SKILL.md`.
This module is the single place that turns curated roots into package-directory
candidates; callers decide whether a candidate without a manifest is an error
(frontmatter, index) or is simply skipped (links, revisions, evals).
"""
from __future__ import annotations

from pathlib import Path


def curated_roots(skills_root: Path) -> tuple[Path, ...]:
    """Curated skill root (`skills/`)."""
    return (skills_root,)


def skill_dirs(skills_root: Path) -> list[Path]:
    """Directory candidates under `skills/` (`<category>/<name>`).

    Sorted by package name then path. Every caller must filter on `SKILL.md`
    presence unless it owns the missing-manifest diagnostic itself.
    """
    candidates = [path for path in skills_root.glob("*/*") if path.is_dir()]
    return sorted(candidates, key=lambda path: (path.name, path.as_posix()))
