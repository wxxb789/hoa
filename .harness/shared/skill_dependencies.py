"""Read a package's portable sibling dependency declaration with stdlib TOML."""

from __future__ import annotations

import ntpath
import stat
import tomllib
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import NamedTuple

DECLARATION = "skill-dependencies.toml"


class Dependency(NamedTuple):
    skill: str
    path: PurePosixPath


def is_dependency_file(target: Path, package: Path) -> bool:
    """Require exact directory entry names even on case-insensitive hosts."""
    directory = package.parent
    try:
        for component in target.relative_to(directory).parts:
            for entry in directory.iterdir():
                if entry.name == component:
                    directory = entry
                    break
            else:
                return False
        return directory.is_file() and directory.resolve().is_relative_to(package.resolve())
    except OSError:
        return False


def _portable_path(value: object, field: str) -> PurePosixPath:
    if isinstance(value, str):
        path = PurePosixPath(value)
        windows = PureWindowsPath(value)
        if (
            path.parts
            and path.as_posix() == value
            and not path.is_absolute()
            and ".." not in path.parts
            and not windows.anchor
            and windows.parts == path.parts
            and not ntpath.isreserved(value)
        ):
            return path
    raise ValueError(
        f"{field}: expected a canonical portable package path, got {value!r}"
    )


def read_dependencies(package: Path) -> tuple[Dependency, ...] | None:
    """None means no evidence; an empty tuple is an explicit leaf declaration."""
    source = package / DECLARATION
    try:
        mode = source.lstat().st_mode
        if not any(entry.name == DECLARATION for entry in package.iterdir()):
            return None
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(
            f"{source}: cannot inspect dependency declaration: {error}"
        ) from error
    if not stat.S_ISREG(mode):
        raise ValueError(f"{source}: a dependency declaration must be a regular file")
    try:
        with source.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, ValueError) as error:
        raise ValueError(
            f"{source}: invalid dependency declaration: {error}"
        ) from error
    rows = data.get("dependencies")
    if data.keys() != {"dependencies"} or not isinstance(rows, list):
        raise ValueError(f"{source}: expected a dependencies array and no other fields")
    result: dict[Dependency, None] = {}
    for index, row in enumerate(rows):
        field = f"{source}: dependencies[{index}]"
        if not isinstance(row, dict) or row.keys() != {"skill", "path"}:
            raise ValueError(f"{field}: expected skill and path fields")
        name = _portable_path(row["skill"], f"{field}.skill")
        if len(name.parts) != 1:
            raise ValueError(f"{field}.skill: expected one sibling skill name")
        dependency = Dependency(name.name, _portable_path(row["path"], f"{field}.path"))
        if dependency in result:
            raise ValueError(
                f"{field}: duplicate dependency {dependency.skill}/{dependency.path}"
            )
        result[dependency] = None
    return tuple(result)
