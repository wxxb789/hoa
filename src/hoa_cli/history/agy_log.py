"""Decoder for the Antigravity transcript Session Log Format.

Only ``brain/<cid>/.system_generated/logs/transcript_full.jsonl`` is read: ``transcript.jsonl``
truncates fields, and the chunk copies and ``history.jsonl`` repeat the same session. Token
counts are top-level integers on ``PLANNER_RESPONSE``; ``cache_read_tokens`` is not part of
``input_tokens``, so canonical input adds it. Tool results carry no call id and pair with calls
by record order. Step status follows the upstream enum: ``ERROR`` is a failure, and
``CANCELED``, ``INTERRUPTED``, and ``HALTED`` are interruptions.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from .session_events import SessionEvent

FORMAT = "antigravity"
TRANSCRIPT = "transcript_full.jsonl"
PAIRING = "order"
FAILURE_STATUSES = frozenset({"ERROR"})
INTERRUPTION_STATUSES = frozenset({"CANCELED", "INTERRUPTED", "HALTED"})
ABNORMAL_STATUSES = FAILURE_STATUSES | INTERRUPTION_STATUSES
UNSUPPORTED = (f"unsupported: {FORMAT} lacks subagent link",)


def is_transcript(path: Path) -> bool:
    return path.name == TRANSCRIPT and path.parent.name == "logs"


def session_id(path: Path) -> str:
    """The conversation id from ``brain/<cid>/.system_generated/logs/``, else the path."""
    if is_transcript(path) and len(path.parents) > 2:
        return path.parents[2].name
    return path.as_posix()


def _int(value: object) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else None
    )


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _tokens(record: dict) -> dict | None:
    fresh, cached, output = (
        _int(record.get(key))
        for key in ("input_tokens", "cache_read_tokens", "output_tokens")
    )
    if fresh is None and cached is None and output is None:
        return None
    total_input = None if fresh is None else fresh + (cached or 0)
    return {
        "input_tokens": total_input,
        "output_tokens": output,
        "cache_read_tokens": cached,
        "cache_write_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": (
            total_input + output
            if total_input is not None and output is not None
            else None
        ),
    }


def decode(record: dict, locator: str, line: int) -> list[SessionEvent]:
    """Decode one transcript record into Session Events."""
    rtype = _text(record.get("type")).upper()
    status = _text(record.get("status")).upper()
    failed = status in FAILURE_STATUSES
    interrupted = status in INTERRUPTION_STATUSES
    if rtype == "USER_INPUT":
        return [SessionEvent("user", locator, line, text=_text(record.get("content")))]
    if rtype == "PLANNER_RESPONSE":
        events = [
            SessionEvent(
                "assistant",
                locator,
                line,
                text=_text(record.get("content")),
                failed=failed,
                interrupted=interrupted,
                status=status,
                provider=_text(record.get("provider")),
                model=_text(record.get("model")),
            )
        ]
        if (tokens := _tokens(record)) is not None:
            events.append(
                SessionEvent(
                    "usage",
                    locator,
                    line,
                    provider=_text(record.get("provider")),
                    model=_text(record.get("model")),
                    tokens=tokens,
                )
            )
        calls = record.get("tool_calls")
        for index, call in enumerate(calls if isinstance(calls, list) else ()):
            if isinstance(call, dict):
                events.append(
                    SessionEvent(
                        "tool_call",
                        locator,
                        line,
                        name=_text(call.get("name")) or "tool",
                        args=call.get("args")
                        if isinstance(call.get("args"), dict)
                        else {},
                        # The format has no call id; this one only names the call locally.
                        call_id=f"{locator}#{index}",
                    )
                )
        return events
    if rtype == "GENERIC":
        return [
            SessionEvent(
                "tool_result",
                locator,
                line,
                text=record.get("content")
                if isinstance(record.get("content"), str)
                else "",
                failed=failed,
                interrupted=interrupted,
                status=status,
            )
        ]
    if rtype == "ERROR" or (rtype == "SYSTEM_MESSAGE" and (failed or interrupted)):
        return [
            SessionEvent(
                "error",
                locator,
                line,
                text=_text(record.get("content")),
                failed=rtype == "ERROR" or failed,
                interrupted=interrupted,
                status=status or rtype,
            )
        ]
    return []


def read(path: Path, malformed: list[int] | None = None) -> Iterator[SessionEvent]:
    """Stream Session Events from one transcript; malformed line numbers go to ``malformed``."""
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line, raw in enumerate(stream, start=1):
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                record = None
            if isinstance(record, dict):
                yield from decode(record, f"{path.as_posix()}:{line}", line)
            elif malformed is not None:
                malformed.append(line)
