"""Shared source selection and numbered, tolerant streaming transcript decoding."""

import json
import os
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from io import BufferedReader
from typing import BinaryIO

from .cursor import CursorState, bytes_head_sha256
from .redact import RegexPatterns, _dir_allowed, _modified_since
from .steps import DEFAULT_BRIEF_CHARS, build_brief_excerpt

_HEAD_PEEK_BYTES = 512


@dataclass(frozen=True, slots=True)
class Scope:
    allow: re.Pattern[str] | None = None
    deny: re.Pattern[str] | None = None
    models: tuple[re.Pattern[str], ...] = ()
    providers: tuple[re.Pattern[str], ...] = ()
    since: datetime | None = None
    db_since: datetime | None = None
    redact: RegexPatterns = ()
    extra_high_signal: RegexPatterns = ()
    strip_prefixes: RegexPatterns = ()
    brief_chars: int = DEFAULT_BRIEF_CHARS
    min_lines: int = 2
    cursor: CursorState | None = None

    def allows(self, *names: str) -> bool:
        return _dir_allowed(names, self.allow, self.deny)

    def agent_matches(self, meta: dict) -> bool:
        if not self.models and not self.providers:
            return True
        for provider, model in meta.get("model_turns") or ():
            if self.models and (
                not model or not any(pattern.search(model) for pattern in self.models)
            ):
                continue
            if self.providers and (
                not provider
                or not any(pattern.search(provider) for pattern in self.providers)
            ):
                continue
            return True
        return False

    def modified_since(self, path: Path) -> bool:
        return _modified_since(path, self.since)


type EmitSession = Callable[[str, str, str, str, dict, list[dict]], bool]
type ParseSteps = Callable[..., tuple[dict, list[dict]]]


def json_object(raw: object) -> dict:
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _iter_bounded_stream(
    stream: BinaryIO,
    max_bytes: int,
    stream_stats: dict[str, object] | None = None,
) -> Iterator[tuple[int, dict]]:
    consumed = 0
    head_hash = ""
    remaining = max_bytes
    line_no = 0
    try:
        while remaining > 0:
            raw_bytes = stream.readline(remaining)
            if not raw_bytes:
                break
            remaining -= len(raw_bytes)
            if not raw_bytes.endswith(b"\n"):
                decoded = raw_bytes.decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(decoded)
                except ValueError:
                    break
                consumed += len(raw_bytes)
                line_no += 1
                if line_no == 1:
                    head_hash = bytes_head_sha256(raw_bytes)
                yield line_no, (parsed if isinstance(parsed, dict) else {})
                break
            consumed += len(raw_bytes)
            line_no += 1
            if line_no == 1:
                head_hash = bytes_head_sha256(raw_bytes)
            yield line_no, json_object(raw_bytes.decode("utf-8", errors="replace"))
    finally:
        if stream_stats is not None:
            stream_stats["consumed_bytes"] = consumed
            stream_stats["head_sha256"] = head_hash


def numbered_records(
    path: Path,
    *,
    max_bytes: int | None = None,
    prefetched_lines: list[bytes] | None = None,
    stream_stats: dict[str, object] | None = None,
) -> Iterator[tuple[int, dict]]:
    """Stream ``(1-based line, decoded_dict)`` from ``path`` without buffering the full file.

    When ``max_bytes`` is set, reads sequentially up to ``max_bytes`` bytes and withholds
    any unterminated invalid-JSON trailing line so a live writer flushing mid-line is
    revisited on the next run instead of skipped. If ``stream_stats`` is provided, it is
    populated with ``consumed_bytes`` and ``head_sha256`` upon completion.
    """
    if prefetched_lines is not None:
        consumed = 0
        head_hash = bytes_head_sha256(prefetched_lines[0]) if prefetched_lines else ""
        try:
            for line, raw_bytes in enumerate(prefetched_lines, start=1):
                consumed += len(raw_bytes)
                yield line, json_object(raw_bytes.decode("utf-8", errors="replace"))
        finally:
            if stream_stats is not None:
                stream_stats["consumed_bytes"] = consumed
                stream_stats["head_sha256"] = head_hash
        return
    if path.name.endswith(".zst"):
        # A compressed log is complete when written; read it whole (no byte cursor).
        from .codex_log import lines

        for line, raw in enumerate(lines(path), start=1):
            yield line, json_object(raw)
        if stream_stats is not None:
            stream_stats.pop("_stream", None)
            stream_stats["consumed_bytes"] = path.stat().st_size
            stream_stats["head_sha256"] = ""
        return
    if max_bytes is None:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line, raw in enumerate(stream, start=1):
                yield line, json_object(raw)
        return

    borrowed = stream_stats.pop("_stream", None) if stream_stats is not None else None
    if borrowed is not None:
        assert isinstance(borrowed, BufferedReader), type(borrowed)
        yield from _iter_bounded_stream(borrowed, max_bytes, stream_stats)
        return
    with path.open("rb") as stream:
        yield from _iter_bounded_stream(stream, max_bytes, stream_stats)


