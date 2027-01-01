"""The only writer of the GDD v2 factory state: the event log, its lock and the `state.json` cache.

Each repository has one directory (`factory_dir`):

- `events.ndjson`: every accepted event, one JSON object per line, its `seq` the line number. A
  line is committed once its newline is written. Bytes after the last newline are a write that a
  crash cut short: they are ignored and reported, and the next append overwrites them. Any other
  line that does not read back, or that the kernel cannot take, is refused by line number and key.
- `state.json`: the projection of the log. It is only a cache, which `open` rewrites from the log.
- `writer.lock`: locked while a store is open. The OS releases the lock when its holder dies, so it
  never goes stale. Byte 0 is the locked byte and the holder's pid follows it.
"""

from __future__ import annotations

import json
import os
import reprlib
import sys
import time
from collections.abc import Iterator
from dataclasses import MISSING, dataclass, fields, is_dataclass, replace
from functools import cache
from io import FileIO
from pathlib import Path
from types import NoneType
from typing import (
    TYPE_CHECKING,
    Literal,
    Self,
    TypeAliasType,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

import gdd_process
from gdd_kernel import reduce, replay
from gdd_kernel_types import (
    DEFAULT_POLICY,
    Effect,
    Event,
    FactoryState,
    KernelError,
    Mode,
    Policy,
)
from gdd_plan import state_file
from repo_identity import StrPath, repo_common_root, repo_state_key

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

type _Record = type[DataclassInstance]

LOG_NAME = "events.ndjson"
STATE_NAME = "state.json"
LOCK_NAME = "writer.lock"
# Windows refuses to replace a file that a reader holds open, so the cache write is retried.
REPLACE_ATTEMPTS = 10
REPLACE_WAIT_S = 0.05

_hints = cache(get_type_hints)


class StoreError(Exception):
    """The store refused: `line` and `key` locate bad data, `holder` is the other writer's pid."""

    def __init__(
        self, message: str, *, key: str = "", line: int | None = None, holder: int | None = None
    ) -> None:
        super().__init__(message)
        self.key, self.line, self.holder = key, line, holder


def factory_dir(repo: StrPath) -> Path:
    """`<ledger directory>/<repo key>`, shared by every worktree of the repository.

    By default `${XDG_STATE_HOME:-~/.local/state}/hoa/gdd/<repo key>`; `GDD_STATE_FILE` moves it
    with the ledger.
    """
    root = Path(state_file()).expanduser().resolve().parent
    return root / repo_state_key(repo_common_root(repo))


def dump_event(event: Event) -> bytes:
    """One log line, newline included."""
    return (json.dumps(_encode(event)) + "\n").encode("ascii")


def load_event(line: bytes) -> Event:
    return cast("Event", _load(Event, line))


def load_state(data: bytes) -> FactoryState:
    """The bytes of `state.json`, for a reader that does not hold the writer lock."""
    return cast("FactoryState", _load(FactoryState, data))


@dataclass(eq=False)
class FactoryStore:
    """The open store of one repository; it holds the writer lock until `close`.

    `state` is the projection of the log, and `torn_line` numbers the cut-short last line that
    `open` ignored, if there was one.
    """

    directory: Path
    state: FactoryState
    torn_line: int | None
    _lock: FileIO
    _size: int  # bytes of the log's committed lines
    _policy: Policy
    _mode: Mode

    @classmethod
    def open(cls, repo: StrPath, *, policy: Policy = DEFAULT_POLICY, mode: Mode = "auto") -> Self:
        """Take the writer lock and rebuild the state from the log with `gdd_kernel.replay`.

        `policy` must be the one the log was written under. `mode` may differ: it only decides what
        is parked.
        """
        directory = factory_dir(repo)
        directory.mkdir(parents=True, exist_ok=True)
        lock = _lock(directory / LOCK_NAME)
        try:
            log = directory / LOG_NAME
            state, size, torn_line = _read_log(log, policy, mode)
            if torn_line:
                print(f"gdd: warning: {log}:{torn_line}: ignored a cut-short line", file=sys.stderr)
            store = cls(directory, state, torn_line, lock, size, policy, mode)
            store._write_cache()
        except BaseException:
            lock.close()
            raise
        return store

    @property
    def pending(self) -> tuple[Effect, ...]:
        """Every effect that no event has answered, parked ones too, in the order to run them.

        After a restart one may already have run, so reconcile it with the world first. Run only
        what is `released`.
        """
        current = self.state.goal(self.state.current or "")
        return current.pending if current else ()

    @property
    def released(self) -> tuple[Effect, ...]:
        """The `pending` effects that may run: none when parked, and one at a time in `manual`."""
        current = self.state.goal(self.state.current or "")
        if current is None or current.parked:
            return ()
        return current.pending[:1] if self._mode == "manual" else current.pending

    def append(self, event: Event) -> tuple[FactoryState, tuple[Effect, ...]]:
        """Log `event` under the next `seq` (the caller's is ignored); the new state and effects.

        The line is read back and reduced before it is written, so an event that would not replay
        raises `StoreError` or `KernelError` and never reaches the log. The line is fsynced before
        `state.json` changes.
        """
        if self._lock.closed:
            raise StoreError(f"{self.directory}: the store is closed")
        line = dump_event(replace(event, seq=self.state.last_seq + 1))
        state, effects = reduce(self.state, load_event(line), self._policy, self._mode)
        with (self.directory / LOG_NAME).open("ab") as log:
            log.truncate(self._size)  # a torn or failed write must not run into this line
            log.write(line)
            log.flush()
            os.fsync(log.fileno())
        self._size += len(line)
        self.state = state
        self._write_cache()
        return state, effects

    def close(self) -> None:
        self._lock.close()  # releases the OS lock

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _write_cache(self) -> None:
        """Replace `state.json`. A failure is only reported, because the log already holds all."""
        path = self.directory / STATE_NAME
        temp = path.with_name(f"{STATE_NAME}.tmp")  # only the lock holder writes it
        data = (json.dumps(_encode(self.state), indent=2) + "\n").encode("ascii")
        error: OSError | None = None
        for _ in range(REPLACE_ATTEMPTS):
            try:
                temp.write_bytes(data)
                os.replace(temp, path)
                return
            except OSError as exc:
                error = exc
                time.sleep(REPLACE_WAIT_S)
        print(
            f"gdd: warning: {path} not updated ({error}); the next open rebuilds it",
            file=sys.stderr,
        )


def _lock(path: Path) -> FileIO:
    """The locked lock file, or a `StoreError` naming the pid that holds it."""
    handle = FileIO(path, "a+")
    try:
        if not gdd_process.try_file_lock(handle):
            handle.seek(1)  # Windows refuses to read the locked byte 0
            try:
                holder = int(handle.read())
            except (OSError, ValueError):  # the holder has not written its pid yet
                holder = None
            raise StoreError(
                f"{path}: another writer (pid {holder or 'unknown'}) holds the factory state",
                holder=holder,
            )
        handle.truncate(1)
        handle.write(str(os.getpid()).encode("ascii"))
    except BaseException:
        handle.close()
        raise
    return handle


def _read_log(path: Path, policy: Policy, mode: Mode) -> tuple[FactoryState, int, int | None]:
    """The state the log projects, the size of its committed lines and a torn line's number."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        data = b""
    size = data.rfind(b"\n") + 1
    lines = data[:size].split(b"\n")[:-1]
    number = 0

    def events() -> Iterator[Event]:
        nonlocal number
        for number, line in enumerate(lines, 1):
            event = load_event(line)
            if event.seq != number:
                raise StoreError(f"seq: expected {number}, got {event.seq}", key="seq")
            yield event

    try:
        state = replay(events(), policy, mode)
    except (StoreError, KernelError) as exc:
        key = exc.key if isinstance(exc, StoreError) else ""
        raise StoreError(f"{path}:{number}: {exc}", key=key, line=number) from exc
    return state, size, None if size == len(data) else len(lines) + 1


# The codec: the kernel's dataclasses and their type hints are the schema.


def _encode(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        kind = getattr(value, "kind", None)  # a class constant, or `Step`'s field
        named = {spec.name: _encode(getattr(value, spec.name)) for spec in fields(value)}
        return {"kind": kind, **named} if kind else named
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, tuple | list):
        return [_encode(item) for item in value]
    return value


def _load(hint: object, data: bytes) -> object:
    try:
        decoded = json.loads(data)
    except (ValueError, RecursionError) as exc:  # the latter: nested too deep
        raise StoreError(f"not JSON: {exc}") from exc
    return _parse(hint, decoded, "")


def _members(hint: object) -> list[object]:
    """The alternatives of a union, with `type` aliases expanded."""
    if isinstance(hint, TypeAliasType):
        return _members(hint.__value__)
    if get_origin(hint) is Union:
        return [member for part in get_args(hint) for member in _members(part)]
    return [hint]


def _bad(key: str, value: object, wanted: object) -> StoreError:
    name = wanted.__name__ if isinstance(wanted, type) else wanted
    return StoreError(f"{key or 'record'}: expected {name}, got {reprlib.repr(value)}", key=key)


def _parse(hint: object, value: object, key: str) -> object:
    """A decoded JSON `value` as `hint`; `key` is its path in the record."""
    options = _members(hint)
    if value is None and NoneType in options:
        return None
    options = [option for option in options if option is not NoneType]
    records = [option for option in options if isinstance(option, type) and is_dataclass(option)]
    if records:
        return _record(records, value, key)
    if len(options) > 1:  # a union of scalars, such as `int | Literal["required"]`
        for option in options:
            try:
                return _parse(option, value, key)
            except StoreError:
                pass
        raise _bad(key, value, hint)
    wanted = options[0]
    origin, args = get_origin(wanted), get_args(wanted)
    if origin is Literal:
        if isinstance(value, str) and value in args:
            return value
        wanted = f"one of {list(args)}"
    elif origin is tuple or origin is frozenset:
        if isinstance(value, list):
            variadic = origin is frozenset or args[-1] is Ellipsis
            items = args[:1] * len(value) if variadic else args
            if len(items) == len(value):
                return origin(
                    _parse(item, each, f"{key}[{index}]")
                    for index, (item, each) in enumerate(zip(items, value, strict=True))
                )
    elif wanted is float:
        # The bound refuses NaN, the infinities and integers too large for a float.
        if type(value) in (int, float) and abs(cast("float", value)) <= sys.float_info.max:
            return float(cast("float", value))
    elif type(value) is wanted:  # str, int or bool, exactly: `true` is not an int
        return value
    raise _bad(key, value, wanted)


def _kinds(cls: _Record) -> tuple[str, ...]:
    """The `kind` values that select `cls`: its class constant, or those of its `kind` field."""
    if any(spec.name == "kind" for spec in fields(cls)):
        return get_args(_members(_hints(cls)["kind"])[0])
    constant = getattr(cls, "kind", None)
    return (constant,) if constant else ()


def _record(classes: list[_Record], value: object, key: str) -> object:
    """A JSON object as one of `classes`, chosen by `kind` where they have one.

    A field with a default may be absent; an unknown key is refused.
    """
    if not isinstance(value, dict):
        raise _bad(key, value, "an object")
    prefix = f"{key}." if key else ""
    by_kind = {kind: cls for cls in classes for kind in _kinds(cls)}
    cls = classes[0]
    if by_kind:
        kind = value.get("kind")
        if not isinstance(kind, str) or kind not in by_kind:
            raise _bad(f"{prefix}kind", kind, f"one of {sorted(by_kind)}")
        cls = by_kind[kind]
    specs = {spec.name: spec for spec in fields(cls)}
    unknown = sorted(value.keys() - specs.keys() - ({"kind"} if by_kind else set()))
    if unknown:
        raise StoreError(f"{prefix}{unknown[0]}: unknown key", key=f"{prefix}{unknown[0]}")
    given = {}
    for name, spec in specs.items():
        if name in value:
            given[name] = _parse(_hints(cls)[name], value[name], f"{prefix}{name}")
        elif spec.default is MISSING and spec.default_factory is MISSING:
            raise StoreError(f"{prefix}{name}: missing", key=f"{prefix}{name}")
    return cls(**given)
