"""Decoder for the OMP and Pi session Session Log Formats.

Both write ``type:"message"`` entries in a ``parentId`` tree under a ``type:"session"`` header;
``message_end`` is json-mode stdout, not a session record, so a stdout capture is unsupported. A
user turn is a ``user`` message whose ``attribution`` is absent or ``"user"`` and that is not
``synthetic``. A tool error is ``toolResult.isError``. Usage comes from assistant messages plus
OMP ``model_usage`` and Pi ``usage`` / ``compaction`` / ``branch_summary`` entries; reasoning
tokens are already inside ``output``. A ``parentSession`` header marks lineage (a fork), not a
subagent.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from .redact import strip_omp_reminders, text_blocks
from .session_events import SessionEvent

PAIRING = "id"
STDOUT_TYPES = frozenset(
    {"message_end", "message_start", "message_update", "agent_end"}
)
USAGE_ENTRY_TYPES = frozenset({"model_usage", "usage", "compaction", "branch_summary"})
INTERRUPT_STOPS = frozenset({"aborted"})
FAILURE_STOPS = frozenset({"error", "length"})
UNSUPPORTED_STDOUT = "unsupported: {fmt} stdout capture is not a session log"


def _int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def tokens(raw: object) -> dict | None:
    """Canonical tokens: input adds cache read/write; reasoning is already inside output."""
    if not isinstance(raw, dict):
        return None

    def first(*keys: str) -> int | None:
        # Upstream camelCase keys; snake_case keys appear in HOA cohort fixtures.
        return next((v for key in keys if (v := _int(raw.get(key))) is not None), None)

    fresh = first("input", "input_tokens")
    output = first("output", "output_tokens")
    cache_read = first("cacheRead", "cache_read_tokens")
    cache_write = first("cacheWrite", "cache_write_tokens")
    reasoning = first("reasoningTokens", "reasoning", "reasoning_tokens")
    if fresh is None and output is None:
        return None
    total_input = (
        None if fresh is None else fresh + (cache_read or 0) + (cache_write or 0)
    )
    return {
        "input_tokens": total_input,
        "output_tokens": output,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "total_tokens": (
            total_input + output
            if total_input is not None and output is not None
            else None
        ),
    }


def user_text(content: object) -> str:
    text = strip_omp_reminders(text_blocks(content)).strip()
    if text.startswith("<chat-history-summary>") and "</chat-history-summary>" in text:
        text = text.split("</chat-history-summary>", 1)[1].strip()
    return text


def decode(record: dict, locator: str, line: int) -> list[SessionEvent]:
    """Decode one session entry into Session Events (header and stdout lines yield none)."""
    kind = record.get("type")
    base = {
        "entry_id": _text(record.get("id")),
        "parent_id": _text(record.get("parentId")),
        "timestamp": _text(record.get("timestamp")),
    }
    if kind in USAGE_ENTRY_TYPES:
        used = tokens(record.get("usage"))
        if used is None:
            return []
        return [
            SessionEvent(
                "usage",
                locator,
                line,
                provider=_text(record.get("provider")),
                model=_text(record.get("model")),
                tokens=used,
                **base,
            )
        ]
    if kind != "message" or not isinstance(message := record.get("message"), dict):
        return []
    role = message.get("role")
    content = message.get("content")
    if role == "user":
        human = message.get("attribution") in (None, "user") and not message.get(
            "synthetic"
        )
        if not human:
            return []
        return [SessionEvent("user", locator, line, text=user_text(content), **base)]
    if role == "assistant":
        stop = _text(message.get("stopReason")).casefold()
        error = _text(message.get("errorMessage"))
        provider = _text(message.get("provider"))
        model = _text(message.get("model")) or _text(message.get("modelId"))
        texts = (
            [content.strip()]
            if isinstance(content, str)
            else [
                _text(block.get("text"))
                for block in content or ()
                if isinstance(block, dict) and block.get("type") == "text"
            ]
        )
        events = [
            SessionEvent(
                "assistant",
                locator,
                line,
                text="\n".join(text for text in texts if text),
                parts=tuple(text for text in texts if text),
                failed=stop in FAILURE_STOPS or bool(error),
                interrupted=stop in INTERRUPT_STOPS,
                status=stop,
                provider=provider,
                model=model,
                args=error or None,
                **base,
            )
        ]
        if (used := tokens(message.get("usage"))) is not None:
            events.append(
                SessionEvent(
                    "usage",
                    locator,
                    line,
                    provider=provider,
                    model=model,
                    tokens=used,
                    **base,
                )
            )
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "toolCall":
                args = block.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                events.append(
                    SessionEvent(
                        "tool_call",
                        locator,
                        line,
                        name=_text(block.get("name")) or "tool",
                        args=args if isinstance(args, dict) else {},
                        call_id=_text(block.get("id")),
                        **base,
                    )
                )
        return events
    if role == "toolResult":
        events = [
            SessionEvent(
                "tool_result",
                locator,
                line,
                text=text_blocks(content),
                name=_text(message.get("toolName")) or "tool",
                call_id=_text(message.get("toolCallId")),
                failed=message.get("isError") is True,
                **base,
            )
        ]
        return events
    return []


def is_stdout_capture(record: dict) -> bool:
    return record.get("type") in STDOUT_TYPES


def read(
    path: Path, malformed: list[int] | None = None, stdout: list[int] | None = None
) -> Iterator[tuple[dict, list[SessionEvent]]]:
    """Yield each entry with its events; bad lines go to ``malformed``, stdout lines to ``stdout``."""
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line, raw in enumerate(stream, start=1):
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                record = None
            if not isinstance(record, dict):
                if malformed is not None:
                    malformed.append(line)
                continue
            if is_stdout_capture(record) and stdout is not None:
                stdout.append(line)
            yield record, decode(record, f"{path.as_posix()}:{line}", line)


def _header(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for _, raw in zip(range(3), stream):
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get("type") == "session":
                    return record
    except OSError:
        pass
    return {}


def entry_key(record: dict) -> tuple[str, str] | None:
    entry_id = record.get("id")
    if not isinstance(entry_id, str) or not entry_id or record.get("type") == "session":
        return None
    return entry_id, str(record.get("timestamp") or "")


def omp_host(path: Path) -> str:
    """``pi`` for a session file under a Pi sessions tree (an ancestor directory named ``pi`` or
    ``.pi``), else ``omp``: the two formats share one schema, so the layout names the Host."""
    return "pi" if any(part in ("pi", ".pi") for part in path.parent.parts) else "omp"


def header_id(path: Path) -> str | None:
    """The native session id in a session file's header."""
    native = _header(path).get("id")
    return native if isinstance(native, str) and native else None


def parent_file(path: Path, parent: str) -> Path | None:
    """Resolve a ``parentSession`` lineage marker (a path or a session id) to a file."""
    if parent.endswith(".jsonl") or "/" in parent or "\\" in parent:
        marker = Path(parent.replace("\\", "/"))
        for candidate in (marker, path.parent / marker, path.parent / marker.name):
            if candidate.is_file() and candidate.resolve() != path.resolve():
                return candidate
        return None
    for candidate in sorted(path.parent.glob("*.jsonl")):
        if candidate != path and _header(candidate).get("id") == parent:
            return candidate
    return None


def copied_keys(path: Path) -> set[tuple[str, str]]:
    """Entry keys a fork copied from its parent session; they belong to the parent."""
    parent = _header(path).get("parentSession")
    if not isinstance(parent, str) or not parent:
        return set()
    source = parent_file(path, parent)
    if source is None:
        return set()
    keys = set()
    with source.open(encoding="utf-8", errors="replace") as stream:
        for raw in stream:
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict) and (key := entry_key(record)) is not None:
                keys.add(key)
    return keys
