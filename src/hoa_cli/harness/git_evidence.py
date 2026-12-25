"""Read-only Git evidence with reversible UTF-8 paths and validated records."""

from __future__ import annotations

import ntpath
import os
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

GIT_TIMEOUT_SECS = 120.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_HEX = frozenset(b"0123456789abcdef")


class GitEvidenceError(RuntimeError):
    """The Git query could not establish the requested evidence."""

    def __init__(self, message: str, *, setup_error: bool = False) -> None:
        super().__init__(message)
        self.setup_error = setup_error


class IndexEol(StrEnum):
    NO_DATA = ""
    BINARY = "-text"
    NO_LINE_ENDING = "none"
    LF = "lf"
    CRLF = "crlf"
    MIXED = "mixed"


class GitMode(StrEnum):
    FILE = "100644"
    EXECUTABLE = "100755"
    SYMLINK = "120000"
    GITLINK = "160000"

    @property
    def is_regular(self) -> bool:
        return self in (self.FILE, self.EXECUTABLE)


@dataclass(frozen=True, slots=True)
class IndexEntry:
    path: str
    mode: GitMode
    object_id: str
    eol: IndexEol | None


@dataclass(frozen=True, slots=True)
class BlobEntry:
    path: str
    object_id: str


def _run(
    root: Path,
    command: str,
    *args: str,
    timeout: float,
    data: bytes = b"",
    allow_no_match: bool = False,
    config: tuple[str, ...] = (),
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    try:
        proc = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(root), *config, command, *args],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=_NO_WINDOW,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise GitEvidenceError(f"git {command} timed out") from None
    except (OSError, ValueError):
        message = f"git {command} could not start"
        raise GitEvidenceError(message, setup_error=True) from None
    if proc.returncode != 0 and not (allow_no_match and proc.returncode == 1):
        raise GitEvidenceError(f"git {command} failed (exit {proc.returncode})")
    return proc


def _invalid(operation: str, detail: str) -> GitEvidenceError:
    return GitEvidenceError(f"git {operation} evidence is invalid: {detail}")


def _fields(data: bytes, separator: bytes, operation: str) -> list[bytes]:
    fields = data.split(separator)
    if fields.pop():
        raise _invalid(operation, "unterminated record")
    return fields


def _path(raw: bytes, operation: str, *, allow_directory: bool = False) -> str:
    relative = raw.removesuffix(b"/") if allow_directory else raw
    if any(part in (b"", b".", b"..") for part in relative.split(b"/")) or b"\0" in raw:
        raise _invalid(operation, "not a canonical repository-relative path")
    return raw.decode("utf-8", "surrogateescape")


def _absolute_path(data: bytes) -> Path:
    # rev-parse --show-toplevel/--git-path print a verbatim name followed by LF.
    path = Path(data.removesuffix(b"\n").decode("utf-8", "surrogateescape"))
    if not data.endswith(b"\n") or b"\0" in data or not path.is_absolute():
        raise _invalid("rev-parse", "expected an absolute path")
    return path


def resolve_git_root(path: Path, *, timeout: float = GIT_TIMEOUT_SECS) -> Path:
    """Find the enclosing worktree, preserving whitespace in its absolute path."""
    result = _run(path, "rev-parse", "--show-toplevel", timeout=timeout)
    return _absolute_path(result.stdout).resolve()


def list_tracked_files(root: Path, *, timeout: float = GIT_TIMEOUT_SECS) -> list[str]:
    """Return tracked paths relative to root, including paths missing on disk."""
    return _list_paths(root, "--deduplicate", timeout=timeout)


def list_working_tree_files(
    root: Path, *, timeout: float = GIT_TIMEOUT_SECS
) -> list[str]:
    """Return tracked paths plus untracked, non-ignored paths, without duplicates."""
    return _list_paths(root, "--others", "--exclude-standard", timeout=timeout)


def _list_paths(root: Path, *args: str, timeout: float) -> list[str]:
    raw = _run(root, "ls-files", "--cached", "-z", *args, timeout=timeout).stdout
    allow_directory = "--others" in args
    paths: dict[str, None] = {}
    for field in _fields(raw, b"\0", "ls-files"):
        path = _path(field, "ls-files", allow_directory=allow_directory)
        if os.name == "nt" and ("\\" in path or ntpath.isreserved(path)):
            raise _invalid("ls-files", "path is not representable in this checkout")
        paths[path] = None
    return list(paths)


