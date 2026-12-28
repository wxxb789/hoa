"""Literal correction and retry observations from local native transcripts."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..history import agy_log, codex_log
from ..history.redact import (
    redact_text,
    strip_codex_frames,
    strip_omp_reminders,
)
from ..history import claude_log, omp_log
from ..history.session_events import Branches, ToolPairs, native_id, session_key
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


def _claude_steps(transcript: Transcript, rows: list[tuple[dict, str]]) -> None:
    for row, locator in rows:
        if not row:
            transcript.boundary()
            continue
        line = int(locator.rpartition(":")[2] or 0)
        for event in claude_log.decode(row, locator, line):
            if event.kind == "user":
                transcript.user(event.text, locator)
            elif event.kind == "error" and event.status == "api_error":
                attempt = row.get("retryAttempt")
                if type(attempt) is int and attempt > 0:
                    error = _error(row.get("error"))
                    transcript.assistant(event.entry_id or locator, error, locator)
            elif event.kind == "assistant" and not event.interrupted:
                error = event.args if isinstance(event.args, str) else ""
                transcript.assistant(
                    event.call_id or event.entry_id or locator, error, locator
                )
            elif event.kind == "tool_call":
                transcript.call(event.call_id, event.name, event.args)
            elif event.kind == "tool_result":
                transcript.result(event.call_id, event.failed, locator)


def _codex_steps(transcript: Transcript, rows: list[tuple[dict, str]]) -> None:
    paged = codex_log.paginated([row for row, _ in rows])
    calls: dict[str, tuple[str, dict]] = {}
    for row, locator in rows:
        if not row:
            transcript.boundary()
            continue
        payload = _mapping(row.get("payload"))
        ptype = payload.get("type") if row.get("type") == "event_msg" else None
        if ptype in ("task_started", "turn_started"):
            transcript.tool_boundary()
        elif ptype == "error" and payload.get("will_retry") is True:
            transcript.assistant(locator, _string(payload.get("message")), locator)
        line = int(locator.rpartition(":")[2] or 0)
        for event in codex_log.decode(row, locator, line, paged=paged, calls=calls):
            if event.kind == "user":
                transcript.user(event.text, locator, codex=True)
            elif event.kind == "assistant":
                transcript.observable.add("assistant_retry")
            elif event.kind in ("tool_call", "tool_result"):
                identifier = f"{event.name}:{event.call_id}" if event.call_id else ""
                if event.kind == "tool_call":
                    # Without comparable inputs a call only proves lifecycle coverage.
                    name = event.name if event.args is not None else None
                    transcript.call(identifier, name, event.args)
                else:
                    transcript.result(identifier, event.failed, locator)
        if ptype in ("task_complete", "turn_complete", "turn_aborted"):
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


def _host_key(sid: str, host: str, usage_sessions: Mapping[str, dict]) -> str:
    """The usage key for an id read from transcript metadata: the usage session with the same
    native part (a Subagent Session's ``…:agent:…`` key included), else ``host``'s key."""
    native = native_id(sid)
    return next(
        (
            key
            for key in usage_sessions
            if native_id(key) == native or native_id(key).startswith(f"{native}:agent:")
        ),
        session_key(host, native),
    )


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
        elif kind == "codex" and row.get("type") == "session_meta":
            if metadata:
                continue  # a later session_meta is the parent prefix a subagent inherits
            metadata.extend((row, _mapping(row.get("payload"))))
            if sid := codex_meta(row)["session_id"]:
                ids.add(session_key("codex", sid))
        elif kind == "claude":
            if row.get("type") == "mirror_meta":
                metadata.append(row)
            if not usage_sessions and (
                sid := _string(row.get("session_id") or row.get("sessionId"))
            ):
                ids.add(_host_key(sid, "claude", usage_sessions))
    if kind != "codex":
        for row in metadata:
            if sid := session_meta(row)["session_id"]:
                host = "claude" if kind == "claude" else omp_log.omp_host(Path(path))
                ids.add(_host_key(sid, host, usage_sessions))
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
