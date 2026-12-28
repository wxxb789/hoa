"""Shared stdlib-only listing of curated skill packages.

Curated skills live at `skills/<category>/<name>/SKILL.md`.
This module is the single place that turns curated roots into package-directory
candidates; callers decide whether a candidate without a manifest is an error
(frontmatter, index) or is simply skipped (links, revisions, evals).
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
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


def skill_manifests(packages: Iterable[Path]) -> Iterator[Path]:
    """Existing manifests in curated package order."""
    for package in packages:
        manifest = package / "SKILL.md"
        if manifest.is_file():
            yield manifest


def reference_documents(package: Path) -> list[Path]:
    """A package's `references/**/*.md` in path order: regular files, `.md` in any case."""
    references = package / "references"
    if not references.is_dir():
        return []
    return sorted(path for path in references.rglob("*")
                  if path.is_file() and path.suffix.lower() == ".md")


def is_alias(path: Path) -> bool:
    """Whether a discovery client could follow a symlink or NTFS junction."""
    return path.is_symlink() or path.is_junction()