def commit_cursor_update(meta: dict) -> None:
    """Commit deferred JSON cursor state attached to ``meta`` once a session is accepted."""
    commit = meta.pop("_commit_cursor", None)
    if callable(commit):
        commit()


def first_user_brief(steps: list[dict], *, max_chars: int = DEFAULT_BRIEF_CHARS) -> str:
    if max_chars <= 0:
        return ""
    parts: list[str] = []
    first_line: int | None = None
    for step in steps:
        if step.get("kind") == "user":
            line = step.get("line")
            if first_line is not None and line != first_line:
                break
            raw = str(step.get("raw_user_text") or "").strip()
            if raw:
                if first_line is None:
                    first_line = line
                parts.append(raw)
        elif first_line is not None:
            break
    if not parts:
        return ""
    return build_brief_excerpt("\n".join(parts), max_chars=max_chars)


def parse_with_cursor(
    path: Path,
    scope: Scope,
    parse: ParseSteps,
    *,
    check_min_lines: bool = True,
    check_mtime: bool = True,
) -> tuple[dict, list[dict]] | None:
    cursor = scope.cursor
    if cursor is not None and cursor.is_json:
        prev = cursor.get(path)
        with path.open("rb") as stream:
            stat_before = os.fstat(stream.fileno())
            if (
                prev is not None
                and stat_before.st_size == prev.size
                and stat_before.st_mtime_ns == prev.mtime_ns
            ):
                if not prev.head_sha256:
                    return None
                first_check = (
                    stream.readline(min(stat_before.st_size, _HEAD_PEEK_BYTES))
                    if stat_before.st_size > 0
                    else b""
                )
                if bytes_head_sha256(first_check) == prev.head_sha256:
                    return None
                stream.seek(0)
            if (
                check_mtime
                and scope.since is not None
                and stat_before.st_mtime < scope.since.timestamp()
            ):
                return None
            # Probe only the first line (<=512 bytes) on the SAME open file handle,
            # then rewind to byte 0 so file rotation between probe and parse cannot drop lines.
            first = (
                stream.readline(min(stat_before.st_size, _HEAD_PEEK_BYTES))
                if stat_before.st_size > 0
                else b""
            )
            probe_head_hash = bytes_head_sha256(first) if first else ""
            stream.seek(0)
            if (
                prev is None
                or stat_before.st_size < prev.size
                or prev.lines <= 0
                or stat_before.st_size == prev.size
            ):
                action, start_line, cached_brief = "full", 1, ""
            elif prev.head_sha256 and probe_head_hash != prev.head_sha256:
                action, start_line, cached_brief = "full", 1, ""
            else:
                action, start_line, cached_brief = (
                    "incremental",
                    prev.lines + 1,
                    prev.brief_excerpt,
                )
            stream_stats: dict[str, object] = {"_stream": stream}
            meta, steps = parse(
                path,
                scope.redact,
                scope.extra_high_signal,
                strip_prefixes=scope.strip_prefixes,
                start_line=start_line if action == "incremental" else 1,
                max_bytes=stat_before.st_size,
                stream_stats=stream_stats,
            )
            total_lines = int(meta.get("raw_lines") or 0)
            actual_head_hash = str(stream_stats.get("head_sha256") or "")
            if action == "incremental" and (
                total_lines < start_line - 1
                or (
                    prev is not None
                    and prev.head_sha256
                    and actual_head_hash != prev.head_sha256
                )
            ):
                # File shrank in line count or was rewritten in place; re-parse from line 1.
                stream.seek(0)
                stream_stats = {"_stream": stream}
                meta, steps = parse(
                    path,
                    scope.redact,
                    scope.extra_high_signal,
                    strip_prefixes=scope.strip_prefixes,
                    start_line=1,
                    max_bytes=stat_before.st_size,
                    stream_stats=stream_stats,
                )
                total_lines = int(meta.get("raw_lines") or 0)
                action = "full"
                cached_brief = ""
            consumed = stream_stats.get("consumed_bytes")
            consumed_bytes = consumed if isinstance(consumed, int) else 0
            head_hash = str(stream_stats.get("head_sha256") or "")
        # If a partial trailing line was withheld (consumed_bytes < stat_before.st_size),
        # store consumed_bytes so the next run sees size > prev.size and picks up that line once flushed.
        recorded_size = consumed_bytes
        recorded_mtime_ns = (
            stat_before.st_mtime_ns if consumed_bytes == stat_before.st_size else 0
        )
        if action == "incremental" and total_lines == start_line - 1 and not steps:
            # Trailing bytes/whitespace only, no new JSONL lines added; record stat and skip emitting.
            cursor.record(
                path,
                size=recorded_size,
                lines=total_lines,
                mtime_ns=recorded_mtime_ns,
                brief_excerpt=cached_brief,
                head_sha256=head_hash,
            )
            return None
        extracted_brief = first_user_brief(steps, max_chars=scope.brief_chars)
        pre_window_brief = str(meta.get("brief_excerpt") or "").strip()
        saw_pre_window_user = bool(meta.get("saw_pre_window_user"))
        if scope.brief_chars <= 0:
            brief = ""
            # Preserve previously cached brief in cursor.json if this run disabled brief output.
            stored_brief = cached_brief
        elif action == "incremental":
            if pre_window_brief:
                brief = build_brief_excerpt(
                    pre_window_brief, max_chars=scope.brief_chars
                )
            elif saw_pre_window_user:
                # Pre-window user prompt was re-parsed under current strip/redact rules and reduced to empty:
                # do NOT resurrect stale cached_brief; fall back to any new in-window user instruction.
                brief = extracted_brief
            else:
                brief = extracted_brief or (
                    build_brief_excerpt(cached_brief, max_chars=scope.brief_chars)
                    if cached_brief
                    else ""
                )
            stored_brief = brief
        else:
            brief = extracted_brief or (
                build_brief_excerpt(pre_window_brief, max_chars=scope.brief_chars)
                if pre_window_brief
                else ""
            )
            stored_brief = brief
        meta["brief_excerpt"] = brief
        if (check_min_lines and total_lines <= scope.min_lines) or not steps:
            # Do not advance cursor for still-growing short sessions (<= min_lines) or excluded/empty sessions.
            return None
        # Defer cursor commit until emit() confirms the session matched scope/model filters.
        meta["_commit_cursor"] = lambda: cursor.record(
            path,
            size=recorded_size,
            lines=total_lines,
            mtime_ns=recorded_mtime_ns,
            brief_excerpt=stored_brief,
            head_sha256=head_hash,
        )
        return meta, steps

    if check_mtime and not scope.modified_since(path):
        return None
    meta, steps = parse(
        path,
        scope.redact,
        scope.extra_high_signal,
        strip_prefixes=scope.strip_prefixes,
    )
    meta["brief_excerpt"] = first_user_brief(steps, max_chars=scope.brief_chars)
    if (check_min_lines and meta["raw_lines"] <= scope.min_lines) or not steps:
        return None
    return meta, steps


