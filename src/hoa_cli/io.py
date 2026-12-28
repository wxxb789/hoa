from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import sys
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


def _finite_float(value: str, *, quoted: bool = False) -> float:
    number = float(value)
    if math.isfinite(number):
        return number
    if quoted:
        raise ValueError(f"non-finite JSON number {value!r}")
    raise ValueError(f"non-finite JSON number: {value}")


# Strict JSON rejects duplicate keys, NaN/Infinity, and numbers such as 1e999
# that overflow to a non-finite float.
STRICT_JSON = json.JSONDecoder(
    object_pairs_hook=partial(unique_json_object, on_duplicate=_duplicate_key),
    parse_constant=_reject_constant,
    parse_float=_finite_float,
)
_quoted_object = partial(
    unique_json_object, on_duplicate=partial(_duplicate_key, quoted=True)
)
_quoted_constant = partial(_reject_constant, quoted=True)
_quoted_float = partial(_finite_float, quoted=True)


def loads_strict_json(text: str) -> object:
    return STRICT_JSON.decode(text)


def read_strict_json(path: Path) -> object:
    """Read one strict JSON document; errors name the file, and the line when known."""
    text = path.read_text(encoding="utf-8")
    try:
        return loads_strict_json(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}:{exc.lineno}: {exc.msg}") from exc
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def loads_quoted_strict_json(text: str) -> object:
    """Read strict JSON with quoted key and constant diagnostics and native BOM errors."""
    return json.loads(
        text,
        object_pairs_hook=_quoted_object,
        parse_constant=_quoted_constant,
        parse_float=_quoted_float,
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


def emit_json(
    payload: object, *, indent: int | None = 2, ascii_only: bool = False
) -> None:
    """Print strict JSON, escaping Unicode if stdout can't represent it."""
    text = json.dumps(payload, indent=indent, ensure_ascii=ascii_only, allow_nan=False)
    stdout = sys.stdout
    try:
        # A narrow stream may silently replace unencodable characters.
        encoding = getattr(stdout, "encoding", None)
        if (
            encoding
            and encoding != "utf-8"
            and getattr(stdout, "errors", "strict") != "strict"
            and not text.isascii()
        ):
            text.encode(encoding)
        print(text, file=stdout)
    except UnicodeEncodeError:
        if ascii_only:
            raise
        print(
            json.dumps(payload, indent=indent, ensure_ascii=True, allow_nan=False),
            file=stdout,
        )


def iter_jsonl(
    path: Path, *, check: Callable[[dict], None] | None = None
) -> Iterator[dict]:
    """Yield each JSON object line; ``check`` rejects a row by raising ``ValueError``."""
    return _iter_jsonl(path, json.loads, check)


def _iter_jsonl(
    path: Path,
    decode: Callable[[str], object],
    check: Callable[[dict], None] | None = None,
) -> Iterator[dict]:
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = decode(line)
                if not isinstance(row, dict):
                    raise ValueError("expected a JSON object")
                if check is not None:
                    check(row)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{number}: invalid JSON") from exc
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            yield row


def read_jsonl(
    path: Path, *, check: Callable[[dict], None] | None = None
) -> list[dict]:
    return list(iter_jsonl(path, check=check))


def read_strict_jsonl(path: Path) -> list[dict]:
    """Read strict JSONL objects; errors name the file and line."""
    return list(_iter_jsonl(path, loads_strict_json))


def _file_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return info.st_dev, info.st_ino


def reject_output_aliases(
    outputs: Iterable[tuple[str, Path | None]],
    inputs: Iterable[tuple[str, Path | None]] = (),
    *,
    in_place: Iterable[tuple[str, str]] = (),
    message: str = "{output} must not overwrite {other}: {path}",
) -> None:
    """Fail before any write when an output would overwrite an input or another output.

    Outputs collide when they resolve to one path or name one existing file (same
    device and inode, so hard links and symlinks count). An input collides with an
    output only when both exist as one file: a missing input has nothing to lose, and
    no input is stat-ed while every output is still missing. ``in_place`` lists
    ``(input label, output label)`` pairs that may name one file on purpose, and
    ``None`` paths are skipped. An input collision formats ``message`` with the
    ``output`` label and the ``other`` input label and ``path``.
    """
    seen: dict[Path, str] = {}
    existing: dict[tuple[int, int], str] = {}
    for label, path in outputs:
        if path is None:
            continue
        resolved = Path(path).resolve()
        identity = _file_identity(resolved)
        other = seen.get(resolved) or (
            existing.get(identity) if identity is not None else None
        )
        if other is not None:
            raise ValueError(f"{label} aliases {other}: {path}")
        seen[resolved] = label
        if identity is not None:
            existing[identity] = label
    if not existing:
        return
    allowed = set(in_place)
    for label, path in inputs:
        if path is None:
            continue
        identity = _file_identity(Path(path))
        output = existing.get(identity) if identity is not None else None
        if output is not None and (label, output) not in allowed:
            raise ValueError(message.format(output=output, other=label, path=path))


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
    replace: bool = False,
    retries: int = 5,
    retry_delay: float = 0.02,
) -> None:
    """Rename ``src`` to ``dst`` with bounded PermissionError retry for transient OS locks."""
    move = src.replace if replace else src.rename
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            move(dst)
            return
        except PermissionError:
            if attempt + 1 >= attempts:
                raise
            time.sleep(retry_delay * (attempt + 1))


