"""Single-repo read-only LOC cap scanner for tracked source and test files."""

from __future__ import annotations

import ntpath
import os
import tomllib
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from .git_evidence import (
    GitEvidenceError,
    IndexEntry,
    batch_read_blobs,
    read_index_attributes,
    read_index_entries,
    resolve_git_root,
)

DEFAULT_THRESHOLD = 1000
SOURCE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".pyx",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".fs",
        ".fsx",
        ".fsi",
        ".cs",
        ".go",
        ".rs",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".psm1",
        ".psd1",
        ".rb",
        ".php",
        ".lua",
        ".pl",
        ".pm",
        ".r",
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".groovy",
        ".swift",
        ".m",
        ".mm",
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hh",
        ".hpp",
        ".hxx",
        ".ex",
        ".exs",
        ".erl",
        ".hrl",
        ".clj",
        ".cljs",
        ".cljc",
        ".dart",
        ".zig",
        ".jl",
        ".sql",
        ".vue",
        ".svelte",
        ".astro",
    }
)
UPSTREAM_MANIFEST = Path(".harness") / "upstream-manifest.toml"
_LEGACY_MANIFEST = "upstream-manifest.txt"
_LOC_DECLARATIONS = "loc-exclusions.toml"
_DECLARATION_FILENAMES = {UPSTREAM_MANIFEST.name, _LEGACY_MANIFEST, _LOC_DECLARATIONS}


class LocScanError(RuntimeError):
    """Raised when a repository cannot be scanned deterministically."""


@dataclass(frozen=True)
class LocViolation:
    path: str
    loc: int

    def to_dict(self) -> dict[str, object]:
        return {"path": self.path, "loc": self.loc}


@dataclass(frozen=True)
class RepoLocScan:
    repo: str
    path: Path
    threshold: int
    scanned_files: int
    violations: tuple[LocViolation, ...]

    @property
    def ok(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "repo": self.repo,
            "path": self.path.as_posix(),
            "threshold": self.threshold,
            "scanned_files": self.scanned_files,
            "violations": [item.to_dict() for item in self.violations],
        }


def _declared_path(
    value: object, field: str, *, allow_root: bool = False
) -> PurePosixPath:
    if isinstance(value, str):
        path = PurePosixPath(value)
        windows = PureWindowsPath(value)
        if value == "." and allow_root:
            return path
        if (
            path.parts
            and not path.is_absolute()
            and ".." not in path.parts
            and path.as_posix() == value
            and not windows.anchor
            and windows.parts == path.parts
            and not ntpath.isreserved(value)
        ):
            return path
    raise LocScanError(
        f"{field}: expected a canonical portable Git path, got {value!r}"
    )


def _path_array(data: dict, field: str, label: str) -> set[PurePosixPath]:
    rows = data.get(field, [])
    if not isinstance(rows, list):
        raise LocScanError(f"{label}.{field}: expected an array of paths")
    return {_declared_path(value, f"{label}.{field}") for value in rows}


def _inside(path: PurePosixPath, directories: set[PurePosixPath]) -> bool:
    return bool(directories) and (
        path in directories or any(parent in directories for parent in path.parents)
    )