def _object_id(raw: bytes, operation: str) -> str:
    if len(raw) not in (40, 64) or not _HEX.issuperset(raw) or raw == b"0" * len(raw):
        raise _invalid(operation, "expected a full SHA-1 or SHA-256 object ID")
    return raw.decode("ascii")


def _mode(raw: bytes, operation: str) -> GitMode:
    try:
        return GitMode(raw.decode("ascii"))
    except ValueError:
        raise _invalid(operation, "unknown Git file mode") from None


def read_index_entries(
    root: Path, *, include_eol: bool = False, timeout: float = GIT_TIMEOUT_SECS
) -> list[IndexEntry]:
    """Read only complete stage-zero index evidence; never infer EOL from disk."""
    operation = "ls-files index"
    format_fields = ["%(objectmode)", "%(objectname)", "%(stage)", "%(path)"]
    if include_eol:
        format_fields.append("%(eolinfo:index)")
    fmt = "%x00".join(format_fields)
    raw = _run(
        root, "ls-files", "--cached", "-z", f"--format={fmt}", timeout=timeout
    ).stdout
    fields = _fields(raw, b"\0", operation)
    width = len(format_fields)
    if len(fields) % width:
        raise _invalid(operation, "incomplete index entry")
    entries: dict[str, IndexEntry] = {}
    for i in range(0, len(fields), width):
        raw_mode, oid, stage, name = fields[i : i + 4]
        path = _path(name, operation)
        if stage in (b"1", b"2", b"3"):
            raise _invalid(
                operation,
                f"{path!r}: unmerged Git index entry (stage {stage.decode('ascii')}); expected a stage-zero Git index entry",
            )
        if stage != b"0" or path in entries:
            raise _invalid(operation, "unknown index stage or duplicate path")
        mode = _mode(raw_mode, operation)
        eol = None
        if include_eol:
            try:
                eol = IndexEol(fields[i + 4].decode("ascii"))
            except ValueError:
                raise _invalid(operation, "unknown index EOL value") from None
            if mode.is_regular == (eol is IndexEol.NO_DATA):
                raise _invalid(operation, "index EOL value inconsistent with file mode")
        entries[path] = IndexEntry(path, mode, _object_id(oid, operation), eol)
    return list(entries.values())


def batch_read_blobs(
    root: Path, object_ids: Iterable[str], *, timeout: float = GIT_TIMEOUT_SECS
) -> dict[str, bytes]:
    """Read distinct full object IDs, refusing missing objects and non-blobs."""
    operation = "cat-file --batch"
    ids = {oid: oid.encode("ascii", "replace") for oid in dict.fromkeys(object_ids)}
    if not ids:
        return {}
    for raw_id in ids.values():
        _object_id(raw_id, operation)
    data = b"\n".join(ids.values()) + b"\n"
    raw = _run(root, "cat-file", "--batch", data=data, timeout=timeout).stdout
    blobs: dict[str, bytes] = {}
    pos = 0
    max_size_digits = len(str(len(raw)))
    for oid, raw_id in ids.items():
        nl = raw.find(b"\n", pos)
        if nl == -1:
            raise _invalid(operation, "unterminated object header")
        header = raw[pos:nl].split(b" ")
        if (
            len(header) != 3
            or header[:2] != [raw_id, b"blob"]
            or not header[2].isdigit()
        ):
            raise _invalid(operation, "missing blob or invalid object header")
        if len(header[2]) > max_size_digits:
            raise _invalid(operation, "impossible object size")
        start = nl + 1
        end = start + int(header[2])
        if raw[end : end + 1] != b"\n":
            raise _invalid(operation, "truncated or invalid object body")
        blobs[oid] = raw[start:end]
        pos = end + 1
    if pos != len(raw):
        raise _invalid(operation, "unexpected trailing data")
    return blobs


def _path_input(
    paths: Iterable[str], operation: str, prefix: bytes = b""
) -> dict[bytes, str]:
    encoded = {}
    for name in dict.fromkeys(paths):
        raw = name.encode("utf-8", "surrogateescape")
        _path(raw, operation)
        encoded[prefix + raw] = name
    return encoded