def project_dirs(root: Path, scope: Scope) -> tuple[dict, list[Path]]:
    if not root.exists():
        return {"root": str(root), "status": "not-found"}, []
    included = []
    skipped = 0
    for path in sorted(p for p in root.iterdir() if p.is_dir()):
        if scope.allows(path.name):
            included.append(path)
        else:
            skipped += 1
    return {
        "root": str(root),
        "status": "available",
        "included_dirs": len(included),
        "skipped_dirs": skipped,
    }, included


def compile_patterns(
    patterns: str | Iterable[str] | None,
) -> tuple[re.Pattern[str], ...]:
    if patterns is None:
        return ()
    raw = (patterns,) if isinstance(patterns, str) else tuple(patterns)
    return tuple(re.compile(pattern) for pattern in raw if pattern)


def project_logs(
    project: Path,
    scope: Scope,
    parse: ParseSteps,
    *,
    nested: bool = False,
    exclude: frozenset[str] = frozenset(),
) -> Iterator[tuple[Path, dict, list[dict]]]:
    candidates = project.rglob("*.jsonl") if nested else project.glob("*.jsonl")
    paths = [path for path in candidates if path.is_file() and path.name not in exclude]
    for path in sorted(paths):
        parsed = parse_with_cursor(path, scope, parse, check_min_lines=True)
        if parsed is not None:
            meta, steps = parsed
            yield path, meta, steps