def _resolve_scope(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except OSError as error:
        raise LocScanError(
            f"Cannot resolve requested LOC scope {path}: {error}"
        ) from error


def _reject_indexed_link(link: Path, parent: Path, identity: os.stat_result) -> None:
    ancestors = (parent, *parent.parents)
    if not any(os.path.lexists(p / ".git") for p in ancestors):
        return  # An alias can enter a checkout from outside any worktree.
    root = resolve_git_root(parent)
    # Native readlink targets may use an extended Windows namespace that Git omits.
    for depth, ancestor in enumerate(ancestors, 1):
        if ancestor.samefile(root):
            break
    else:
        raise LocScanError(f"{link}: cannot establish its Git index scope under {root}")
    prefixes = {
        parts[:depth]
        for entry in read_index_entries(root)
        if entry.mode.is_regular
        and len(parts := PurePosixPath(entry.path).parts) >= depth
    }
    for prefix in sorted(prefixes):
        native = Path(*prefix)
        if native.anchor or native.parts != prefix:
            continue
        try:
            # Compare the link itself, not the directory it points to.
            indexed = (root / native).lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        if os.path.samestat(identity, indexed):
            raise LocScanError(
                f"{PurePosixPath(*prefix)}: requested scope crosses a filesystem link at {link}"
            )


def _reject_redirected_index_scope(requested: Path) -> None:
    pending = [requested]
    seen: set[tuple[int, int, int, int]] = set()
    while pending:
        scope = pending.pop()
        for link in (scope, *scope.parents):
            if not (link.is_symlink() or link.is_junction()):
                continue
            parent = _resolve_scope(link.parent)
            identity = link.lstat()
            directory = parent.stat()
            # Include the parent because hard-linked symlinks can have relative targets.
            key = directory.st_dev, directory.st_ino, identity.st_dev, identity.st_ino
            if key in seen:
                continue
            seen.add(key)
            _reject_indexed_link(link, parent, identity)
            target = parent / link.readlink()
            _resolve_scope(
                target
            )  # Validate the target but retain its unresolved hops.
            pending.append(target)


def _physical_path(root: Path, relative: PurePosixPath) -> Path:
    native = Path(*relative.parts)
    if native.anchor or native.parts != relative.parts:
        raise LocScanError(
            f"{relative!s}: Git path is not representable in this checkout"
        )
    path = root
    for part in native.parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise LocScanError(
                f"{relative}: indexed path crosses a filesystem link at {path}"
            )
        if os.path.lexists(path / ".git"):
            foreign_root = resolve_git_root(path)
            if foreign_root != root:
                raise LocScanError(
                    f"{relative}: indexed path is shadowed by foreign Git root {foreign_root}"
                )
    return path


def _read_declaration(
    root: Path,
    relative: PurePosixPath,
    entry: IndexEntry,
    keys: set[str],
) -> dict:
    path = _physical_path(root, relative)
    if not entry.mode.is_regular or not path.is_file(follow_symlinks=False):
        raise LocScanError(
            f"{relative}: declaration must be a staged regular file in this checkout"
        )
    try:
        oid = entry.object_id
        data = tomllib.loads(batch_read_blobs(root, [oid])[oid].decode("utf-8"))
    except (GitEvidenceError, ValueError) as error:
        raise LocScanError(
            f"{relative}: cannot read staged declaration: {error}"
        ) from error
    version = data.get("schema_version")
    if type(version) is not int or version != 1:
        raise LocScanError(f"{relative}: schema_version must be 1, got {version!r}")
    if unexpected := data.keys() - keys - {"schema_version"}:
        raise LocScanError(f"{relative}: unknown fields {sorted(unexpected)}")
    return data


def _exclusions(
    root: Path, tracked: dict[PurePosixPath, IndexEntry], scope: PurePosixPath
) -> tuple[set[PurePosixPath], set[PurePosixPath]]:
    by_harness: dict[PurePosixPath, set[str]] = {}
    for path in tracked:
        if path.name not in _DECLARATION_FILENAMES or path.parent.name != ".harness":
            continue
        harness = path.parent.parent
        if harness.is_relative_to(scope) or scope.is_relative_to(harness):
            by_harness.setdefault(harness, set()).add(path.name)

    frozen: set[PurePosixPath] = set()
    fixtures: set[PurePosixPath] = set()
    owned: set[PurePosixPath] = set()
    carried_files: set[PurePosixPath] = set()
    carried_dirs: set[PurePosixPath] = set()
    for harness, names in sorted(by_harness.items(), key=lambda row: len(row[0].parts)):
        if (
            _inside(harness, frozen)
            or _inside(harness, fixtures)
            or _inside(harness, carried_dirs)
        ):
            continue
        manifest_dir = harness / ".harness"
        if _LOC_DECLARATIONS in names:
            config = manifest_dir / _LOC_DECLARATIONS
            data = _read_declaration(
                root,
                config,
                tracked[config],
                {"frozen_evaluation", "fixture_roots"},
            )
            frozen.update(
                harness / path
                for path in _path_array(data, "frozen_evaluation", str(config))
            )
            fixtures.update(
                harness / path
                for path in _path_array(data, "fixture_roots", str(config))
            )
        if UPSTREAM_MANIFEST.name not in names:
            if _LEGACY_MANIFEST in names:
                raise LocScanError(
                    f"{harness / UPSTREAM_MANIFEST.as_posix()}: missing typed carry manifest; migrate {_LEGACY_MANIFEST}"
                )
            continue
        manifest = harness / UPSTREAM_MANIFEST.as_posix()
        data = _read_declaration(
            root, manifest, tracked[manifest], {"layout", "carried"}
        )
        layout, carried = data.get("layout"), data.get("carried")
        if not isinstance(layout, dict) or layout.keys() - {"carry_root", "own_dir"}:
            raise LocScanError(
                f"{manifest}.layout: expected a carry_root and optional own_dir"
            )
        if not isinstance(carried, dict) or carried.keys() - {"files", "directories"}:
            raise LocScanError(
                f"{manifest}.carried: expected a table with files and directories"
            )
        carry_root = harness / _declared_path(
            layout.get("carry_root"), f"{manifest}.layout.carry_root", allow_root=True
        )
        if "own_dir" in layout:
            owned.add(
                harness
                / _declared_path(layout["own_dir"], f"{manifest}.layout.own_dir")
            )
        carried_files.update(
            carry_root / path
            for path in _path_array(carried, "files", f"{manifest}.carried")
        )
        carried_dirs.update(
            carry_root / path
            for path in _path_array(carried, "directories", f"{manifest}.carried")
        )

    excluded_dirs = carried_dirs | frozen
    for path in sorted(carried_files | excluded_dirs):
        if _inside(path, owned) or (
            path in excluded_dirs and any(own.is_relative_to(path) for own in owned)
        ):
            kind = "frozen evidence" if path in frozen else "carried"
            raise LocScanError(
                f"{kind} exclusion {path} overlaps a declared first-party directory"
            )
    return carried_files, excluded_dirs


def _generated_paths(
    root: Path, candidates: Collection[PurePosixPath]
) -> set[PurePosixPath]:
    attr = "linguist-generated"
    attrs = read_index_attributes(
        root, (candidate.as_posix() for candidate in candidates), attr
    )
    generated: set[PurePosixPath] = set()
    for candidate in candidates:
        value = attrs[candidate.as_posix()]
        if value in {"set", "true"}:
            generated.add(candidate)
        elif value not in {"unset", "false", "unspecified"}:
            raise LocScanError(f"{candidate}: unknown {attr} value {value!r}")
    return generated


def scan_repo_loc(
    repo_path: Path, *, threshold: int = DEFAULT_THRESHOLD
) -> RepoLocScan:
    """Scan tracked source/test files in one Git repository against `threshold`."""
    try:
        return _scan_repo_loc(repo_path, threshold)
    except GitEvidenceError as error:
        raise LocScanError(str(error)) from error


def _scan_repo_loc(repo_path: Path, threshold: int) -> RepoLocScan:
    if threshold <= 0:
        raise ValueError("threshold must be a positive integer")
    requested = repo_path.absolute()
    resolved = _resolve_scope(requested)
    if requested.parts != resolved.parts:
        _reject_redirected_index_scope(requested)
    git_root = resolve_git_root(resolved)

    tracked = {
        PurePosixPath(entry.path): entry for entry in read_index_entries(git_root)
    }
    scope = PurePosixPath(resolved.relative_to(git_root).as_posix())
    excluded_files, excluded_dirs = _exclusions(git_root, tracked, scope)
    candidates: dict[PurePosixPath, Path] = {}
    for candidate, entry in tracked.items():
        if (
            not entry.mode.is_regular
            or not candidate.is_relative_to(scope)
            or candidate.suffix.lower() not in SOURCE_EXTENSIONS
            or candidate in excluded_files
            or _inside(candidate, excluded_dirs)
        ):
            continue
        candidates[candidate] = _physical_path(git_root, candidate)
    generated = _generated_paths(git_root, candidates)
    scanned = 0
    violations: list[LocViolation] = []

    for candidate, path in candidates.items():
        if candidate in generated:
            continue
        if not path.is_file(follow_symlinks=False):
            raise LocScanError(
                f"{candidate}: indexed source is not a regular checkout file"
            )
        try:
            with path.open(encoding="utf-8-sig") as source:
                loc = sum(1 for _ in source)
        except (OSError, UnicodeDecodeError) as error:
            raise LocScanError(f"{candidate}: unreadable source: {error}") from error
        scanned += 1
        if loc > threshold:
            violations.append(
                LocViolation(candidate.relative_to(scope).as_posix(), loc)
            )

    return RepoLocScan(
        repo=resolved.name,
        path=resolved,
        threshold=threshold,
        scanned_files=scanned,
        violations=tuple(violations),
    )