def check_ignored_paths(
    root: Path, paths: Iterable[str], *, timeout: float = GIT_TIMEOUT_SECS
) -> set[str]:
    """Return paths ignored by Git rules, independent of their index status."""
    operation = "check-ignore"
    # A relative prefix makes leading colons literal without enabling pathspec magic.
    names = _path_input(paths, operation, b"./")
    if not names:
        return set()
    args = ("--no-index", "-z", "--stdin")
    data = b"\0".join(names) + b"\0"
    proc = _run(root, operation, *args, data=data, timeout=timeout, allow_no_match=True)
    hits = _fields(proc.stdout, b"\0", operation)
    matched = set(hits)
    if (
        len(hits) != len(matched)
        or not matched.issubset(names)
        or bool(matched) != (proc.returncode == 0)
    ):
        raise _invalid(operation, "output does not agree with the query or exit status")
    return {names[match] for match in matched}


def read_index_attributes(
    root: Path,
    paths: Iterable[str],
    attribute: str,
    *,
    timeout: float = GIT_TIMEOUT_SECS,
) -> dict[str, str]:
    """Read staged attributes without local, system or user overrides."""
    operation = "check-attr"
    names = _path_input(paths, operation)
    if not names:
        return {}
    location = ("--path-format=absolute", "--git-path", "info/attributes")
    local = _run(root, "rev-parse", *location, timeout=timeout).stdout
    if os.path.lexists(_absolute_path(local)):
        raise _invalid(operation, "untracked attributes can override staged attributes")
    args = ("--cached", "-z", "--stdin", attribute)
    config = ("-c", f"core.attributesFile={os.devnull}")
    env = {**os.environ, "GIT_ATTR_NOSYSTEM": "1"}
    data = b"\0".join(names) + b"\0"
    proc = _run(
        root, operation, *args, data=data, timeout=timeout, config=config, env=env
    )
    fields = _fields(proc.stdout, b"\0", operation)
    if len(fields) != 3 * len(names):
        raise _invalid(operation, "incomplete attribute results")
    attrs: dict[str, str] = {}
    records = iter(fields)
    expected = attribute.encode("utf-8")
    for raw_path, name, value in zip(records, records, records, strict=True):
        path = names.get(raw_path)
        if path is None or path in attrs or name != expected or not value:
            raise _invalid(operation, "mismatched attribute result")
        attrs[path] = value.decode("utf-8", "surrogateescape")
    return attrs


def list_introduced_blobs(
    root: Path, base: str, head: str, *, timeout: float = GIT_TIMEOUT_SECS
) -> list[BlobEntry]:
    """List changed blob/path pairs from every commit in base..head, including merges."""
    commits = _run(
        root, "rev-list", "--end-of-options", f"{base}..{head}", "--", timeout=timeout
    ).stdout
    for oid in _fields(commits, b"\n", "rev-list"):
        _object_id(oid, "rev-list")
    if not commits:
        return []
    operation = "diff-tree"
    # Unlike rev-list --objects, raw diffs preserve complete path bytes and aliases.
    args = ("--stdin", "--root", "-m", "-r", "-z")
    fmt = ("--no-commit-id", "--no-abbrev", "--no-renames")
    raw = _run(root, operation, *args, *fmt, data=commits, timeout=timeout).stdout
    records = _fields(raw, b"\0", operation)
    if len(records) % 2:
        raise _invalid(operation, "incomplete tree change")
    entries: dict[BlobEntry, None] = {}
    fields = iter(records)
    for header, raw_path in zip(fields, fields, strict=True):
        parts = header.split(b" ")
        if len(parts) != 5 or not parts[0].startswith(b":"):
            raise _invalid(operation, "invalid tree change header")
        old_mode, new_mode, old_id, new_id, status = parts
        old_mode = old_mode[1:]
        for mode, oid in ((old_mode, old_id), (new_mode, new_id)):
            if mode == b"000000" and len(oid) in (40, 64) and oid == b"0" * len(oid):
                continue
            _mode(mode, operation)
            _object_id(oid, operation)
        old_absent, new_absent = old_mode == b"000000", new_mode == b"000000"
        expected = (b"A",) if old_absent else (b"D",) if new_absent else (b"M", b"T")
        if status not in expected or (old_absent and new_absent):
            raise _invalid(operation, "unexpected tree change status")
        path = _path(raw_path, operation)
        if status != b"D" and new_mode != b"160000":
            entries[BlobEntry(path, new_id.decode("ascii"))] = None
    return list(entries)
