from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from typing import Any


def unique_json_object(
    pairs: list[tuple[str, object]], on_duplicate: Callable[[str], ValueError]
) -> dict:
    """Build a JSON object, letting its decoder choose the duplicate-key error."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise on_duplicate(key)
        result[key] = value
    return result


def _duplicate_key(key: str, *, quoted: bool = False) -> ValueError:
    if quoted:
        return ValueError(f"duplicate JSON key {key!r}")
    return ValueError(f"duplicate JSON key: {key}")


def _reject_constant(value: str, *, quoted: bool = False) -> None:
    if quoted:
        raise ValueError(f"invalid JSON constant {value!r}")
    raise ValueError(f"invalid JSON constant: {value}")


STRICT_JSON = json.JSONDecoder(
    object_pairs_hook=partial(unique_json_object, on_duplicate=_duplicate_key),
    parse_constant=_reject_constant,
)
_quoted_object = partial(
    unique_json_object, on_duplicate=partial(_duplicate_key, quoted=True)
)
_quoted_constant = partial(_reject_constant, quoted=True)


def loads_strict_json(text: str) -> object:
    return STRICT_JSON.decode(text)


def read_strict_json(path: Path) -> object:
    return loads_strict_json(path.read_text(encoding="utf-8"))


def loads_quoted_strict_json(
    text: str, *, parse_float: Callable[[str], float] | None = None
) -> object:
    """Read strict JSON with quoted key and constant diagnostics and native BOM errors."""
    return json.loads(
        text,
        object_pairs_hook=_quoted_object,
        parse_constant=_quoted_constant,
        parse_float=parse_float,
    )


def canonical_json_text(value: object, *, ensure_ascii: bool = False) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=ensure_ascii,
        allow_nan=False,
    )


def canonical_json_bytes(value: object, *, ensure_ascii: bool = False) -> bytes:
    return canonical_json_text(value, ensure_ascii=ensure_ascii).encode("utf-8")


def sha256_canonical_json(value: object, *, ensure_ascii: bool = False) -> str:
    return hashlib.sha256(
        canonical_json_bytes(value, ensure_ascii=ensure_ascii)
    ).hexdigest()


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def iter_jsonl(path: Path) -> Iterator[dict]:
    return _iter_jsonl(path, json.loads)


def iter_strict_jsonl(path: Path) -> Iterator[dict]:
    return _iter_jsonl(path, loads_strict_json)


def _iter_jsonl(path: Path, decode: Callable[[str], object]) -> Iterator[dict]:
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = decode(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{number}: invalid JSON") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{number}: expected a JSON object")
            yield row


def read_jsonl(path: Path) -> list[dict]:
    return list(iter_jsonl(path))


@contextmanager
def advisory_file_lock(
    lock_path: Path, *, on_lock_error: Callable[[OSError], Exception]
) -> Iterator[None]:
    """Hold a non-blocking advisory lock on a caller-validated path until close."""
    with lock_path.open("ab") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise on_lock_error(error) from error
        yield


def rename_with_retry(
    src: Path,
    dst: Path,
    *,
    retries: int = 5,
    retry_delay: float = 0.02,
) -> None:
    """Rename ``src`` to ``dst`` with bounded PermissionError retry for transient OS locks."""
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            src.rename(dst)
            return
        except PermissionError:
            if attempt + 1 >= attempts:
                raise
            time.sleep(retry_delay * (attempt + 1))


def path_entry_exists(path: Path) -> bool:
    """Return True if ``path`` exists as a directory entry (including dangling symlinks).

    Unlike ``os.path.lexists``, non-``FileNotFoundError``/``NotADirectoryError``
    ``OSError`` failures (e.g. ``PermissionError``) propagate so callers never
    misclassify an inaccessible path as absent.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _make_entry_writable(path: Path) -> None:
    """Best-effort chmod +u+rwx on a regular entry without following symlinks/junctions."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return
    if hasattr(os.path, "isjunction") and os.path.isjunction(path):
        return
    target_mode = st.st_mode | stat.S_IWUSR | stat.S_IRUSR
    if stat.S_ISDIR(st.st_mode):
        target_mode |= stat.S_IXUSR
    os.chmod(path, target_mode)


def remove_tree_readonly_safe(root: Path) -> None:
    """Recursively remove a private transaction-owned directory, resetting read-only bits.

    Matches ``tempfile.TemporaryDirectory``'s read-only cleanup guarantee on Windows/POSIX
    while never traversing or mutating outside ``root`` and never following symlinks or
    junctions. Genuine non-read-only failures propagate unchanged.
    """
    root_path = Path(root)
    root_resolved = root_path.resolve()
    retried: set[str] = set()

    def _within_root(candidate: Path) -> bool:
        try:
            # Keep symlink/junction entries anchored lexically inside root without
            # resolving through a link target, while resolving parent directories
            # to catch any parent traversal escape.
            if os.path.islink(candidate) or (
                hasattr(os.path, "isjunction") and os.path.isjunction(candidate)
            ):
                parent_resolved = candidate.parent.resolve()
                return (
                    parent_resolved == root_resolved
                    or parent_resolved.is_relative_to(root_resolved)
                )
            resolved = candidate.resolve()
        except OSError:
            return False
        return resolved == root_resolved or resolved.is_relative_to(root_resolved)

    def _onexc(
        func: Callable[..., Any], failed_path: str | bytes, exc: BaseException
    ) -> None:
        if not isinstance(exc, PermissionError):
            raise exc
        path_str = os.fsdecode(failed_path)
        key = os.path.normcase(os.path.abspath(path_str))
        if key in retried or not path_str:
            raise exc
        retried.add(key)
        entry = Path(path_str)
        if not _within_root(entry):
            raise exc
        try:
            parent = entry.parent
            if parent != entry and _within_root(parent):
                _make_entry_writable(parent)
            _make_entry_writable(entry)
        except OSError:
            raise exc
        is_link_or_junction = os.path.islink(entry) or (
            hasattr(os.path, "isjunction") and os.path.isjunction(entry)
        )
        if func in (os.scandir, os.open):
            if is_link_or_junction:
                raise exc
            shutil.rmtree(entry, onexc=_onexc)
        else:
            try:
                func(failed_path)
            except OSError as retry_err:
                if func is os.rmdir and entry.is_dir() and not is_link_or_junction:
                    shutil.rmtree(entry, onexc=_onexc)
                else:
                    raise retry_err

    shutil.rmtree(root_path, onexc=_onexc)


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    retries: int = 5,
    retry_delay: float = 0.02,
) -> None:
    """Atomically write bytes to ``path`` via sibling temp file + bounded PermissionError retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    tmp_path = Path(tmp_name)
    replaced = False
    fd_closed = False
    attempts = max(1, retries)
    try:
        try:
            with os.fdopen(fd, "wb") as handle:
                fd_closed = True
                handle.write(data)
                handle.flush()
        finally:
            if not fd_closed:
                os.close(fd)
        for attempt in range(attempts):
            try:
                os.replace(tmp_path, path)
                replaced = True
                break
            except PermissionError:
                if attempt + 1 >= attempts:
                    raise
                time.sleep(retry_delay * (attempt + 1))
    finally:
        if not replaced:
            tmp_path.unlink(missing_ok=True)


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    retries: int = 5,
    retry_delay: float = 0.02,
) -> None:
    """Atomically write UTF-8 text (LF-preserving) via ``atomic_write_bytes``."""
    atomic_write_bytes(
        path,
        text.encode(encoding),
        retries=retries,
        retry_delay=retry_delay,
    )


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as dest:
        for row in rows:
            dest.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
