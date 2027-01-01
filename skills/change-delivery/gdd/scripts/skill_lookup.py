"""Find an installed skill by name: the roots the omp route and stage slots both search."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path


def _skill_roots(primary: Path | None) -> Iterator[Path]:
    """Installed skills roots in lookup order, each followed by its parent (category folders)."""
    home = Path(os.path.expanduser("~"))
    seen: set[Path] = set()
    for root in (primary, home / ".agents" / "skills", home / ".omp" / "agent" / "skills"):
        if root is None or not root.is_dir():
            continue
        for candidate in (root.resolve(), root.resolve().parent):
            if candidate not in seen:
                seen.add(candidate)
                yield candidate


def _listing(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def find_skill(name: str, primary: Path | None) -> Path | None:
    """SKILL.md of the installed skill `name`, flat or in one category folder, or None.

    `name` must be a directory entry of its folder, so no separator, `..` or glob can match.
    """
    for root in _skill_roots(primary):
        for folder in (root, *(entry for entry in _listing(root) if entry.is_dir())):
            skill_md = folder / name / "SKILL.md"
            if skill_md.is_file() and any(entry.name == name for entry in _listing(folder)):
                return skill_md
    return None
