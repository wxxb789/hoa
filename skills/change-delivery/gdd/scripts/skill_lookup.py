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


def _folders(root: Path) -> list[Path]:
    try:
        return sorted(entry for entry in root.iterdir() if entry.is_dir())
    except OSError:
        return []


def find_skill(name: str, primary: Path | None) -> Path | None:
    """SKILL.md of the installed skill `name`, flat or in one category folder, or None."""
    if not name or name == ".." or Path(name).name != name:  # one path component, no traversal
        return None
    for root in _skill_roots(primary):
        for folder in (root, *_folders(root)):
            if (skill_md := folder / name / "SKILL.md").is_file():
                return skill_md
    return None
