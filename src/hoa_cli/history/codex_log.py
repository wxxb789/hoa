"""Reader rules for the Codex rollout Session Log Format.

Codex writes ``rollout-*.jsonl`` and compresses older rollouts to ``rollout-*.jsonl.zst``; both
are read (stdlib ``compression.zstd``). A subagent rollout repeats its parent's ``session_meta``
after its own: only the ``session_meta`` whose id matches the thread (the first one) describes
the thread, and the parent is ``source.subagent.thread_spawn.parent_thread_id``. A ``codex
exec --json`` stdout capture (``thread.started``, ``turn.*``, ``item.*``) is not a Session Log
Format and is reported unsupported.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from compression import zstd
from pathlib import Path

from .redact import strip_codex_frames
from .session_events import SessionEvent

ROLLOUT_GLOBS = ("rollout-*.jsonl", "rollout-*.jsonl.zst")
EXEC_STREAM_TYPES = frozenset(
    {
        "thread.started",
        "turn.started",
        "turn.completed",
        "turn.failed",
        "item.started",
        "item.updated",
        "item.completed",
    }
)
UNSUPPORTED_EXEC = "unsupported: codex exec stdout capture is not a session log"
PAIRING = "id"
_EXIT_HEADER = re.compile(r"^(?:Exit code:|Process exited with code) (\d+)$", re.M)


def is_rollout(path: Path) -> bool:
    return path.name.startswith("rollout-") and path.name.endswith(
        (".jsonl", ".jsonl.zst")
    )


def resolve(path: Path) -> Path:
    """The rollout on disk: Codex compresses ``.jsonl`` to ``.jsonl.zst`` in place, and an
    index may still name the uncompressed path."""
    zst = path.with_name(path.name + ".zst")
    return zst if not path.is_file() and zst.is_file() else path


def rollouts(root: Path) -> list[Path]:
    """Every rollout under ``root``; mid-compression, the ``.jsonl`` wins over its ``.zst``."""
    found = {p for pattern in ROLLOUT_GLOBS for p in root.rglob(pattern) if p.is_file()}
    return sorted(
        p
        for p in found
        if p.with_name(p.name.removesuffix(".zst")) not in found
        or not p.name.endswith(".zst")
    )


def open_binary(path: Path) -> io.BufferedIOBase:
    """A binary stream of the rollout's JSONL bytes, decompressing ``.zst``."""
    if path.name.endswith(".zst"):
        try:
            return io.BytesIO(zstd.decompress(path.read_bytes()))
        except zstd.ZstdError as exc:
            raise OSError(f"{path.name}: unreadable zstd ({exc})") from exc
    return path.open("rb")


def lines(path: Path) -> Iterator[str]:
    with open_binary(path) as stream:
        for raw in stream:
            yield raw.decode("utf-8", errors="replace")


def thread_meta(rows: list[dict]) -> dict:
    """The first ``session_meta`` payload: later ones are an inherited parent prefix."""
    for row in rows:
        if row.get("type") == "session_meta" and isinstance(
            payload := row.get("payload"), dict
        ):
            return payload
    return {}


def parent_thread(meta: dict) -> str | None:
    source = meta.get("source")
    sub = source.get("subagent") if isinstance(source, dict) else None
    spawn = sub.get("thread_spawn") if isinstance(sub, dict) else None
    parent = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
    return parent if isinstance(parent, str) and parent else None


def is_exec_stream(rows: list[dict]) -> bool:
    return any(row.get("type") in EXEC_STREAM_TYPES for row in rows) and not any(
        row.get("type") == "session_meta" for row in rows
    )


def read_rows(path: Path) -> list[dict]:
    rows = []
    for raw in lines(path):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


# Paginated-history item types that are not tool calls (upstream ``TurnItem`` variants).
NON_TOOL_ITEMS = frozenset(
    {
        "agentmessage",
        "contextcompaction",
        "enteredreviewmode",
        "error",
        "exitedreviewmode",
        "hookprompt",
        "plan",
        "reasoning",
        "subagentactivity",
        "todolist",
        "usermessage",
    }
)


def is_tool_item(item_type: str) -> bool:
    return (
        bool(item_type) and item_type.replace("_", "").casefold() not in NON_TOOL_ITEMS
    )


def tool_failed(item: dict) -> bool:
    """A completed tool item failed: ``status: failed``, a non-zero exit code, or an MCP error."""
    exit_code = item.get("exit_code", item.get("exitCode"))
    raw = item.get("result")
    if isinstance(raw, str):  # a pre-pagination MCP output is a JSON string
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    result = raw if isinstance(raw, dict) else {}
    if isinstance(ok := result.get("Ok"), dict):
        result = ok
    structured = result.get("structuredContent", result.get("structured_content"))
    return (
        item.get("status") == "failed"
        or (type(exit_code) is int and exit_code != 0)
        or "Err" in result
        or bool(item.get("error"))
        or any(
            isinstance(part, dict)
            and (part.get("isError") is True or part.get("is_error") is True)
            for part in (result, structured)
        )
    )


def message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block if isinstance(block, str) else str(block.get("text") or "")
        for block in content
        if isinstance(block, str)
        or (
            isinstance(block, dict)
            and str(block.get("type", "text")).casefold()
            in ("text", "input_text", "output_text")
        )
    )


def paginated(rows: list[dict]) -> bool:
    """Paginated history persists ``item_completed``; older rollouts only ``response_item``."""
    return any(
        row.get("type") == "event_msg"
        and isinstance(payload := row.get("payload"), dict)
        and payload.get("type") == "item_completed"
        for row in rows
    )


