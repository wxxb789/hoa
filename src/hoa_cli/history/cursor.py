"""JSON v2 incremental line-offset cursor and legacy ISO timestamp cursor support."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..io import atomic_write_text

CURSOR_VERSION = 3  # 3: span ids are {host}:{native} Session keys (Goal 0021)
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
    hold_watermark: bool = False
    held_watermark_floor: datetime | None = None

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

    def effective_watermark(self, run_started: datetime) -> datetime | None:
        if not self.hold_watermark:
            return run_started
        if self.last_run_at is None:
            return None
        if self.held_watermark_floor is None:
            return self.last_run_at
        return (
            self.held_watermark_floor
            if self.held_watermark_floor.timestamp() < self.last_run_at.timestamp()
            else self.last_run_at
        )

    def save(self, run_started: datetime) -> datetime | None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        effective_watermark = self.effective_watermark(run_started)
        if not self.is_json:
            if effective_watermark is None:
                return None
            text = effective_watermark.isoformat() + "\n"
        else:
            payload = {
                "version": CURSOR_VERSION,
                "last_run_at": effective_watermark.isoformat()
                if effective_watermark is not None
                else None,
                "files": {
                    path: entry.to_dict() for path, entry in sorted(self.files.items())
                },
            }
            text = (
                json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
                + "\n"
            )
        atomic_write_text(self.path, text)
        return effective_watermark


def bytes_head_sha256(first_line: bytes, limit: int = _HEAD_HASH_BYTES) -> str:
    head = first_line[:limit]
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
        raise ValueError(
            f"unsupported cursor version in {path}: {version!r} (expected {CURSOR_VERSION})"
        )
    last_run_raw = payload.get("last_run_at")
    if last_run_raw is not None:
        if not isinstance(last_run_raw, str):
            raise ValueError(f"invalid last_run_at in {path}: {last_run_raw!r}")
        try:
            state.last_run_at = datetime.fromisoformat(last_run_raw)
        except ValueError as exc:
            raise ValueError(
                f"invalid cursor timestamp in {path}: {last_run_raw!r}"
            ) from exc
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
            lines=_parse_int(
                entry.get("lines", 0), field_name="lines", cursor_path=path
            ),
            mtime_ns=_parse_int(
                entry.get("mtime_ns", 0), field_name="mtime_ns", cursor_path=path
            ),
            brief_excerpt=brief,
            head_sha256=head_hash,
        )
    return state
