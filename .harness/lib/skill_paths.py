"""Shared stdlib-only listing of curated skill packages.

Curated skills live at `skills/<category>/<name>/SKILL.md`.
This module is the single place that turns curated roots into package-directory
candidates. A candidate holds a `SKILL.md`, so a folder that only ignored leftovers
keep alive is never one. Callers that report a package without a manifest
(frontmatter, index, manifests) also ask `manifestless_dirs`.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from pathlib import Path


def curated_roots(skills_root: Path) -> tuple[Path, ...]:
    """Curated skill root (`skills/`)."""
    return (skills_root,)


def holds_manifest(folder: Path) -> bool:
    """Whether a `SKILL.md` lies at any depth under `folder`.

    `**` does not enter a symlinked directory and `*` does, so the second pattern finds
    the manifest of a symlinked child, such as a linked package.
    """
    return any(folder.glob("**/SKILL.md")) or any(folder.glob("*/SKILL.md"))


def skill_dirs(skills_root: Path) -> list[Path]:
    """Directory candidates under `skills/` (`<category>/<name>`) that hold a `SKILL.md`.

    Sorted by package name then path. The manifest may sit too deep, so a caller that
    reads `<candidate>/SKILL.md` must check that it is there.
    """
    candidates = [path for path in skills_root.glob("*/*")
                  if path.is_dir() and holds_manifest(path)]
    return sorted(candidates, key=lambda path: (path.name, path.as_posix()))


def manifestless_dirs(skills_root: Path, categories: Collection[str]) -> list[Path]:
    """Broken packages: folders under `categories` that have files but no `SKILL.md`.

    Empty folders and `__pycache__` content do not count as files: Git tracks neither, and
    a checkout keeps both after a package moves away.
    """
    return sorted(path for path in skills_root.glob("*/*")
                  if path.parent.name in categories and path.is_dir()
                  and not holds_manifest(path) and _has_files(path))


def _has_files(folder: Path) -> bool:
    return any((path.is_file() or is_alias(path))
               and "__pycache__" not in path.relative_to(folder.parent).parts
               for path in folder.rglob("*"))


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
