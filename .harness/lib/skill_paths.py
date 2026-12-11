"""Shared stdlib-only listing of curated skill packages.

General curated skills live at `skills/<category>/<name>/SKILL.md`, and
Hermes-specific curated skills live flat at `hermes-skills/<name>/SKILL.md` so
default `npx skills add wxxb789/hoa -g -s '*' -y` installs skip Hermes skills.
This module is the single place that turns curated roots into package-directory
candidates; callers decide whether a candidate without a manifest is an error
(frontmatter, index) or is simply skipped (links, revisions, evals).
"""
from __future__ import annotations

from pathlib import Path

HERMES_DIR = "hermes-skills"


def hermes_root(skills_root: Path) -> Path:
    """Sibling `hermes-skills/` directory beside `skills/`."""
    return skills_root.parent / HERMES_DIR


def curated_roots(skills_root: Path) -> tuple[Path, ...]:
    """Existing curated skill roots (`skills/` plus optional `hermes-skills/`)."""
    roots = [skills_root]
    hermes = hermes_root(skills_root)
    if hermes.is_dir():
        roots.append(hermes)
    return tuple(roots)


def skill_dirs(skills_root: Path) -> list[Path]:
    """Directory candidates under `skills/` (`<category>/<name>`) and sibling `hermes-skills/` (`<name>`).

    Sorted by package name then path. Every caller must filter on `SKILL.md`
    presence unless it owns the missing-manifest diagnostic itself.
    """
    candidates = [path for path in skills_root.glob("*/*") if path.is_dir()]
    hermes = hermes_root(skills_root)
    if hermes.is_dir():
        candidates.extend(
            path for path in hermes.iterdir()
            if path.is_dir() and not path.name.startswith(".")
        )
    return sorted(candidates, key=lambda path: (path.name, path.as_posix()))