def legacy_item(payload: dict, calls: dict[str, tuple[str, dict]]) -> tuple[str, dict]:
    """Map a pre-pagination ``response_item`` to the paginated item it stands for. A call is
    held in ``calls`` and returned as an item when its output arrives."""
    kind, call_id = payload.get("type"), payload.get("call_id")
    if kind == "message" and payload.get("role") in ("user", "assistant"):
        return ("UserMessage" if payload["role"] == "user" else "AgentMessage"), payload
    if kind in ("function_call", "custom_tool_call") and isinstance(call_id, str):
        name = str(payload.get("name") or "tool")
        raw = payload.get("arguments", payload.get("input"))
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            args = raw
        fields = args if isinstance(args, dict) else {}
        if name in ("exec_command", "shell_command", "shell", "write_stdin"):
            item = {"command": fields.get("cmd") or fields.get("command") or name}
            calls[call_id] = ("CommandExecution", item)
        elif name.startswith("mcp__"):
            server, _, tool = name[5:].partition("__")
            item = {"server": server, "tool": tool, "arguments": args}
            calls[call_id] = ("McpToolCall", item)
        else:
            calls[call_id] = (name, {"arguments": args})
    elif (
        kind in ("function_call_output", "custom_tool_call_output")
        and isinstance(call_id, str)
        and call_id in calls
    ):
        item_kind, item = calls.pop(call_id)
        output = payload.get("output")
        if item_kind == "McpToolCall":
            item.update(status="completed", result=output)
        else:
            item["aggregated_output"] = output
            if (code := legacy_exit_code(output)) is not None:
                item["exit_code"] = code
        return item_kind, {"id": call_id, **item}
    return "", {}


def legacy_exit_code(output: object) -> int | None:
    """A pre-pagination tool output reports its exit code as JSON ``metadata.exit_code`` or
    in the text header before ``Output:`` (``Exit code: N`` / ``Process exited with code N``)."""
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except ValueError:
            header = output.split("\nOutput:", 1)[0]
            match = _EXIT_HEADER.search(header)
            return int(match.group(1)) if match else None
    meta = output.get("metadata") if isinstance(output, dict) else None
    code = meta.get("exit_code") if isinstance(meta, dict) else None
    return code if type(code) is int else None


def tool_args(item: dict) -> object:
    for key in ("command", "arguments", "changes", "query"):
        if item.get(key) is not None:
            return item[key]
    return None


def item_events(
    item_type: str, item: dict, locator: str, line: int
) -> list[SessionEvent]:
    if item_type == "UserMessage":
        text = strip_codex_frames(message_text(item.get("content"))).strip()
        return [SessionEvent("user", locator, line, text=text)]
    if item_type == "AgentMessage":
        return [
            SessionEvent(
                "assistant", locator, line, text=message_text(item.get("content"))
            )
        ]
    if not is_tool_item(item_type):
        return []
    call_id = str(item.get("id") or item.get("call_id") or "")
    return [
        SessionEvent(
            "tool_call",
            locator,
            line,
            name=item_type,
            call_id=call_id,
            args=tool_args(item),
        ),
        SessionEvent(
            "tool_result",
            locator,
            line,
            name=item_type,
            call_id=call_id,
            failed=tool_failed(item),
        ),
    ]


def decode(
    row: dict,
    locator: str,
    line: int,
    *,
    paged: bool,
    calls: dict[str, tuple[str, dict]],
) -> list[SessionEvent]:
    """Session Events of one rollout record. ``paged``: the rollout has paginated history, so
    tool events and user input come from ``item_completed`` only. ``calls`` carries legacy
    ``function_call`` records until their output arrives."""
    kind = row.get("type")
    payload = raw if isinstance(raw := row.get("payload"), dict) else {}
    ptype = payload.get("type")
    if kind == "event_msg" and ptype == "item_completed" and paged:
        item = raw_item if isinstance(raw_item := payload.get("item"), dict) else {}
        return item_events(str(item.get("type") or ""), item, locator, line)
    if kind == "response_item" and not paged:
        item_type, item = legacy_item(payload, calls)
        call_id = str(payload.get("call_id") or "")
        if ptype in ("function_call", "custom_tool_call") and call_id in calls:
            name, held = calls[call_id]
            args = tool_args(held)
            return [
                SessionEvent(
                    "tool_call", locator, line, name=name, call_id=call_id, args=args
                )
            ]
        if item_type in ("UserMessage", "AgentMessage"):
            return item_events(item_type, item, locator, line)
        if item_type:
            failed = tool_failed(item)
            return [
                SessionEvent(
                    "tool_result",
                    locator,
                    line,
                    name=item_type,
                    call_id=call_id,
                    failed=failed,
                )
            ]
        return []
    if kind == "event_msg" and (
        ptype == "turn_aborted" or (ptype == "task_complete" and payload.get("error"))
    ):
        aborted = ptype == "turn_aborted"
        return [
            SessionEvent(
                "error",
                locator=locator,
                line=line,
                status=str(ptype),
                interrupted=aborted,
                failed=not aborted,
            )
        ]
    return []


def events(path: Path, rows: list[dict]) -> list[SessionEvent]:
    paged = paginated(rows)
    calls: dict[str, tuple[str, dict]] = {}
    return [
        event
        for line, row in enumerate(rows, start=1)
        for event in decode(
            row, f"{path.as_posix()}:{line}", line, paged=paged, calls=calls
        )
    ]