def format_exception_with_notes(err: BaseException) -> str:
    """Format ``err`` with any attached ``__notes__`` so secondary diagnostics are not lost."""
    text = str(err)
    notes = [
        str(note).strip()
        for note in (getattr(err, "__notes__", None) or ())
        if str(note).strip()
    ]
    if not notes:
        return text
    return "; ".join([text, *notes]) if text else "; ".join(notes)


def is_benign_cleanup_absence(err: BaseException) -> bool:
    """Return True only for a plain ``FileNotFoundError`` with no attached recovery notes."""
    return isinstance(err, FileNotFoundError) and not any(
        str(note).strip() for note in (getattr(err, "__notes__", None) or ())
    )


def remove_tree_readonly_safe(root: Path) -> None:
    """Recursively remove a private transaction-owned directory, resetting read-only bits.

    On POSIX, preserves native ``shutil.rmtree`` deletion semantics (including fd-based
    Linux traversal) with zero custom permission mutation. On Windows, restricts recovery
    strictly to read-only regular files proven exclusively owned inside ``root``
    (``st_nlink == 1``, ``FILE_ATTRIBUTE_READONLY`` set, not a reparse point/symlink/
    junction, every ancestor directory from ``root`` to the file is a real non-reparse
    directory) and performs at most one direct ``os.unlink`` retry with no recursive
    retries. If the retry fails, mode restoration is best-effort and any restoration
    failure is attached as a note on the primary exception. Fails closed when unsafe and
    lets all genuine errors propagate unchanged.
    """
    root_path = Path(root)
    if os.name != "nt":
        shutil.rmtree(root_path)
        return

    def _is_reparse_or_link(path: Path, st: os.stat_result) -> bool:
        if stat.S_ISLNK(st.st_mode):
            return True
        if getattr(st, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
        ):
            return True
        return hasattr(os.path, "isjunction") and os.path.isjunction(path)

    root_abs = Path(os.path.abspath(os.fspath(root_path)))
    try:
        root_st = os.lstat(root_abs)
    except FileNotFoundError:
        shutil.rmtree(root_path)
        return
    if not stat.S_ISDIR(root_st.st_mode) or _is_reparse_or_link(root_abs, root_st):
        shutil.rmtree(root_path)
        return
    root_dev = root_st.st_dev
    root_str = os.fspath(root_abs).rstrip("\\/")
    root_prefix_norm = os.path.normcase(root_str + os.sep)
    retried: set[str] = set()

    def _exclusively_owned_readonly_file(entry: Path) -> os.stat_result | None:
        entry_str = os.path.abspath(os.fspath(entry))
        entry_prefix = entry_str[: len(root_str) + 1]
        if (
            len(entry_str) <= len(root_str) + 1
            or os.path.normcase(entry_prefix) != root_prefix_norm
        ):
            return None
        # Slice relative path from the original-case entry_str so Windows case-sensitive
        # directories preserve exact ancestor casing during os.lstat() verification.
        rel_parts = Path(entry_str[len(root_str) + 1 :]).parts
        if not rel_parts:
            return None
        entry_abs = Path(entry_str)
        try:
            cursor = root_abs
            for part in rel_parts[:-1]:
                cursor = cursor / part
                dir_st = os.lstat(cursor)
                if (
                    not stat.S_ISDIR(dir_st.st_mode)
                    or _is_reparse_or_link(cursor, dir_st)
                    or (root_dev and dir_st.st_dev != root_dev)
                ):
                    return None
            st = os.lstat(entry_abs)
        except OSError:
            return None
        if (
            not stat.S_ISREG(st.st_mode)
            or _is_reparse_or_link(entry_abs, st)
            or st.st_nlink != 1
            or (root_dev and st.st_dev != root_dev)
        ):
            return None
        ro_attr = getattr(stat, "FILE_ATTRIBUTE_READONLY", 0)
        if not (getattr(st, "st_file_attributes", 0) & ro_attr):
            return None
        return st

    def _onexc(
        func: Callable[..., Any], failed_path: str | bytes, exc: BaseException
    ) -> None:
        if func is not os.unlink or not isinstance(exc, PermissionError):
            raise exc
        path_str = os.fsdecode(failed_path)
        if not path_str:
            raise exc
        # Preserve exact case in retry key so case-distinct siblings inside Windows
        # case-sensitive directories each receive independent retry accounting.
        key = os.path.abspath(path_str)
        if key in retried:
            raise exc
        retried.add(key)
        entry = Path(path_str)
        st = _exclusively_owned_readonly_file(entry)
        if st is None:
            raise exc
        orig_mode = stat.S_IMODE(st.st_mode)
        try:
            os.chmod(entry, st.st_mode | stat.S_IWUSR | stat.S_IRUSR)
        except OSError:
            raise exc
        try:
            os.unlink(entry)
        except BaseException as unlink_err:
            try:
                os.chmod(entry, orig_mode)
            except BaseException as restore_err:
                unlink_err.add_note(
                    f"cleanup retry failed and could not restore read-only permissions on "
                    f"{entry}: {restore_err}"
                )
            raise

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
