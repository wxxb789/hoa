"""Scoped preferences projected from an append-only decisions journal."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat

from ..io import advisory_file_lock, atomic_write_bytes, loads_strict_json

JOURNAL_NAME = "decisions.jsonl"
_RANK = {"global": 0, "repo": 1, "path": 2, "stack": 2, "workflow": 3}
SCOPES = tuple(_RANK)
_SCOPE_CONDITIONS = {
    "global": (),
    "repo": ("repo",),
    "path": ("repo", "path", "stack"),
    "stack": ("repo", "path", "stack"),
    "workflow": ("repo", "path", "stack", "workflow"),
}
_CHOICES = {
    "adopt": ({"proposed", "deferred"}, "active"),
    "reject": ({"proposed", "deferred", "active"}, "rejected"),
    "defer": ({"proposed"}, "deferred"),
    "revoke": ({"active"}, "revoked"),
}
_FEEDBACK = {
    "propose": "deferred",
    "adopt": "accepted",
    "reject": "rejected",
    "defer": "deferred",
    "revoke": "rolled_back",
    "rollback": "rolled_back",
    "prune": "done",
}
_FEEDBACK_DECISIONS = frozenset(_FEEDBACK.values())
_EXPIRABLE = {"proposed", "deferred", "active"}
_Path = PurePosixPath | PureWindowsPath
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty text")
    return value


def _path(value: str) -> _Path:
    value = value.replace("\\", "/")
    path = (
        PureWindowsPath(value) if _DRIVE_PREFIX.match(value) else PurePosixPath(value)
    )
    if ".." in path.parts:
        raise ValueError("path must not contain '..' components")
    return path


def _contains(parent: _Path, child: _Path) -> bool:
    if type(parent) is not type(child) or parent.anchor != child.anchor:
        return False
    parent_parts = parent.parts
    if parent.drive and not parent.root and len(parent_parts) == 1:
        return parent_parts == child.parts
    return parent_parts == child.parts[: len(parent_parts)]


@dataclass(frozen=True)
class Context:
    repo: str | None = None
    path: _Path | None = None
    stack: str | None = None
    workflow: str | None = None

    @classmethod
    def parse(
        cls,
        *,
        repo: str | None,
        path: str | None,
        stack: str | None,
        workflow: str | None,
    ) -> "Context":
        return cls(
            repo=_text(repo, "repo") if repo is not None else None,
            path=_path(_text(path, "path")) if path is not None else None,
            stack=_text(stack, "stack") if stack is not None else None,
            workflow=_text(workflow, "workflow") if workflow is not None else None,
        )

    def labels(self) -> dict[str, str | None]:
        path = None
        if self.path is not None:
            path = self.path.as_posix()
            if isinstance(self.path, PurePosixPath) and _DRIVE_PREFIX.match(path):
                # Keep the normalized path from being parsed as Windows on replay.
                path = f"./{path}"
        return {
            "repo": self.repo,
            "path": path,
            "stack": self.stack,
            "workflow": self.workflow,
        }

    def matches(self, query: "Context") -> bool:
        return all(
            own is None or own == other
            for own, other in (
                (self.repo, query.repo),
                (self.stack, query.stack),
                (self.workflow, query.workflow),
            )
        ) and (
            self.path is None
            or (query.path is not None and _contains(self.path, query.path))
        )

    def overlaps(self, other: "Context") -> bool:
        return all(
            left is None or right is None or left == right
            for left, right in (
                (self.repo, other.repo),
                (self.stack, other.stack),
                (self.workflow, other.workflow),
            )
        ) and (
            self.path is None
            or other.path is None
            or _contains(self.path, other.path)
            or _contains(other.path, self.path)
        )


def _instant(value: str) -> datetime:
    try:
        when = datetime.fromisoformat(value)
        return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("datetime exceeds the supported UTC date range") from exc


def _expiry(now: datetime, ttl: str | None, expires_at: str | None) -> datetime | None:
    if expires_at is not None:
        if ttl is not None:
            raise ValueError("specify either ttl or expires-at")
        return _instant(expires_at)
    if ttl is None:
        return None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([smhdw]?)", ttl)
    if not match:
        raise ValueError("ttl must be non-negative seconds or a duration such as 30d")
    amount, unit = match.groups()
    seconds = (
        float(amount)
        * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    )
    try:
        return now + timedelta(seconds=seconds)
    except OverflowError as exc:
        raise ValueError("ttl exceeds the supported date range") from exc


@dataclass(frozen=True)
class Preference:
    id: str
    key: str
    value: str
    scope: str
    context: Context
    evidence: tuple[str, ...]
    confidence: float | None
    created_at: datetime
    expires_at: datetime | None

    def __post_init__(self) -> None:
        if _text(self.id, "id").strip() != self.id:
            raise ValueError("id must not start or end with whitespace")
        _text(self.key, "key")
        _text(self.value, "value")
        if not self.evidence:
            raise ValueError("at least one evidence reference is required")
        for ref in self.evidence:
            _text(ref, "evidence")
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        if self.scope not in _RANK:
            raise ValueError(f"unknown scope: {self.scope}")
        labels = self.context.labels()
        if self.scope != "global" and labels[self.scope] is None:
            raise ValueError(f"{self.scope} scope requires --{self.scope}")
        for name, value in labels.items():
            if value is not None and name not in _SCOPE_CONDITIONS[self.scope]:
                raise ValueError(f"{self.scope} scope cannot use --{name}")

    @classmethod
    def from_record(cls, id: str, record: dict, when: datetime) -> "Preference":
        expiry, evidence = record["expires_at"], record["evidence"]
        if not isinstance(evidence, list):
            raise ValueError("evidence must be a list of references")
        return cls(
            id,
            record["key"],
            record["value"],
            record["scope"],
            Context.parse(
                **{name: record[name] for name in ("repo", "path", "stack", "workflow")}
            ),
            tuple(evidence),
            record["confidence"],
            when,
            _instant(expiry) if expiry is not None else None,
        )

    def record(self) -> dict:
        return {
            "key": self.key,
            "value": self.value,
            "scope": self.scope,
            **self.context.labels(),
            "evidence": list(self.evidence),
            "confidence": self.confidence,
            "expires_at": self.expires_at.isoformat()
            if self.expires_at is not None
            else None,
        }


@dataclass
class _State:
    preference: Preference
    choices: list[str] = field(default_factory=list)
    pruned: bool = False

    @property
    def status(self) -> str:
        if self.pruned:
            return "pruned"
        return _CHOICES[self.choices[-1]][1] if self.choices else "proposed"

    def status_at(self, now: datetime) -> str:
        status = self.status
        if status in _EXPIRABLE and self.is_expired(now):
            return "expired"
        return status

    def is_expired(self, now: datetime) -> bool:
        expiry = self.preference.expires_at
        return expiry is not None and expiry <= now

    def next_status(self, action: str, when: datetime) -> str:
        status = self.status
        if action == "prune" and self.status_at(when) == "expired":
            return "pruned"
        if action == "rollback" and self.choices and not self.pruned:
            target = (
                _CHOICES[self.choices[-2]][1] if len(self.choices) > 1 else "proposed"
            )
        elif action in _CHOICES and status in _CHOICES[action][0]:
            target = _CHOICES[action][1]
        else:
            raise ValueError(
                f"cannot {action} {self.preference.id!r} from {self.status_at(when)}"
            )
        if target == "active" and self.is_expired(when):
            raise ValueError(
                f"cannot activate expired preference {self.preference.id!r}"
            )
        return target

    def apply(self, action: str) -> None:
        if action == "prune":
            self.pruned = True
        elif action == "rollback":
            self.choices.pop()
        else:
            self.choices.append(action)

    def record(self, status: str) -> dict:
        return {
            "id": self.preference.id,
            **self.preference.record(),
            "status": status,
            "created_at": self.preference.created_at.isoformat(),
            "last_seen_at": self.preference.created_at.isoformat(),
        }


def _conflict(left: _State, right: _State, left_status: str = "active") -> dict | None:
    a, b = left.preference, right.preference
    if a.key != b.key or a.value == b.value or not a.context.overlaps(b.context):
        return None
    left_rank, right_rank = _RANK[a.scope], _RANK[b.scope]
    winner = (
        None if left_rank == right_rank else a.id if left_rank > right_rank else b.id
    )
    return {
        "key": a.key,
        "kind": "contradiction" if winner is None else "override",
        "preferences": [left.record(left_status), right.record("active")],
        "winner": winner,
    }


def _conflicts(states: list[_State]) -> list[dict]:
    by_key: dict[str, list[_State]] = {}
    conflicts = []
    for state in states:
        peers = by_key.setdefault(state.preference.key, [])
        for peer in peers:
            if conflict := _conflict(peer, state):
                conflicts.append(conflict)
        peers.append(state)
    return conflicts


def _effective(active: Iterable[Preference]) -> dict[str, Preference]:
    by_key: dict[str, dict[int, Preference]] = defaultdict(dict)
    blocked: set[str] = set()
    for preference in active:
        if preference.key in blocked:
            continue
        by_rank = by_key[preference.key]
        rank = _RANK[preference.scope]
        peer = by_rank.get(rank)
        # All these states match the same request, so their selectors overlap.
        if peer is not None and peer.value != preference.value:
            blocked.add(preference.key)
            del by_key[preference.key]
        elif peer is None or preference.id < peer.id:
            by_rank[rank] = preference
    return {key: by_rank[max(by_rank)] for key, by_rank in by_key.items()}


def effective_preferences(
    active: Iterable[Preference], context: Context
) -> Iterable[Preference]:
    """Resolve active preferences for one request, withholding contradictory keys."""
    return _effective(pref for pref in active if pref.context.matches(context)).values()


def _activation_conflicts(
    state: _State, peers: dict[str, _State], now: datetime, status: str
) -> list[dict]:
    return [
        conflict
        for id, other in peers.items()
        if id != state.preference.id and other.status_at(now) == "active"
        if (conflict := _conflict(state, other, status)) is not None
    ]


def _check_store_directory(store: Path) -> None:
    if not stat.S_ISDIR(os.lstat(store).st_mode):
        raise ValueError(
            f"Learn store must be a real directory, not a symlink: {store}"
        )


@contextmanager
def _writer_lock(store: Path) -> Iterator[None]:
    store.mkdir(parents=True, exist_ok=True)
    _check_store_directory(store)
    lock = store / ".learn.lock"
    try:
        mode = os.lstat(lock).st_mode
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(mode):
            raise ValueError(f"Learn store lock must be a regular file: {lock}")
    with advisory_file_lock(
        lock,
        on_lock_error=lambda exc: ValueError(
            f"cannot lock preference store {store}: {exc}"
        ),
    ):
        yield


def _event(preference: Preference, action: str, when: datetime, reason: str) -> dict:
    evidence = json.dumps(
        preference.evidence, separators=(",", ":"), ensure_ascii=False
    )
    event = {
        "id": preference.id,
        "decision": _FEEDBACK[action],
        "reason": _text(reason, "reason"),
        "date": when.date().isoformat(),
        "evidence_hash": hashlib.sha256(evidence.encode()).hexdigest(),
        "learn": {"action": action, "at": when.isoformat()},
    }
    if action == "propose":
        event["learn"]["preference"] = preference.record()
    return event


def _validate_feedback(event: dict) -> None:
    for name in ("id", "decision", "reason", "date", "evidence_hash"):
        _text(event.get(name), f"feedback record {name}")
    if event["decision"] not in _FEEDBACK_DECISIONS:
        raise ValueError(f"invalid feedback decision: {event['decision']!r}")
    try:
        date.fromisoformat(event["date"].strip())
    except ValueError as exc:
        raise ValueError(f"invalid feedback date: {event['date']!r}") from exc


class LearnStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.journal = path / JOURNAL_NAME

    def _read(self, *, required: bool = False) -> tuple[bytes, dict[str, _State]]:
        try:
            _check_store_directory(self.path)
            if not stat.S_ISREG(os.lstat(self.journal).st_mode):
                raise ValueError(
                    f"Learn journal must be a regular file, not a symlink or special file: {self.journal}"
                )
            data = self.journal.read_bytes()
        except OSError as exc:
            if required:
                raise ValueError(
                    f"cannot read Learn journal {self.journal}: {exc}"
                ) from exc
            if isinstance(exc, FileNotFoundError):
                return b"", {}
            raise
        decode = loads_strict_json if required else json.loads
        states: dict[str, _State] = {}
        for line_num, line in enumerate(data.split(b"\n"), 1):
            if not line.strip():
                continue
            try:
                event = decode(line.decode("utf-8"))
                if not isinstance(event, dict):
                    raise ValueError("expected a JSON object")
                if "preferences" in event or "incidents" in event:
                    raise ValueError(
                        "Learn journal records cannot contain legacy preferences or incidents arrays"
                    )
                is_learn = "learn" in event
                if required or not is_learn:
                    _validate_feedback(event)
                if not is_learn:
                    continue
                learn = event["learn"]
                action, when = learn["action"], _instant(learn["at"])
                if required and event["decision"] != _FEEDBACK[action]:
                    raise ValueError(
                        f"feedback decision {event['decision']!r} does not match Learn action {action!r}"
                    )
                id = event["id"]
                if action == "propose":
                    if id in states:
                        raise ValueError(f"duplicate preference ID {id!r}")
                    states[id] = _State(
                        Preference.from_record(id, learn["preference"], when)
                    )
                else:
                    state = states[id]
                    state.next_status(action, when)
                    state.apply(action)
            except (
                KeyError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
            ) as exc:
                raise ValueError(f"{self.journal}:{line_num}: {exc}") from exc
        return data, states

    def _append(self, data: bytes, events: list[dict]) -> None:
        if not events:
            return
        separator = b"\n" if data and not data.endswith(b"\n") else b""
        tail = "".join(
            json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n"
            for event in events
        )
        # A writer lock covers replay through replacement; readers see one complete journal.
        atomic_write_bytes(self.journal, b"".join((data, separator, tail.encode())))

    def propose(
        self,
        *,
        id: str,
        key: str,
        value: str,
        scope: str,
        context: Context,
        evidence: list[str],
        confidence: float | None,
        ttl: str | None,
        expires_at: str | None,
    ) -> dict:
        with _writer_lock(self.path):
            data, states = self._read()
            if id in states:
                raise ValueError(f"preference ID already exists: {id!r}")
            now = datetime.now(UTC)
            preference = Preference(
                id,
                key,
                value,
                scope,
                context,
                tuple(evidence),
                confidence,
                now,
                _expiry(now, ttl, expires_at),
            )
            self._append(
                data,
                [
                    _event(
                        preference,
                        "propose",
                        now,
                        "Record scoped preference for review",
                    )
                ],
            )
        state = _State(preference)
        status = state.status_at(now)
        return {
            "preference": state.record(status),
            "conflicts": _activation_conflicts(state, states, now, status)
            if status == "proposed"
            else [],
        }

    def decide(self, id: str, action: str, reason: str) -> dict:
        with _writer_lock(self.path):
            data, states = self._read()
            now = datetime.now(UTC)
            if id not in states:
                raise ValueError(f"unknown preference: {id!r}")
            state = states[id]
            next_status = state.next_status(action, now)
            conflicts = []
            if next_status == "active":
                conflicts = _activation_conflicts(state, states, now, "active")
                if any(conflict["kind"] == "contradiction" for conflict in conflicts):
                    status = state.status_at(now)
                    for conflict in conflicts:
                        conflict["preferences"][0]["status"] = status
                    return {"preference": state.record(status), "conflicts": conflicts}
            self._append(data, [_event(state.preference, action, now, reason)])
            state.apply(action)
        return {
            "preference": state.record(state.status_at(now)),
            "conflicts": conflicts,
        }

    def list(self) -> dict:
        _, states = self._read()
        now = datetime.now(UTC)
        positions = [(state, state.status_at(now)) for state in states.values()]
        return {
            "preferences": [state.record(status) for state, status in positions],
            "conflicts": _conflicts(
                [state for state, status in positions if status == "active"]
            ),
        }

    def active_preferences(self) -> list[Preference]:
        """Project an existing Learn journal for a read-only consumer."""
        _, states = self._read(required=True)
        if not states:
            raise ValueError(f"Learn journal {self.journal} contains no Learn events")
        now = datetime.now(UTC)
        return [
            state.preference
            for state in states.values()
            if state.status_at(now) == "active"
        ]

    def resolve(self, context: Context, key: str | None) -> dict:
        _, states = self._read()
        now = datetime.now(UTC)
        expired = []
        active = []
        for state in states.values():
            preference = state.preference
            if (
                key is not None and preference.key != key
            ) or not preference.context.matches(context):
                continue
            match state.status_at(now):
                case "active":
                    active.append(state)
                case "expired":
                    expired.append(state.record("expired"))
        return {
            "effective": {
                key: states[pref.id].record("active")
                for key, pref in _effective(
                    state.preference for state in active
                ).items()
            },
            "conflicts": _conflicts(active),
            "expired": expired,
        }

    def prune(self, reason: str) -> dict:
        with _writer_lock(self.path):
            data, states = self._read()
            now = datetime.now(UTC)
            expired = [
                state for state in states.values() if state.status_at(now) == "expired"
            ]
            self._append(
                data,
                [_event(state.preference, "prune", now, reason) for state in expired],
            )
        return {"pruned": [state.record("pruned") for state in expired]}
