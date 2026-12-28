"""Literal correction and retry observations from local native transcripts."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..history import agy_log
from ..history.redact import (
    EXIT_ERR_RE,
    redact_text,
    strip_codex_frames,
    strip_omp_reminders,
    text_blocks,
)
from ..history import omp_log
from ..history.session_events import Branches, ToolPairs
from ..history.usage import codex_meta, session_meta

_CORRECTION = re.compile(
    r"\A(?:please stop\b(?!\s+by\b)|i (?:already asked|(?:already|just) told you)\b|"
    r"(?:as i (?:already )?(?:asked|said)|again)\s*[,;:]\s*(?:please\s+)?"
    r"(?:use|stop|do not|don't)\b)",
    re.IGNORECASE,
)
_CORRECTION_SUMMARY = "User message starts with an explicit correction cue."
_TOOL_SUMMARY = "Identical tool input failed again after the earlier failure returned."
_ASSISTANT_SUMMARY = "Distinct assistant attempts recorded the same explicit error."

# These lifecycle items describe conversation or state, not tool invocations.
# Treat new item kinds as tool lifecycles until their semantics are known.
_CODEX_NON_TOOL_ITEMS = frozenset(
    {
        "agentmessage",
        "contextcompaction",
        "enteredreviewmode",
        "error",
        "exitedreviewmode",
        "functioncalloutput",
        "hookprompt",
        "message",
        "plan",
        "reasoning",
        "subagentactivity",
        "todolist",
        "usermessage",
    }
)


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _blocks(value: object) -> Iterator[dict]:
    if isinstance(value, list):
        yield from (block for block in value if isinstance(block, dict))


def _user_parts(content: object, *, codex: bool) -> Iterator[str]:
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, str):
                yield block
            elif isinstance(block, dict) and isinstance(text := block.get("text"), str):
                kind = block.get("type", "text" if codex else None)
                if kind == "text" or (
                    codex and str(kind).lower() in ("text", "input_text", "output_text")
                ):
                    yield text


def _encoded(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="surrogatepass")).hexdigest()


@dataclass(slots=True)
class Transcript:
    session_id: str
    complete: bool
    incomplete: bool = False
    incomplete_detectors: set[str] = field(default_factory=set, init=False)
    observable: set[str] = field(default_factory=set)
    observations: set[tuple[str, str, str, str]] = field(default_factory=set)
    _track_tool_pairs: bool = field(default=False, kw_only=True)
    _calls: dict[str, tuple[str | None, object, int]] = field(default_factory=dict)
    _results: set[str] = field(default_factory=set)
    _failed: dict[str, tuple[int, str]] = field(default_factory=dict)
    _assistant_failures: dict[str, str] = field(default_factory=dict)
    _assistant_attempts: set[str] = field(default_factory=set)
    _sequence: int = 0

    def boundary(self) -> None:
        self.tool_boundary()
        self._assistant_failures.clear()

    def tool_boundary(self) -> None:
        if self._track_tool_pairs:
            if self._calls:
                self.incomplete_detectors.add("tool_retry")
            self._results.clear()
        self._calls.clear()
        self._failed.clear()

    def user(self, content: object, locator: str, *, codex: bool = False) -> None:
        parts = _user_parts(content, codex=codex)
        if codex:
            parts = (strip_codex_frames(part).strip() for part in parts)
        body = strip_omp_reminders("\n".join(parts)).strip()
        if body.startswith("<chat-history-summary>"):
            body = body.partition("</chat-history-summary>")[2].strip()
        if not body or body.startswith("<local-command"):
            return
        self.observable.add("correction")
        self.boundary()
        if _CORRECTION.match(body):
            normalized = " ".join(redact_text(body).casefold().split()).rstrip(".!?")
            self.observations.add(
                (
                    f"native-correction:{_digest(normalized)}",
                    "correction",
                    locator,
                    _CORRECTION_SUMMARY,
                )
            )

    def call(self, identifier: str, name: str | None, arguments: object) -> None:
        if identifier in self._calls:
            return
        if (
            not identifier
            or (name is not None and (not name or arguments is None))
            or identifier in self._results
        ):
            if self._track_tool_pairs:
                self.incomplete_detectors.add("tool_retry")
            return
        self._sequence += 1
        self._calls[identifier] = name, arguments, self._sequence

    def result(self, identifier: str, failed: bool, locator: str) -> None:
        if (call := self._calls.pop(identifier, None)) is None:
            if self._track_tool_pairs and identifier not in self._results:
                self.incomplete_detectors.add("tool_retry")
            return
        self._results.add(identifier)
        name, arguments, started = call
        if name is None:
            return  # Lifecycle coverage only: no comparable retry inputs.
        self.observable.add("tool_retry")
        self._sequence += 1
        encoded = _encoded([name, arguments])
        # Match exact inputs even when redaction would make distinct inputs look identical.
        key = _digest(encoded)
        previous = self._failed.get(key)
        if failed:
            if previous is not None and started > previous[0]:
                signal_id = f"native-tool-retry:{_digest(redact_text(encoded))}"
                self._retry(signal_id, previous[1], locator, _TOOL_SUMMARY)
            self._failed[key] = self._sequence, locator
        else:
            self._failed.pop(key, None)

    def assistant(self, attempt: str, error: str, locator: str) -> None:
        if not attempt or attempt in self._assistant_attempts:
            return
        self.observable.add("assistant_retry")
        self._assistant_attempts.add(attempt)
        if not error:
            self._assistant_failures.clear()
            return
        normalized = " ".join(error.split())
        key = _digest(normalized)
        if previous := self._assistant_failures.get(key):
            signal_id = f"native-assistant-retry:{_digest(redact_text(normalized))}"
            self._retry(signal_id, previous, locator, _ASSISTANT_SUMMARY)
        self._assistant_failures[key] = locator

    def _retry(self, signal_id: str, earlier: str, later: str, summary: str) -> None:
        for locator in (earlier, later):
            self.observations.add((signal_id, "waste", locator, summary))


def _error(value: object) -> str:
    fields = _mapping(value)
    return (
        _string(value)
        or _string(fields.get("message"))
        or _string(_mapping(fields.get("error")).get("message"))
    )


def _failed_output(output: object) -> bool:
    return bool(EXIT_ERR_RE.search(text_blocks(output)))


def _claude_steps(transcript: Transcript, rows: list[tuple[dict, str]]) -> None:
    for row, locator in rows:
        kind = row.get("type")
        if not row or kind == "result":
            transcript.boundary()
        if kind == "system" and row.get("subtype") == "api_error":
            attempt = row.get("retryAttempt")
            if type(attempt) is int and attempt > 0:
                identifier = _string(row.get("uuid")) or locator
                transcript.assistant(identifier, _error(row.get("error")), locator)
        if kind not in ("user", "assistant"):
            continue
        message = _mapping(row.get("message"))
        content = message.get("content", row.get("content"))
        if kind == "user":
            if not any(
                row.get(key)
                for key in ("isMeta", "isSynthetic", "isReplay", "isCompactSummary")
            ):
                transcript.user(content, locator)
            for block in _blocks(content):
                if block.get("type") == "tool_result":
                    transcript.result(
                        _string(block.get("tool_use_id")),
                        block.get("is_error") is True
                        or _failed_output(block.get("content")),
                        locator,
                    )
        else:
            error = _error(row.get("error")) or _string(message.get("errorMessage"))
            stop = message.get("stopReason", message.get("stop_reason"))
            if stop not in ("aborted", "length", "max_tokens"):
                identifier = (
                    _string(message.get("id"))
                    or _string(row.get("uuid"))
                    or _string(row.get("id"))
                )
                # Persisted message rows are unique attempts even when no ID is emitted.
                transcript.assistant(identifier or locator, error, locator)
            for block in _blocks(content):
                if block.get("type") == "tool_use":
                    transcript.call(
                        _string(block.get("id")),
                        _string(block.get("name")),
                        block.get("input"),
                    )


def _codex_items(rows: list[tuple[dict, str]]) -> Iterator[tuple[str, dict, str, bool]]:
    for row, locator in rows:
        kind, payload = row.get("type"), _mapping(row.get("payload"))
        if not row:
            yield "gap", row, locator, False
        elif kind in ("item.completed", "item.started") or (
            kind == "event_msg"
            and payload.get("type") in ("item_completed", "item_started")
        ):
            item = _mapping(row.get("item") or payload.get("item"))
            item_type = _string(item.get("type")).replace("_", "").casefold()
            if item_type not in _CODEX_NON_TOOL_ITEMS:
                item_type = f"tool:{item_type}"
            yield (
                item_type,
                item,
                locator,
                kind == "item.started" or payload.get("type") == "item_started",
            )
        elif kind == "event_msg" and payload.get("type") == "user_message":
            yield "legacy-user", payload, locator, False
        elif kind == "event_msg" and payload.get("type") == "agent_message":
            yield "agentmessage", payload, locator, False
        elif kind == "event_msg" and payload.get("type") in (
            "exec_command_begin",
            "exec_command_end",
        ):
            yield (
                "tool:legacy-commandexecution",
                payload,
                locator,
                payload["type"] == "exec_command_begin",
            )
        elif kind == "response_item":
            yield _string(payload.get("type")), payload, locator, False
        elif kind in ("turn.started", "turn.completed", "turn.failed"):
            yield kind, row, locator, False
        elif kind == "event_msg" and payload.get("type") in (
            "task_started",
            "turn_started",
        ):
            yield "turn.started", payload, locator, False
        elif (
            kind == "event_msg"
            and payload.get("type") == "error"
            and payload.get("will_retry") is True
        ):
            yield "turn.failed", payload, locator, False
        elif kind == "event_msg" and payload.get("type") in (
            "task_complete",
            "turn_complete",
            "turn_aborted",
        ):
            yield "turn.completed", payload, locator, False


def _codex_tool_id(item: dict) -> str:
    return _string(item.get("id")) or _string(item.get("call_id"))


def _codex_steps(transcript: Transcript, rows: list[tuple[dict, str]]) -> None:
    items = list(_codex_items(rows))
    completed_users = any(
        kind == "usermessage" and not started for kind, _, _, started in items
    )
    legacy_users = any(kind == "legacy-user" for kind, _, _, _ in items)
    command_ids = {
        identifier
        for kind, item, _, _ in items
        if kind == "tool:commandexecution" and (identifier := _codex_tool_id(item))
    }
    native_ids = command_ids | {
        identifier
        for kind, item, _, _ in items
        if kind in ("tool:legacy-commandexecution", "tool:mcptoolcall")
        and (identifier := _codex_tool_id(item))
    }
    for kind, item, locator, started in items:
        is_user = (
            (kind == "usermessage" and not started)
            or (not completed_users and kind == "legacy-user")
            or (
                not completed_users
                and not legacy_users
                and kind == "message"
                and item.get("role") == "user"
            )
        )
        if is_user:
            body = item.get("text") or item.get("message") or item.get("content")
            transcript.user(body, locator, codex=True)
        elif not started and (
            kind == "agentmessage"
            or (kind == "message" and item.get("role") == "assistant")
        ):
            # Multiple Codex record formats can encode the same response. Count
            # coverage without involving those records in explicit-failure dedupe.
            transcript.observable.add("assistant_retry")
        elif kind.startswith("tool:"):
            identifier = _codex_tool_id(item)
            if kind == "tool:legacy-commandexecution" and identifier in command_ids:
                continue  # A legacy shadow cannot complete a native item lifecycle.
            if identifier:
                identifier = f"{kind}:{identifier}"
            if kind in ("tool:commandexecution", "tool:legacy-commandexecution"):
                name, arguments = "exec", item.get("command")
                exit_code = item.get("exit_code", item.get("exitCode"))
                output = item.get("aggregated_output", item.get("aggregatedOutput"))
                failed = (type(exit_code) is int and exit_code != 0) or _failed_output(
                    output
                )
            elif kind == "tool:mcptoolcall":
                server, tool = _string(item.get("server")), _string(item.get("tool"))
                name = f"mcp:{server}/{tool}" if server and tool else ""
                arguments = item.get("arguments")
                if arguments is None:
                    arguments = {}
                result = _mapping(item.get("result"))
                failed = result.get("isError") is True or "Err" in result
            else:
                name, arguments, failed = None, None, False
            if started:
                transcript.call(identifier, name, arguments)
            else:
                # Ordered completions alone cannot distinguish a retry from parallel calls.
                failed |= name is not None and (
                    item.get("status") == "failed" or bool(item.get("error"))
                )
                transcript.result(identifier, failed, locator)
        elif kind in ("function_call", "function_call_output"):
            identifier = _string(item.get("call_id"))
            if identifier in native_ids:
                continue
            if kind == "function_call":
                arguments = item.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        arguments = None
                transcript.call(identifier, _string(item.get("name")), arguments)
            else:
                output = item.get("output")
                failed = _mapping(output).get("isError") is True or _failed_output(
                    output
                )
                transcript.result(identifier, failed, locator)
        elif kind == "turn.failed":
            if item.get("will_retry") is not True:
                transcript.tool_boundary()
            identifier = (
                _string(item.get("turn_id"))
                if item.get("will_retry") is not True
                else ""
            )
            error = _error(item.get("error")) or _string(item.get("message"))
            transcript.assistant(identifier or locator, error, locator)
        elif kind == "turn.started":
            transcript.tool_boundary()
        elif kind in ("turn.completed", "gap"):
            transcript.boundary()
    transcript.tool_boundary()
    transcript.observable.difference_update(transcript.incomplete_detectors)


def _omp_steps(transcript: Transcript, rows: list[tuple[dict, str]], path: str) -> None:
    branches = Branches()
    copied = omp_log.copied_keys(Path(path))
    for row, locator in rows:
        if not row:
            transcript.boundary()
            continue
        if omp_log.entry_key(row) in copied:
            continue  # a fork's copy of its parent's entry belongs to the parent
        line = int(locator.rpartition(":")[2] or 0)
        events = omp_log.decode(row, locator, line)
        if not events or all(event.kind == "usage" for event in events):
            branches.note(str(row.get("id") or ""), str(row.get("parentId") or ""))
            continue
        # Do not compare retries across branches of an append-only session tree.
        if "parentId" in row and branches.switched(
            events[0].entry_id, events[0].parent_id
        ):
            transcript.boundary()
        for event in events:
            if event.kind == "user":
                transcript.user(row["message"].get("content"), locator)
            elif event.kind == "assistant":
                if not event.interrupted and event.status != "length":
                    error = event.args if isinstance(event.args, str) else ""
                    transcript.assistant(event.entry_id or locator, error, locator)
            elif event.kind == "tool_call":
                transcript.call(event.call_id, event.name, event.args)
            elif event.kind == "tool_result":
                transcript.result(event.call_id, event.failed, locator)


def _agy_steps(transcript: Transcript, rows: list[tuple[dict, str]]) -> None:
    pairs = ToolPairs(agy_log.PAIRING)
    for row, locator in rows:
        line = int(locator.rpartition(":")[2] or 0)
        for event in agy_log.decode(row, locator, line):
            if event.kind == "user":
                transcript.user(event.text, locator)
            elif event.kind == "tool_call":
                pairs.add(event)
                transcript.call(event.call_id, event.name, event.args)
            elif event.kind == "tool_result":
                call, _ = pairs.add(event)
                if call is not None:
                    transcript.result(call.call_id, event.failed, locator)
            elif event.kind == "assistant":
                error = event.status if event.failed else ""
                transcript.assistant(locator, error, locator)


def observe_transcript(
    kind: str,
    rows: list[tuple[dict, str]],
    path: str,
    usage_sessions: Mapping[str, dict],
    *,
    clean: bool,
) -> Transcript | None:
    """An explicit coverage assertion on native session metadata is required for absence."""
    if not rows or kind not in ("omp/pi", "claude", "codex", "agy"):
        return None
    if kind == "agy":
        transcript = Transcript(
            next(iter(usage_sessions), path), False, incomplete=not clean
        )
        _agy_steps(transcript, rows)
        return transcript
    metadata = []
    ids = set(usage_sessions) - {path}
    for row, _ in rows:
        if kind == "omp/pi" and row.get("type") == "session":
            metadata.append(row)
        elif kind == "codex" and row.get("type") in ("session_meta", "thread.started"):
            metadata.append(row)
            if row["type"] == "session_meta":
                metadata.append(_mapping(row.get("payload")))
            if sid := codex_meta(row)["session_id"]:
                ids.add(sid)
        elif kind == "claude":
            if row.get("type") in ("mirror_meta", "result") or (
                row.get("type"),
                row.get("subtype"),
            ) == ("system", "init"):
                metadata.append(row)
            if not usage_sessions and (
                sid := _string(row.get("session_id") or row.get("sessionId"))
            ):
                ids.add(sid)
    if kind != "codex":
        for row in metadata:
            if sid := session_meta(row)["session_id"]:
                ids.add(sid)
    if len(ids) > 1:
        return None  # No single session can own this file's observations safely.
    coverage = [row["complete"] for row in metadata if "complete" in row]
    complete = clean and bool(coverage) and all(value is True for value in coverage)
    transcript = Transcript(
        next(iter(ids), path),
        complete,
        incomplete=not clean or bool(coverage and not complete),
        _track_tool_pairs=kind == "codex",
    )
    if kind == "codex":
        _codex_steps(transcript, rows)
    elif kind == "omp/pi":
        _omp_steps(transcript, rows, path)
    else:
        _claude_steps(transcript, rows)
        if transcript.complete and transcript._calls:
            transcript.complete = False
            transcript.incomplete = True
    return transcript
