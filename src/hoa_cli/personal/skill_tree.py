"""Filesystem view shared by discovery, paired replay, and snapshot rollback."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .skillfile import (
    AUXILIARY_DIR_NAMES,
    MANIFEST_NAME,
    SNAPSHOT_DIR,
    PersonalError,
    normalize_newlines,
    read_text_file,
)

SKIP_DIR_NAMES = frozenset({"node_modules", "__pycache__", "tests", SNAPSHOT_DIR})
DISCOVERY_SKIP_DIR_NAMES = SKIP_DIR_NAMES - AUXILIARY_DIR_NAMES


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))


class _SkillsTree:
    """Logical destination paths, with optional staged packages or rollback data."""

    def __init__(
        self,
        root: Path,
        staged: dict[Path, Path] | None = None,
        overrides: dict[Path, str] | None = None,
        restored: dict[Path, bytes | None] | None = None,
        removed: set[Path] | None = None,
    ) -> None:
        self.root = Path(root)
        self.absolute_root = _absolute(self.root)
        self.real_root = Path(os.path.realpath(self.root))
        self.staged = {
            _absolute(path): Path(data) for path, data in (staged or {}).items()
        }
        self.overrides = {
            _absolute(path): text for path, text in (overrides or {}).items()
        }
        self.restored = {
            self.realpath(path): data for path, data in (restored or {}).items()
        }
        self.restored_dirs = {
            path.parent for path, data in self.restored.items() if data is not None
        }
        self.removed = {self.realpath(path) for path in removed or ()}

    def _staged_package(self, path: Path) -> tuple[Path, Path, Path] | None:
        if not self.staged:
            return None
        for root in (self.absolute_root, self.real_root):
            if path.is_relative_to(root):
                relative = path.relative_to(root)
                if relative.parts:
                    name = relative.parts[0]
                    destination = self.absolute_root / name
                    data = self.staged.get(destination)
                    if data is not None:
                        return self.real_root / name, data, relative.relative_to(name)
        return None

    def payload(self, path: Path) -> Path:
        if not self.staged:
            return path
        staged = self._staged_package(_absolute(path))
        if staged is None:
            staged = self._staged_package(Path(os.path.realpath(path)))
        if staged is None:
            return path
        _, data, relative = staged
        return data / relative

    def realpath(self, path: Path) -> Path:
        if ".." in path.parts:
            # Resolve before climbing: normalizing a link/.. pair first can hide
            # an escape, and the native realpath does not do this on every OS.
            first = path.parts.index("..")
            result = self.realpath(Path(*path.parts[:first]))
            for part in path.parts[first:]:
                result = result.parent if part == ".." else self.realpath(result / part)
            return result
        staged = self._staged_package(_absolute(path))
        if staged is None:
            return Path(os.path.realpath(path))
        destination, data, relative = staged
        real_data = Path(os.path.realpath(data))
        real_path = Path(os.path.realpath(data / relative))
        if real_path.is_relative_to(real_data):
            return destination / real_path.relative_to(real_data)
        return real_path

    def data(self, path: Path) -> Path | bytes | None:
        if self.restored or self.removed:
            real = self.realpath(path)
            if any(real.is_relative_to(directory) for directory in self.removed):
                return None
            if real in self.restored:
                return self.restored[real]
        return self.payload(path)

    def is_file(self, path: Path) -> bool:
        data = self.data(path)
        return data.is_file() if isinstance(data, Path) else data is not None

    def exists(self, path: Path) -> bool:
        data = self.data(path)
        if isinstance(data, Path):
            return data.exists() or bool(
                self.restored_dirs and self.realpath(path) in self.restored_dirs
            )
        return data is not None

    def content_hash(self, path: Path) -> str:
        if self.restored or self.removed:
            return _content_hash_dir(path, tree=self)
        return _content_hash_dir(self.payload(path))

    def read_text(self, path: Path) -> str:
        override = self.overrides.get(_absolute(path))
        if override is None and self.overrides:
            real = self.realpath(path)
            override = self.overrides.get(real)
            if override is None:
                override = next(
                    (
                        text
                        for key, text in self.overrides.items()
                        if self.realpath(key) == real
                    ),
                    None,
                )
        if override is not None:
            return normalize_newlines(override)
        try:
            data = self.data(path)
            if data is None:
                raise PersonalError(f"{path}: missing file in projected skills tree")
            text = (
                read_text_file(data) if isinstance(data, Path) else data.decode("utf-8")
            )
            return normalize_newlines(text)
        except (OSError, UnicodeError) as error:
            detail = error.strerror if isinstance(error, OSError) else str(error)
            raise PersonalError(f"{path}: cannot read UTF-8 text ({detail})") from error

    def discover(
        self, *, max_depth: int | None = None, stop_at_skill: bool = False
    ) -> list[Path]:
        if not self.root.is_dir() and (not self.staged or self.root.exists()):
            raise PersonalError(f"{self.root}: missing skills root")
        found: list[Path] = []
        stack = [(self.root, 1, {self.real_root}, False)]
        while stack:
            directory, depth, ancestors, within_skill = stack.pop()
            data = self.payload(directory)
            names = (
                set()
                if directory == self.root and not data.exists()
                else {child.name for child in data.iterdir()}
            )
            if directory == self.root:
                names.update(path.name for path in self.staged)
            for name in names:
                if (
                    name.startswith(".")
                    or name in DISCOVERY_SKIP_DIR_NAMES
                    or (within_skill and name in AUXILIARY_DIR_NAMES)
                ):
                    continue
                child = directory / name
                data = self.data(child)
                if not isinstance(data, Path) or not data.is_dir():
                    continue
                is_skill = self.is_file(child / "SKILL.md")
                if is_skill:
                    found.append(child)
                    if stop_at_skill:
                        continue
                if max_depth is None or depth < max_depth:
                    real = Path(os.path.realpath(data))
                    if real not in ancestors:
                        stack.append(
                            (
                                child,
                                depth + 1,
                                ancestors | {real},
                                within_skill or is_skill,
                            )
                        )
        return sorted(found, key=lambda path: (path.name, path.as_posix()))


def _content_hash_dir(directory: Path, *, tree: _SkillsTree | None = None) -> str:
    payload = tree.data(directory) if tree is not None else directory
    if not isinstance(payload, Path) or not payload.is_dir():
        return ""
    paths = sorted(payload.rglob("*"))
    if tree is not None and tree.restored:
        real = tree.realpath(directory)
        paths = sorted(
            set(paths).union(
                payload / path.relative_to(real)
                for path, data in tree.restored.items()
                if data is not None and path.is_relative_to(real)
            )
        )
    digest = hashlib.sha256()
    for path in paths:
        rel = path.relative_to(payload)
        if (
            any(part in SKIP_DIR_NAMES or part.startswith(".") for part in rel.parts)
            or rel.as_posix() == MANIFEST_NAME
        ):
            continue
        data = tree.data(directory / rel) if tree is not None else path
        if isinstance(data, bytes):
            file_digest = hashlib.sha256(data).digest()
        elif data is not None and data.is_file():
            with data.open("rb") as stream:
                file_digest = hashlib.file_digest(stream, "sha256").digest()
        else:
            continue
        digest.update(rel.as_posix().encode("utf-8") + b"\0")
        digest.update(file_digest)
    return digest.hexdigest()
