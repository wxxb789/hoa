"""The only writer of the GDD v2 factory state: the event log, its lock and the `state.json` cache.

Each repository has one directory (`factory_dir`):

- `events.ndjson`: every accepted event, one JSON object per line, its `seq` the line number. The
  first line, and each line where the `Policy` changes, records it under `policy`, so every event
  replays under the policy that accepted it. A line is committed once its newline is written.
  Bytes after the last newline are a write that a crash cut short: they are ignored and reported,
  and the next append overwrites them. Any other line that does not read back, or that the kernel
  cannot take, is refused by line number and key.
- `state.json`: the projection of the log. It is only a cache, which `open` rewrites from the log.
  It is written after the log is fsynced, so one that is ahead of the log means that committed
  lines are gone, and `open` refuses it.
- `writer.lock`: locked while a store is open. The OS releases the lock when its holder dies, so it
  never goes stale. Byte 0 is the locked byte and the holder's pid follows it.

One store writes at a time. Windows keeps `writer.lock` in place while a store holds it. POSIX lets
it be removed, and a second store can then open. So there `open` and `append` refuse a store whose
locked file is no longer the one at that path, and the log is locked while `open` reads it and while
`append` checks and writes it. A store that takes over therefore reads every line of the one it
displaces, which appends nothing after that.

Limit: a displaced store finds out only at its next `append`, so effects that it released before may
still run beside the new store's.
"""

from __future__ import annotations

import json
import os
import reprlib
import sys
import time
from collections.abc import Mapping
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
    """The store refused: `line` and `key` locate bad data, or `key` names the file at fault.

    `holder` is the other writer's pid, where a lock file records one.
    """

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


def dump_line(event: Event, policy: Policy | None = None) -> bytes:
    """One log line, newline included; `policy` is one that takes effect with this event."""
    record = cast("dict[str, object]", _encode(event))
    if policy is not None:
        record["policy"] = _encode(policy)
    return (json.dumps(record) + "\n").encode("ascii")


def load_line(line: bytes) -> tuple[Event, Policy | None]:
    """The event of a log line, and its `Policy` if the line records one."""
    record = _decode(line)
    policy: Policy | None = None
    if isinstance(record, dict) and "policy" in record:
        try:
            policy = cast("Policy", _parse(Policy, record.pop("policy"), "policy"))
        except ValueError as exc:  # `Policy` refuses an unsafe recovery row itself
            raise StoreError(f"policy.{exc}", key="policy") from exc
    return cast("Event", _parse(Event, record, "")), policy


