"""Session Events: normalized facts read from one record of a Session Log Format.

A decoder turns each record into events with a ``file:line`` locator. Consumers (mining,
usage, Mirror profile) aggregate the events themselves; the only shared aggregations are
tool call/result pairing and the per-session fact counts below.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

EventKind = Literal["user", "assistant", "tool_call", "tool_result", "error", "usage"]


@dataclass(frozen=True, slots=True)
class SessionEvent:
    kind: EventKind
    locator: str
    line: int
    text: str = ""
    parts: tuple[
        str, ...
    ] = ()  # separate text blocks of one record, when it has several
    name: str = ""
    args: object = None
    call_id: str = ""
    failed: bool = False
    interrupted: bool = False
    status: str = ""
    provider: str = ""
    model: str = ""
    tokens: dict | None = None
    entry_id: str = ""
    parent_id: str = ""
    timestamp: str = ""


class ToolPairs:
    """Pair each tool result with its call: by ``call_id``, or by record order when the
    format has no call id. Feed every event; a result returns ``(call or None, result)``."""

    def __init__(self, by: Literal["order", "id"]) -> None:
        self.by = by
        self._queue: deque[SessionEvent] = deque()
        self._ids: dict[str, SessionEvent] = {}

    def add(
        self, event: SessionEvent
    ) -> tuple[SessionEvent | None, SessionEvent] | None:
        if event.kind == "tool_call":
            if self.by == "id":
                self._ids[event.call_id] = event
            else:
                self._queue.append(event)
        elif event.kind == "tool_result":
            if self.by == "id":
                return self._ids.pop(event.call_id, None), event
            return (self._queue.popleft() if self._queue else None), event
        return None


def session_facts(events: Iterable[SessionEvent]) -> dict[str, int]:
    """User turns, tool calls, and tool errors: the facts every consumer must agree on."""
    facts = {"user_turns": 0, "tool_calls": 0, "tool_errors": 0}
    for event in events:
        if event.kind == "user" and event.text.strip():
            facts["user_turns"] += 1
        elif event.kind == "tool_call":
            facts["tool_calls"] += 1
        elif event.kind == "tool_result" and event.failed:
            facts["tool_errors"] += 1
    return facts


class Branches:
    """Detect a branch switch in a ``parentId`` tree: a conversation entry whose nearest
    conversation ancestor is not the previous conversation entry. Interleaved bookkeeping
    entries (usage journals, custom records) do not count as a branch."""

    def __init__(self) -> None:
        self._parents: dict[str, str] = {}
        self._conversation: set[str] = set()
        self._last = ""

    def note(self, entry_id: str, parent_id: str) -> None:
        if entry_id:
            self._parents.setdefault(entry_id, parent_id)

    def switched(self, entry_id: str, parent_id: str) -> bool:
        self.note(entry_id, parent_id)
        ancestor, seen = parent_id, set()
        while ancestor and ancestor not in self._conversation and ancestor not in seen:
            seen.add(ancestor)
            ancestor = self._parents.get(ancestor, "")
        switched = (
            bool(self._last) and ancestor != self._last and entry_id != self._last
        )
        if entry_id:
            self._conversation.add(entry_id)
            self._last = entry_id
        return switched


HOSTS = frozenset({"claude", "codex", "omp", "pi", "agy"})


def session_key(host: str, native: str, agent: str | None = None) -> str:
    """The one **Session** identity every consumer uses: ``{host}:{native_session_id}``, and
    ``…:agent:{agentId}`` for a **Subagent Session** that shares its parent's native id. A key
    that already carries ``{host}:`` is returned unchanged."""
    key = native if native.startswith(f"{host}:") else f"{host}:{native}"
    return f"{key}:agent:{agent}" if agent else key


def native_id(key: str) -> str:
    """The native part of a key from :func:`session_key` (everything after ``{host}:``); a
    string without a host prefix is already native."""
    host, sep, native = key.partition(":")
    return native if sep and host in HOSTS else key
