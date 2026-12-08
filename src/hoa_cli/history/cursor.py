"""JSON v2 incremental line-offset cursor and legacy ISO timestamp cursor support."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

CURSOR_VERSION = 2
_HEAD_HASH_BYTES = 512


@dataclass(slots=True)
class FileCursor:
    size: int = 0
    lines: int = 0
    mtime_ns: int = 0
    brief_excerpt: str = ""
    head_sha256: str = ""

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "size": self.size,
            "lines": self.lines,
            "mtime_ns": self.mtime_ns,
            "brief_excerpt": self.brief_excerpt,
        }
        if self.head_sha256:
            out["head_sha256"] = self.head_sha256
        return out


@dataclass(slots=True)
class CursorState:
    path: Path
    is_json: bool
    last_run_at: datetime | None = None
    files: dict[str, FileCursor] = field(default_factory=dict)

    def key(self, file_path: Path) -> str:
        return str(file_path.resolve())

    def get(self, file_path: Path) -> FileCursor | None:
        return self.files.get(self.key(file_path))

    def record(
        self,
        file_path: Path,
        *,
        size: int,
        lines: int,
        mtime_ns: int,
        brief_excerpt: str,
        head_sha256: str = "",
    ) -> None:
        self.files[self.key(file_path)] = FileCursor(
            size=size,
            lines=lines,
            mtime_ns=mtime_ns,
            brief_excerpt=brief_excerpt,
            head_sha256=head_sha256,
        )

    def save(self, run_started: datetime) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.is_json:
            text = run_started.isoformat() + "\n"
        else:
            payload = {
                "version": CURSOR_VERSION,
                "last_run_at": run_started.isoformat(),
                "files": {path: entry.to_dict() for path, entry in sorted(self.files.items())},
            }
            text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        _atomic_write_text(self.path, text)


def _atomic_write_text(path: Path, text: str) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def bytes_head_sha256(first_line: bytes, limit: int = _HEAD_HASH_BYTES) -> str:
    head = first_line[:limit]
    return hashlib.sha256(head).hexdigest() if head else ""


def file_head_sha256(path: Path, limit: int = _HEAD_HASH_BYTES) -> str:
    with path.open("rb") as handle:
        head = handle.readline(limit)
    return hashlib.sha256(head).hexdigest() if head else ""


def _parse_int(value: object, *, field_name: str, cursor_path: Path) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid {field_name} in {cursor_path}: {value!r}")
    return value


def load_cursor(path: Path) -> CursorState:
    is_json = path.suffix.lower() == ".json"
    state = CursorState(path=path, is_json=is_json)
    if not path.is_file():
        return state
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return state
    if not is_json:
        try:
            state.last_run_at = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"invalid cursor timestamp in {path}: {raw!r}") from exc
        return state
    # Backward compatibility: accept a legacy plain ISO timestamp stored at a .json path,
    # upgrading it to v2 JSON format on save.
    if not raw.startswith("{"):
        try:
            state.last_run_at = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"invalid JSON cursor in {path}: {exc}") from exc
        return state
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON cursor in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"invalid JSON cursor in {path}: expected a JSON object")
    version = payload.get("version")
    if version != CURSOR_VERSION:
        raise ValueError(f"unsupported cursor version in {path}: {version!r} (expected {CURSOR_VERSION})")
    last_run_raw = payload.get("last_run_at")
    if last_run_raw is not None:
        if not isinstance(last_run_raw, str):
            raise ValueError(f"invalid last_run_at in {path}: {last_run_raw!r}")
        try:
            state.last_run_at = datetime.fromisoformat(last_run_raw)
        except ValueError as exc:
            raise ValueError(f"invalid cursor timestamp in {path}: {last_run_raw!r}") from exc
    raw_files = payload.get("files")
    if raw_files is None:
        return state
    if not isinstance(raw_files, dict):
        raise ValueError(f"invalid files map in {path}: expected a JSON object")
    for file_key, entry in raw_files.items():
        if not isinstance(file_key, str) or not isinstance(entry, dict):
            raise ValueError(f"invalid file cursor entry in {path}: {file_key!r}")
        brief = entry.get("brief_excerpt", "")
        if not isinstance(brief, str):
            raise ValueError(f"invalid brief_excerpt in {path} for {file_key!r}")
        head_hash = entry.get("head_sha256", "")
        if not isinstance(head_hash, str):
            raise ValueError(f"invalid head_sha256 in {path} for {file_key!r}")
        state.files[file_key] = FileCursor(
            size=_parse_int(entry.get("size", 0), field_name="size", cursor_path=path),
            lines=_parse_int(entry.get("lines", 0), field_name="lines", cursor_path=path),
            mtime_ns=_parse_int(entry.get("mtime_ns", 0), field_name="mtime_ns", cursor_path=path),
            brief_excerpt=brief,
            head_sha256=head_hash,
        )
    return state


def file_cursor_action(
    path: Path, cursor: CursorState | None, stat_result: os.stat_result | None = None,
) -> tuple[str, int, str]:
    """Return ``(action, start_line, cached_brief)`` for a JSONL file.

    Actions:
      - ``"full"``: parse from line 1 (new file, non-JSON cursor, or truncated/rotated file)
      - ``"incremental"``: parse appended lines starting at ``start_line`` (> 1)
      - ``"skip"``: unchanged file (same size and mtime_ns)
    """
    if cursor is None or not cursor.is_json:
        return "full", 1, ""
    prev = cursor.get(path)
    if prev is None:
        return "full", 1, ""
    stat = stat_result if stat_result is not None else path.stat()
    size, mtime_ns = stat.st_size, stat.st_mtime_ns
    if size < prev.size:
        return "full", 1, ""
    if size == prev.size and mtime_ns == prev.mtime_ns:
        return "skip", 0, prev.brief_excerpt
    if size == prev.size:
        # Rewritten in place with the same byte length: safest is full re-parse.
        return "full", 1, ""
    if prev.lines <= 0:
        return "full", 1, ""
    if prev.head_sha256 and file_head_sha256(path) != prev.head_sha256:
        # Replaced/rotated in place with a larger file whose header changed.
        return "full", 1, ""
    return "incremental", prev.lines + 1, prev.brief_excerpt