def load_state(data: bytes) -> FactoryState:
    """The bytes of `state.json`, for a reader that does not hold the writer lock."""
    return cast("FactoryState", _parse(FactoryState, _decode(data), ""))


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
    _policy: Policy  # governs the events appended from now on
    _mode: Mode
    _logged: Policy | None  # in force at the end of the log; None while it is empty

    @classmethod
    def open(cls, repo: StrPath, *, policy: Policy | None = None, mode: Mode = "auto") -> Self:
        """Take the writer lock and rebuild the state from the log with `gdd_kernel.replay`.

        The log's events replay under the policies it records. `policy` governs the ones this store
        appends; without it, the log's last one stays in force (`DEFAULT_POLICY` in an empty log).
        `mode` only decides what is parked. A log that ends before `state.json` is refused.
        """
        directory = factory_dir(repo)
        directory.mkdir(parents=True, exist_ok=True)
        lock = _lock(directory / LOCK_NAME)
        try:
            log, state_path = directory / LOG_NAME, directory / STATE_NAME
            state, logged, size, torn_line = _read_log(log, mode)
            # `append` fsyncs a line before the cache counts it, so a cache that is ahead means
            # lines are gone, and going on from the rest would run again what already ran.
            if (cached := _cached_seq(state_path)) > state.last_seq:
                raise StoreError(
                    f"{log}: ends at seq {state.last_seq}, but {state_path} records {cached}: "
                    "committed events are missing. Restore the log, or delete the state file to "
                    "accept the loss",
                    key="last_seq",
                )
            if torn_line:
                print(f"gdd: warning: {log}:{torn_line}: ignored a cut-short line", file=sys.stderr)
            policy = policy or logged or DEFAULT_POLICY
            store = cls(directory, state, torn_line, lock, size, policy, mode, logged)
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
        raises `StoreError` or `KernelError` and never reaches the log. `StoreError` also refuses
        a displaced store, a log that another store is using and one that no longer ends where
        this store left it. The line is fsynced before `state.json` changes.
        """
        if self._lock.closed:
            raise StoreError(f"{self.directory}: the store is closed")
        changed = None if self._policy == self._logged else self._policy
        line = dump_line(replace(event, seq=self.state.last_seq + 1), changed)
        loaded, recorded = load_line(line)
        policy = recorded or self._policy
        state, effects = reduce(self.state, loaded, policy, self._mode)
        path = self.directory / LOG_NAME
        with path.open("a+b") as log:
            # Lock, then check: a store that takes over either reads the log after this line is
            # written, or has read it already and this check refuses.
            _lock_log(log, path)
            _check_held(self._lock, self.directory / LOCK_NAME)
            end = log.seek(0, os.SEEK_END)
            log.seek(self._size)
            # Only a cut-short line may follow what this store has read and written.
            if end < self._size or b"\n" in log.read():
                raise StoreError(
                    f"{path}: no longer ends at seq {self.state.last_seq}, where this store "
                    "left it: another writer or a failed append changed it. Open the store again",
                    key="last_seq",
                )
            if end > self._size:  # only then, so that a racing writer's new line is not cut
                log.truncate(self._size)  # a torn or failed write must not run into this line
            log.write(line)
            log.flush()
            os.fsync(log.fileno())
            self._size += len(line)
            self._policy = self._logged = policy
            self.state = state
            self._write_cache()  # still locked, so it cannot overwrite a newer store's cache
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
            holder = _holder(path)
            raise StoreError(
                f"{path}: another writer (pid {holder or 'unknown'}) holds the factory state",
                holder=holder,
            )
        _check_held(handle, path)  # it may have been removed between the open and the lock
        handle.truncate(1)
        handle.write(str(os.getpid()).encode("ascii"))
    except BaseException:
        handle.close()
        raise
    return handle


def _check_held(lock: FileIO, path: Path) -> None:
    """Refuse a store whose locked file is no longer the one at `path`: it keeps nobody out."""
    if gdd_process.IS_WINDOWS:  # Windows neither removes nor replaces a file that a store holds
        return
    try:
        if os.path.samestat(os.fstat(lock.fileno()), path.stat()):
            return
    except FileNotFoundError:
        pass
    holder = _holder(path)
    raise StoreError(
        f"{path}: removed or replaced, so this store's lock keeps no writer out (pid recorded "
        f"there now: {holder or 'none'}). Open the store again",
        key=LOCK_NAME,
        holder=holder,
    )


def _holder(path: Path) -> int | None:
    """The pid that the lock file at `path` records."""
    try:
        with FileIO(path) as handle:
            handle.seek(1)  # Windows refuses to read the locked byte 0
            return int(handle.read())
    except (OSError, ValueError):  # no file, or the holder has not written its pid yet
        return None


def _lock_log(log: gdd_process.LockHandle, path: Path) -> None:
    """Lock the log until `log` closes, against another store's read or append.

    Windows needs no lock, as no second store opens there, and its byte lock would stop readers.
    """
    if not gdd_process.IS_WINDOWS and not gdd_process.try_file_lock(log):
        raise StoreError(f"{path}: another store is using it. Open the store again", key=LOG_NAME)


def _cached_seq(path: Path) -> int:
    """The `last_seq` that `state.json` records, or 0 when it is missing or unreadable."""
    try:
        cached = _decode(path.read_bytes())
    except (OSError, StoreError):
        return 0
    seq = cached.get("last_seq") if isinstance(cached, dict) else None
    return seq if type(seq) is int else 0


def _read_log(path: Path, mode: Mode) -> tuple[FactoryState, Policy | None, int, int | None]:
    """The state the log projects, the policy in force at its end, the size of its committed lines
    and a torn line's number.
    """
    try:
        with path.open("r+b") as log:  # writable, as some filesystems need that to lock it
            _lock_log(log, path)  # another store's append has ended, or this open is refused
            data = log.read()
    except FileNotFoundError:
        data = b""
    size = data.rfind(b"\n") + 1
    lines = data[:size].split(b"\n")[:-1]
    state, policy = FactoryState(), None
    for number, line in enumerate(lines, 1):
        try:
            event, recorded = load_line(line)
            if event.seq != number:
                raise StoreError(f"seq: expected {number}, got {event.seq}", key="seq")
            policy = recorded or policy
            if policy is None:
                raise StoreError("policy: missing", key="policy")
            state = replay((event,), policy, mode, start=state)
        except (StoreError, KernelError) as exc:
            key = exc.key if isinstance(exc, StoreError) else ""
            raise StoreError(f"{path}:{number}: {exc}", key=key, line=number) from exc
    return state, policy, size, None if size == len(data) else len(lines) + 1


# The codec: the kernel's dataclasses and their type hints are the schema.


def _encode(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        kind = getattr(value, "kind", None)  # a class constant, or `Step`'s field
        named = {spec.name: _encode(getattr(value, spec.name)) for spec in fields(value)}
        return {"kind": kind, **named} if kind else named
    if isinstance(value, Mapping):
        return {name: _encode(each) for name, each in value.items()}
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, tuple | list):
        return [_encode(item) for item in value]
    return value


def _decode(data: bytes) -> object:
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as exc:  # the latter: nested too deep
        raise StoreError(f"not JSON: {exc}") from exc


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
    elif origin is Mapping:
        if isinstance(value, dict):
            return {
                _parse(args[0], name, f"{key}.{name}"): _parse(args[1], each, f"{key}.{name}")
                for name, each in value.items()
            }
        wanted = "an object"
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
