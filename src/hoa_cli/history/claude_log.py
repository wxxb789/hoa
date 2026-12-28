"""Decoder for the Claude Code session Session Log Format.

Only session files are read; a ``stream-json`` stdout capture (``system/init``, ``result``) is
unsupported. A user turn is a ``user`` record without ``isMeta`` or ``isCompactSummary``, whose
``origin`` is absent or ``kind == "human"``, carrying text that is not a ``tool_result`` and does
not start with ``<tag`` or ``[Request interrupted by user``; a ``queued_command`` prompt
attachment is a user turn too. A tool error is ``tool_result.is_error``. An assistant error is
``isApiErrorMessage``; ``system/api_error`` is a retry notice. Usage is the last record per
``message.id``; the ``<synthetic>`` model is not a model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .session_events import SessionEvent

FORMAT = "claude"
PAIRING = "id"
STDOUT_MARKERS = frozenset({"result"})
SYNTHETIC_MODEL = "<synthetic>"
UNSUPPORTED_STDOUT = (
    "unsupported: claude stream-json stdout capture is not a session log"
)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def tokens(raw: object) -> dict | None:
    """Canonical tokens: input adds cache read and cache creation."""
    if not isinstance(raw, dict):
        return None

    data: dict = raw

    def first(*keys: str) -> int | None:
        return next((v for key in keys if (v := _int(data.get(key))) is not None), None)

    fresh, output = first("input_tokens"), first("output_tokens")
    if fresh is None and output is None:
        return None
    cache_read = first("cache_read_input_tokens", "cache_read_tokens")
    cache_write = first(
        "cache_creation_input_tokens", "cache_write_input_tokens", "cache_write_tokens"
    )
    total_input = (
        None if fresh is None else fresh + (cache_read or 0) + (cache_write or 0)
    )
    return {
        "input_tokens": total_input,
        "output_tokens": output,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": first("reasoning_tokens"),
        "total_tokens": (
            total_input + output
            if total_input is not None and output is not None
            else None
        ),
    }


def is_human_text(text: str) -> bool:
    return (
        bool(text)
        and not text.startswith("<")
        and not text.startswith("[Request interrupted by user")
    )


def is_stdout_capture(record: dict) -> bool:
    kind = record.get("type")
    return kind in STDOUT_MARKERS or (
        kind == "system" and record.get("subtype") == "init"
    )


def decode(record: dict, locator: str, line: int) -> list[SessionEvent]:
    """Decode one session record into Session Events."""
    kind = record.get("type")
    base: dict[str, Any] = {
        "entry_id": _text(record.get("uuid")),
        "parent_id": _text(record.get("parentUuid")),
        "timestamp": _text(record.get("timestamp")),
    }
    if kind == "attachment":
        attachment = record.get("attachment")
        if isinstance(attachment, dict) and attachment.get("type") == "queued_command":
            prompt = attachment.get("prompt")
            text = _text(prompt) if isinstance(prompt, str) else ""
            if is_human_text(text):
                return [SessionEvent("user", locator, line, text=text, **base)]
        return []
    if kind == "system":
        subtype = record.get("subtype")
        if subtype in ("api_error", "turn_aborted") or record.get("level") in (
            "error",
            "warning",
        ):
            text = record.get("content") or record.get("error") or ""
            return [
                SessionEvent(
                    "error",
                    locator,
                    line,
                    text=text if isinstance(text, str) else str(text),
                    status=str(subtype or record.get("level")),
                    # api_error is a retry notice; turn_aborted stops the turn.
                    interrupted=subtype == "turn_aborted",
                    **base,
                )
            ]
        return []
    if kind not in ("user", "assistant"):
        return []
    message = raw if isinstance(raw := record.get("message"), dict) else {}
    content = message.get("content")
    blocks = (
        [{"type": "text", "text": content}]
        if isinstance(content, str)
        else [block for block in content or () if isinstance(block, dict)]
    )
    if kind == "user":
        events = []
        origin = record.get("origin")
        human = (
            not record.get("isMeta")
            and not record.get("isCompactSummary")
            and (
                origin is None
                or (isinstance(origin, dict) and origin.get("kind") == "human")
            )
        )
        for block in blocks:
            if block.get("type") == "tool_result":
                events.append(
                    SessionEvent(
                        "tool_result",
                        locator,
                        line,
                        text=_result_text(block.get("content")),
                        call_id=_text(block.get("tool_use_id")),
                        failed=block.get("is_error") is True,
                        **base,
                    )
                )
            elif human and block.get("type") == "text":
                text = _text(block.get("text"))
                if is_human_text(text):
                    events.append(
                        SessionEvent("user", locator, line, text=text, **base)
                    )
        return events
    model = _text(message.get("model"))
    texts = tuple(
        text
        for block in blocks
        if block.get("type") == "text" and (text := _text(block.get("text")))
    )
    stop = _text(message.get("stop_reason"))
    events = [
        SessionEvent(
            "assistant",
            locator,
            line,
            text="\n".join(texts),
            parts=texts,
            failed=record.get("isApiErrorMessage") is True
            or bool(_error(record, message)),
            interrupted=stop in ("max_tokens", "refusal")
            and record.get("isApiErrorMessage") is not True,
            status=stop,
            provider=_text(message.get("provider")),
            model="" if model == SYNTHETIC_MODEL else model,
            call_id=_text(message.get("id")),
            args=_error(record, message) or None,
            **base,
        )
    ]
    used = tokens(message.get("usage"))
    if model == SYNTHETIC_MODEL:
        used = None  # a client-side error stub: no model ran, so there is no usage
    if used is not None:
        events.append(
            SessionEvent(
                "usage",
                locator,
                line,
                model="" if model == SYNTHETIC_MODEL else model,
                call_id=_text(message.get("id")),
                tokens=used,
                **base,
            )
        )
    for block in blocks:
        if block.get("type") == "tool_use":
            events.append(
                SessionEvent(
                    "tool_call",
                    locator,
                    line,
                    name=_text(block.get("name")) or "tool",
                    args=block.get("input")
                    if isinstance(block.get("input"), dict)
                    else {},
                    call_id=_text(block.get("id")),
                    **base,
                )
            )
    return events


def _error(record: dict, message: dict) -> str:
    raw = record.get("error")
    if isinstance(raw, dict):
        raw = raw.get("message") or raw.get("type")
    return _text(raw) or _text(message.get("errorMessage"))


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            _text(block.get("text"))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def subagent_link(path: Path) -> tuple[str, str, str | None] | None:
    """For ``<sid>/subagents/[workflows/<run>/]agent-<id>.jsonl``: (session id, agent id,
    parent agent id or None for the main session).

    A plain subagent's ``.meta.json`` names the ``toolUseId`` that spawned it; the parent is
    whichever transcript of that session issued that tool call. A workflow agent belongs to
    the session that started the run.
    """
    parts = path.parts
    if "subagents" not in parts or not path.stem.startswith("agent-"):
        return None
    index = len(parts) - 1 - parts[::-1].index("subagents")
    session_dir = Path(*parts[:index])
    agent_id = path.stem.removeprefix("agent-")
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except OSError, ValueError:
        meta = {}
    tool_use = meta.get("toolUseId") if isinstance(meta, dict) else None
    parent = None
    if isinstance(tool_use, str) and tool_use:
        for candidate in sorted((session_dir / "subagents").rglob("agent-*.jsonl")):
            if candidate != path and tool_use in _issued_tool_ids(candidate):
                parent = candidate.stem.removeprefix("agent-")
                break
    return session_dir.name, agent_id, parent


def _issued_tool_ids(path: Path) -> set[str]:
    """Ids of the tool calls a transcript's own assistant records issued."""
    ids: set[str] = set()
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for raw in stream:
                if '"tool_use"' not in raw:
                    continue
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("type") != "assistant":
                    continue
                message = record.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                for block in content if isinstance(content, list) else ():
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        ids.add(_text(block.get("id")))
    except OSError:
        pass
    return ids
