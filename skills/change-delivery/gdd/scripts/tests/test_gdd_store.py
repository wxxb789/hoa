"""`gdd_store`: the event log, its writer lock and the `state.json` cache."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import IO, TypeAliasType, get_args

import gdd_process
import pytest
from gdd_kernel import replay
from gdd_kernel_support import F1, F2, GOAL
from gdd_kernel_types import (
    DEFAULT_POLICY,
    Approved,
    ContractOk,
    Counts,
    Effect,
    Event,
    FactoryState,
    Failed,
    GatesPassed,
    GoalStarted,
    GoalState,
    Increment,
    KernelError,
    MergeVerdict,
    Mode,
    NoReadyGoal,
    OperatorResolved,
    Policy,
    RecoveryChosen,
    ResetDone,
    RunDone,
    StepDone,
)
from gdd_store import FactoryStore, StoreError, dump_line, factory_dir, load_line, load_state

SCRIPTS = Path(__file__).resolve().parents[1]
LOG, STATE, LOCK = "events.ndjson", "state.json", "writer.lock"

# Builds the next event from the store's state.
type Make = Callable[[FactoryState], Event]


def tell(event: Callable[..., Event], **fields: object) -> Make:
    return lambda state: event(seq=0, at=float(state.last_seq + 1), **fields)


def goal_of(state: FactoryState) -> GoalState:
    goal_state = state.goal(GOAL.id)
    assert goal_state is not None
    return goal_state


def reply(outcome: Callable[..., Event], **fields: object) -> Make:
    """The outcome of the goal's next effect."""

    def make(state: FactoryState) -> Event:
        effect = goal_of(state).pending[0]
        return tell(outcome, effect_id=effect.effect_id, **fields)(state)

    return make


START = tell(GoalStarted, goal=GOAL)
DONE = reply(StepDone)
LANDED: tuple[Make, ...] = (
    START,
    reply(ContractOk),
    DONE,  # snapshot_scope
    reply(RunDone, verdict="DONE", net_loc=80, summary="built", tokens=10),  # implement
    reply(GatesPassed, increment=Increment(80, 80)),
    DONE,  # commit
    reply(RunDone, verdict="DONE", net_loc=80),  # simplify
    reply(RunDone, verdict="MUST_FIX", net_loc=80, findings=(F1, F2)),  # review
    reply(RunDone, verdict="DONE", net_loc=81),  # fix
    DONE,  # commit
    reply(RunDone, verdict="APPROVE", net_loc=81),
    DONE,  # commit_seal
    reply(GatesPassed, increment=Increment(81, 81)),
    DONE,  # push
    DONE,  # open_pr
    reply(MergeVerdict, verdict="BLOCKED", blockers=("thread",), detail="a thread"),
    reply(RunDone, verdict="DONE", net_loc=82),  # fix in the PR loop
    DONE,  # commit_seal
    reply(GatesPassed, increment=Increment(82, 82)),
    DONE,  # push
    DONE,  # open_pr
    reply(MergeVerdict, verdict="MERGE-QUEUED"),
    reply(MergeVerdict, verdict="MERGE-OK"),
    DONE,  # close
    reply(ResetDone),
    tell(NoReadyGoal),
)
RECOVERED: tuple[Make, ...] = (
    START,
    reply(ContractOk, simplify=5, oracle_frozen=True),
    DONE,  # snapshot_scope
    reply(Failed, failure="timeout", session_id="session-1"),
    reply(Failed, failure="provider", detail="quota"),
    reply(Failed, failure="agent_error", detail="crash"),  # out of rounds: ask the model
    reply(RecoveryChosen, choice="clarify", detail="narrow it"),
    tell(OperatorResolved, goal_id="0001", over_budget=True),
    START,
    reply(ContractOk),  # resumes the interrupted implement run
    reply(RunDone, verdict="DONE", net_loc=10),
    reply(Failed, failure="red_line", detail="production"),
)


def drive(
    store: FactoryStore, script: tuple[Make, ...]
) -> Iterator[tuple[FactoryState, tuple[Effect, ...]]]:
    """Append the script, approving whatever the mode parks."""
    for make in script:
        if store.state.current and goal_of(store.state).parked:
            yield store.append(tell(Approved, goal_id=GOAL.id)(store.state))
        yield store.append(make(store.state))


def git(repo: Path, *argv: str | Path) -> None:
    gdd_process.run(["git", "-C", repo, *argv], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GDD_STATE_FILE", raising=False)
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    return path


EVENTS: tuple[Event, ...] = (
    GoalStarted(
        seq=1, at=1.5, goal=replace(GOAL, prerequisites=("0000",), cycle_budget_hours=None)
    ),
    NoReadyGoal(seq=2, at=2),
    ContractOk(seq=3, at=3.0, effect_id="1.0", simplify="required", oracle_frozen=True),
    ContractOk(seq=3, at=3.0, effect_id="1.0", simplify=30),
    RunDone(
        seq=4, at=4.0, effect_id="3.1", verdict="MUST_FIX", net_loc=-3, summary="a\nb \u2028 \xe9",
        findings=(F1, replace(F2, fix="do")), overlap=("a b.py",), tokens=7,
    ),
    GatesPassed(
        seq=5, at=5.0, effect_id="4.0", overlap=("x",),
        increment=Increment(1, -1, human_code=False, mechanical=True),
    ),
    Failed(
        seq=6, at=6.0, effect_id="5.0", failure="provider", detail="d", session_id="s", tokens=0
    ),
    MergeVerdict(
        seq=7, at=7.0, effect_id="6.0", verdict="BLOCKED", blockers=("base", "thread"), detail="t"
    ),
    StepDone(seq=8, at=8.0, effect_id="7.0"),
    ResetDone(seq=9, at=9.0, effect_id="8.0"),
    RecoveryChosen(seq=10, at=10.0, effect_id="9.0", choice="justified_retry", detail="why"),
    Approved(seq=11, at=11.0, goal_id="0001"),
    OperatorResolved(seq=12, at=12.0, goal_id="0001", over_budget=True),
)


def kinds_of(hint: object) -> set[str]:
    """The `kind` of every event class in a union."""
    if isinstance(hint, TypeAliasType):
        return kinds_of(hint.__value__)
    parts = get_args(hint)
    return set().union(*map(kinds_of, parts)) if parts else {getattr(hint, "kind")}


# Every `Policy` field away from its default.
OVERRIDES = Policy(
    recovery={"timeout": ("retry", "ask_model"), "provider": ("wait_retry",)},
    caps=Counts(implement=1, simplify=3, apply=3, review=8, fix=7, land=1),
    fallbacks=Counts(implement=2),
    simplify="required",
    token_cap=0,
    provider_wait_s=1.5,
    merge_wait_s=2,
)


def test_every_event_kind_and_a_policy_read_back_from_their_line() -> None:
    assert {event.kind for event in EVENTS} == kinds_of(Event)
    policies = [(EVENTS[0], DEFAULT_POLICY), (EVENTS[0], OVERRIDES)]
    for event, policy in [(event, None) for event in EVENTS] + policies:
        line = dump_line(event, policy)
        assert line.index(b"\n") == len(line) - 1, event
        assert load_line(line) == (event, policy)


@pytest.mark.parametrize("mode", get_args(Mode.__value__))
@pytest.mark.parametrize(
    ("script", "ends"),
    [
        pytest.param(LANDED, ("drained", "completed"), id="landed"),
        pytest.param(RECOVERED, ("stopped", "stopped"), id="recovered"),
    ],
)
def test_replaying_the_log_gives_each_appended_state(
    repo: Path, mode: Mode, script: tuple[Make, ...], ends: tuple[str, str]
) -> None:
    directory = factory_dir(repo)
    states = []
    with FactoryStore.open(repo, mode=mode) as store:
        for state, _ in drive(store, script):
            assert load_state((directory / STATE).read_bytes()) == state
            states.append(state)
    assert (states[-1].status, goal_of(states[-1]).stage) == ends
    events = [load_line(line)[0] for line in (directory / LOG).read_bytes().splitlines()]
    assert [event.seq for event in events] == list(range(1, len(states) + 1))
    for count, state in enumerate(states, 1):
        assert replay(events[:count], DEFAULT_POLICY, mode) == state, count
    with FactoryStore.open(repo, mode=mode) as store:
        assert (store.state, store.torn_line) == (states[-1], None)


def test_a_crash_at_any_byte_of_the_last_line_keeps_the_state_before_it(repo: Path) -> None:
    log, cache = factory_dir(repo) / LOG, factory_dir(repo) / STATE
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:2]))
        before, head, cached = store.state, log.read_bytes(), cache.read_bytes()
        after, _ = store.append(LANDED[2](store.state))
    full = log.read_bytes()
    event, _ = load_line(full[len(head) :])
    for cut in range(len(head), len(full)):
        log.write_bytes(full[:cut])
        cache.write_bytes(cached)  # a crash mid-write comes before the state file is replaced
        with FactoryStore.open(repo) as store:
            assert (store.state, store.torn_line) == (before, 3 if cut > len(head) else None), cut
            assert store.append(event)[0] == after, cut
        assert log.read_bytes() == full, cut  # the torn bytes are overwritten, not appended to


def edited(change: Callable[[dict], object]) -> Callable[[bytes], bytes]:
    def apply(line: bytes) -> bytes:
        record = json.loads(line)
        change(record)
        return json.dumps(record).encode("ascii")

    return apply


def garbage(data: bytes) -> Callable[[bytes], bytes]:
    return lambda _: data


FINDING = {"id": "F1", "severity": "P9", "location": "a", "claim": "b", "fix": None, "key": "k"}


# The line to corrupt, the corruption, the key the error names and the type of its cause.
CORRUPT: tuple[tuple[str, int, Callable[[bytes], bytes], str, type[Exception]], ...] = (
    ("not-json", 2, garbage(b"{"), "", StoreError),
    ("nested-too-deep", 2, garbage(b"[" * 100_000), "", StoreError),
    ("blank", 2, garbage(b""), "", StoreError),
    ("not-an-object", 2, garbage(b"[]"), "", StoreError),
    ("unknown-kind", 2, edited(lambda r: r.update(kind="bogus")), "kind", StoreError),
    ("missing-key", 2, edited(lambda r: r.pop("effect_id")), "effect_id", StoreError),
    ("unknown-key", 2, edited(lambda r: r.update(extra=1)), "extra", StoreError),
    ("seq-gap", 2, edited(lambda r: r.update(seq=5)), "seq", StoreError),
    ("bool-for-int", 2, edited(lambda r: r.update(seq=True)), "seq", StoreError),
    ("str-for-float", 3, edited(lambda r: r.update(at="soon")), "at", StoreError),
    ("huge-float", 3, edited(lambda r: r.update(at=10**400)), "at", StoreError),
    ("nested", 1, edited(lambda r: r["goal"].update(status="?")), "goal.status", StoreError),
    ("in-list", 4, edited(lambda r: r.update(findings=[FINDING])), "findings[0].severity", StoreError),
    ("kernel-refusal", 3, edited(lambda r: r.update(effect_id="9.9")), "", KernelError),
    ("complete-last-line", 4, garbage(b"{"), "", StoreError),
    ("no-policy", 1, edited(lambda r: r.pop("policy")), "policy", StoreError),
    (
        "policy-field",
        1,
        edited(lambda r: r["policy"].update(token_cap="many")),
        "policy.token_cap",
        StoreError,
    ),
    (
        "policy-unsafe-row",
        1,
        edited(lambda r: r["policy"].update(recovery={"red_line": ["retry"]})),
        "policy",
        StoreError,
    ),
    (
        "policy-unknown-action",
        1,
        edited(lambda r: r["policy"].update(recovery={"timeout": ["nap"]})),
        "policy.recovery.timeout[0]",
        StoreError,
    ),
    (
        "policy-table-not-an-object",
        1,
        edited(lambda r: r["policy"].update(recovery=[])),
        "policy.recovery",
        StoreError,
    ),
)


@pytest.mark.parametrize(
    ("number", "corrupt", "key", "cause"),
    [pytest.param(*row, id=name) for name, *row in CORRUPT],
)
def test_a_corrupt_committed_line_is_fatal_and_named(
    repo: Path,
    number: int,
    corrupt: Callable[[bytes], bytes],
    key: str,
    cause: type[Exception],
) -> None:
    log = factory_dir(repo) / LOG
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:4]))
    good = log.read_bytes()
    lines = good.splitlines()
    lines[number - 1] = corrupt(lines[number - 1])
    bad = b"".join(line + b"\n" for line in lines)
    log.write_bytes(bad)
    with pytest.raises(StoreError) as refused:
        FactoryStore.open(repo)
    assert (refused.value.line, refused.value.key) == (number, key)
    assert type(refused.value.__cause__) is cause
    assert log.read_bytes() == bad
    log.write_bytes(good)
    FactoryStore.open(repo).close()  # the refused open left no lock behind


# A writer in its own process. It prints its pid once it holds the store, or the key of its refusal,
# and appends one event when it is told to.
WRITER = """
import os, sys
sys.path.insert(0, sys.argv[1])
from gdd_kernel_types import NoReadyGoal
from gdd_store import FactoryStore, StoreError
try:
    store = FactoryStore.open(sys.argv[2])
except StoreError as exc:
    print(exc.key)
    sys.exit()
print(os.getpid(), flush=True)
if sys.stdin.readline():
    store.append(NoReadyGoal(seq=0, at=9.0))
os._exit(0)  # die without releasing anything
"""


type Process = "subprocess.Popen[str]"


def writer_argv(repo: Path) -> list[str]:
    return [sys.executable, "-c", WRITER, str(SCRIPTS), str(repo)]


@contextmanager
def other_writer(repo: Path) -> Generator[tuple[Process, int]]:
    """Another process that holds the store, and its pid."""
    process = gdd_process.popen(
        writer_argv(repo), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert process.stdout is not None
        yield process, int(process.stdout.readline())
    finally:
        process.kill()
        process.wait()


def test_one_writer_at_a_time_and_a_dead_writers_lock_is_recovered(repo: Path) -> None:
    with other_writer(repo) as (process, pid):
        with pytest.raises(StoreError) as refused:
            FactoryStore.open(repo)
        assert refused.value.holder == pid
        process.communicate("\n", timeout=30)
    deadline = time.monotonic() + 10  # Windows may release a dead process's lock late
    while True:
        try:
            store = FactoryStore.open(repo)
            break
        except StoreError:
            assert time.monotonic() < deadline
            time.sleep(0.05)
    with store, pytest.raises(StoreError) as refused:
        FactoryStore.open(repo)
    assert refused.value.holder == os.getpid()


POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="Windows keeps a held lock file in place")


@POSIX_ONLY
def test_deleting_the_lock_file_never_lets_two_writers_write(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log, lock = factory_dir(repo) / LOG, factory_dir(repo) / LOCK
    idle = tell(NoReadyGoal)
    with FactoryStore.open(repo) as store:
        store.append(idle(store.state))
        # After the first writer's checks and before its write, a second one finds the log in use.
        second: list[str] = []
        real_open = Path.open

        def opening(path: Path, mode: str = "r") -> IO[bytes]:
            handle = real_open(path, mode)
            if path == log:
                write = handle.write

                def interrupted(data: bytes) -> int:
                    lock.unlink()
                    done = gdd_process.run(
                        writer_argv(repo), input="\n", capture_output=True, text=True, timeout=60
                    )
                    second.append(done.stdout.strip())
                    return write(data)

                monkeypatch.setattr(handle, "write", interrupted)
            return handle

        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", opening)
            store.append(idle(store.state))
        assert second == [LOG]
        # Once the log is free, the second writer takes over and the first one is refused.
        with other_writer(repo) as (process, pid):
            before = log.read_bytes()
            with pytest.raises(StoreError) as refused:
                store.append(idle(store.state))
            assert (refused.value.key, refused.value.holder, log.read_bytes()) == (LOCK, pid, before)
            process.communicate("\n", timeout=30)
            assert process.returncode == 0
    with FactoryStore.open(repo) as store:  # every `seq` is the line number
        assert store.state.last_seq == 3


@POSIX_ONLY
def test_a_store_whose_lock_file_is_gone_can_neither_append_nor_open(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log, lock = factory_dir(repo) / LOG, factory_dir(repo) / LOCK
    with FactoryStore.open(repo) as store:
        store.append(tell(NoReadyGoal)(store.state))
        before = log.read_bytes()
        lock.unlink()  # removed, and no writer has taken over
        with pytest.raises(StoreError) as refused:
            store.append(tell(NoReadyGoal)(store.state))
        assert (refused.value.key, refused.value.holder, log.read_bytes()) == (LOCK, None, before)
    real_lock = gdd_process.try_file_lock

    def taken_over_then_locked(handle: gdd_process.LockHandle) -> bool:
        lock.unlink()  # a second writer comes and goes just before `append` locks the log
        second = gdd_process.run(writer_argv(repo), input=b"", capture_output=True, timeout=60)
        assert int(second.stdout), second.stderr  # it held the store
        return real_lock(handle)

    with FactoryStore.open(repo) as store, monkeypatch.context() as patch:
        patch.setattr(gdd_process, "try_file_lock", taken_over_then_locked)
        with pytest.raises(StoreError) as refused:  # the log is unchanged, yet the store is out
            store.append(tell(NoReadyGoal)(store.state))
        assert (refused.value.key, log.read_bytes()) == (LOCK, before)

    def locked_then_replaced(handle: gdd_process.LockHandle) -> bool:
        locked = real_lock(handle)
        lock.unlink(missing_ok=True)  # between `open`'s opening of the file and its check
        lock.write_bytes(b"\x004242")  # as another writer leaves it: byte 0, then its pid
        return locked

    monkeypatch.setattr(gdd_process, "try_file_lock", locked_then_replaced)
    with pytest.raises(StoreError) as refused:
        FactoryStore.open(repo)
    assert (refused.value.key, refused.value.holder) == (LOCK, 4242)


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps a held lock file in place")
def test_windows_keeps_the_lock_file_of_an_open_store(repo: Path) -> None:
    lock = factory_dir(repo) / LOCK
    with FactoryStore.open(repo):
        other = lock.with_name("other")
        other.touch()
        for displace in (
            lock.unlink,
            lambda: other.replace(lock),
            lambda: lock.rename(lock.with_name("aside")),
        ):
            with pytest.raises(PermissionError):
                displace()


def test_a_missing_or_stale_state_file_is_rebuilt_identically(repo: Path) -> None:
    cache = factory_dir(repo) / STATE
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:3]))
        older = cache.read_bytes()
        list(drive(store, LANDED[3:4]))
    current = cache.read_bytes()
    damaged = {"deleted": None, "stale": older, "cut short": current[: len(current) // 2]}
    for name, data in damaged.items():
        cache.unlink() if data is None else cache.write_bytes(data)
        FactoryStore.open(repo).close()
        assert cache.read_bytes() == current, name


def test_a_state_file_that_cannot_be_written_does_not_lose_the_event(repo: Path) -> None:
    cache = factory_dir(repo) / STATE
    with FactoryStore.open(repo) as store:
        cache.unlink()
        cache.mkdir()
        state, effects = store.append(START(store.state))
        assert effects and store.state == state
    cache.rmdir()
    with FactoryStore.open(repo) as store:
        assert store.state == state == load_state(cache.read_bytes())


# What is left of a log of four events: each one lost lines that `state.json` counts.
@pytest.mark.parametrize(
    "left",
    [
        pytest.param(lambda log: b"".join(log.splitlines(keepends=True)[:2]), id="lines-lost"),
        pytest.param(lambda log: log[:-9], id="cut-mid-line"),
        pytest.param(lambda log: b"", id="emptied"),
        pytest.param(lambda log: None, id="deleted"),
    ],
)
def test_a_log_that_ends_before_the_state_file_is_refused(
    repo: Path, left: Callable[[bytes], bytes | None]
) -> None:
    log, cache = factory_dir(repo) / LOG, factory_dir(repo) / STATE
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:4]))
    data, cached = left(log.read_bytes()), cache.read_bytes()
    log.unlink() if data is None else log.write_bytes(data)
    with pytest.raises(StoreError) as refused:
        FactoryStore.open(repo)
    assert refused.value.key == "last_seq"
    assert (log.read_bytes() if log.exists() else None, cache.read_bytes()) == (data, cached)
    cache.unlink()  # the operator accepts the loss
    with FactoryStore.open(repo) as store:
        assert store.state.last_seq < 4


def test_each_event_replays_under_the_policy_that_accepted_it(repo: Path) -> None:
    log = factory_dir(repo) / LOG
    # The default resumes a timed-out session, and waits 300s before it asks an unreachable model.
    plan = Policy(recovery={"timeout": ("ask_model",)}, provider_wait_s=7.0)
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:3]))
        written = store.state
    with FactoryStore.open(repo, policy=plan) as store:
        assert store.state == written
        timeout = reply(Failed, failure="timeout", session_id="session-1")
        state, effects = store.append(timeout(store.state))
        assert names(effects) == ("ask_model",)
    with FactoryStore.open(repo) as store:  # no policy named: the log's stays in force
        assert store.state == state
        state, effects = store.append(reply(Failed, failure="provider")(store.state))
        assert [effect.wait_s for effect in effects] == [7.0]
    for policy in (DEFAULT_POLICY, OVERRIDES):  # a later plan does not move the past
        with FactoryStore.open(repo, policy=policy) as store:
            assert store.state == state, policy
    recorded = [load_line(line)[1] for line in log.read_bytes().splitlines()]
    assert recorded == [DEFAULT_POLICY, None, None, plan, None]


@pytest.mark.parametrize(
    ("event", "error"),
    [
        pytest.param(StepDone(seq=0, at=9.0, effect_id="9.9"), KernelError, id="kernel-refuses"),
        pytest.param(NoReadyGoal(seq=0, at=math.nan), StoreError, id="would-not-read-back"),
    ],
)
def test_a_refused_event_never_reaches_the_log(
    repo: Path, event: Event, error: type[Exception]
) -> None:
    log = factory_dir(repo) / LOG
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:2]))
        state, data = store.state, log.read_bytes()
        with pytest.raises(error):
            store.append(event)
        assert (store.state, log.read_bytes()) == (state, data)
    with pytest.raises(StoreError):  # closed: no lock, no writes
        store.append(LANDED[2](state))
    assert log.read_bytes() == data


# An open store's log after something else changed it, such as a hand edit.
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda log: log + dump_line(NoReadyGoal(seq=3, at=3.0)), id="line-added"),
        pytest.param(lambda log: log.splitlines(keepends=True)[0], id="line-lost"),
    ],
)
def test_an_append_refuses_a_log_that_changed_under_the_store(
    repo: Path, change: Callable[[bytes], bytes]
) -> None:
    log, cache = factory_dir(repo) / LOG, factory_dir(repo) / STATE
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:2]))
        state, cached, data = store.state, cache.read_bytes(), change(log.read_bytes())
        log.write_bytes(data)
        with pytest.raises(StoreError) as refused:
            store.append(LANDED[2](state))
        assert refused.value.key == "last_seq"
        assert (store.state, cache.read_bytes(), log.read_bytes()) == (state, cached, data)


LANDING = ("push", "open_pr", "pr_land")


def names(effects: tuple[Effect, ...]) -> tuple[str, ...]:
    return tuple(effect.kind for effect in effects)


@pytest.mark.parametrize(
    ("mode", "appended", "pending", "released", "approved"),
    [
        # 13 events: the final gates passed and the landing batch is unanswered. 14: `push` ran.
        ("auto", 13, LANDING, LANDING, None),
        ("supervised", 13, LANDING, (), LANDING),
        ("manual", 13, LANDING, (), LANDING[:1]),
        ("auto", 14, LANDING[1:], LANDING[1:], None),
        ("supervised", 14, LANDING[1:], LANDING[1:], None),
        ("manual", 14, LANDING[1:], (), LANDING[1:2]),
    ],
)
def test_reopening_returns_the_unanswered_effects_and_releases_them_by_mode(
    repo: Path,
    mode: Mode,
    appended: int,
    pending: tuple[str, ...],
    released: tuple[str, ...],
    approved: tuple[str, ...] | None,
) -> None:
    with FactoryStore.open(repo) as store:
        list(drive(store, LANDED[:appended]))
    with FactoryStore.open(repo, mode=mode) as store:
        assert (names(store.pending), names(store.released)) == (pending, released)
        if approved is not None:
            store.append(tell(Approved, goal_id=GOAL.id)(store.state))
            assert (names(store.pending), names(store.released)) == (pending, approved)


def test_every_worktree_shares_one_directory_beside_the_ledger(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    author = ("-c", "user.name=fixture", "-c", "user.email=fixture@example.com")
    git(repo, *author, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "worktree", "add", "-q", tmp_path / "linked")
    assert factory_dir(tmp_path / "linked") == factory_dir(repo)
    assert factory_dir(repo).parent == (tmp_path / "state" / "hoa" / "gdd").resolve()
    monkeypatch.setenv("GDD_STATE_FILE", str(tmp_path / "moved" / "ledger.tsv"))
    assert factory_dir(repo).parent == (tmp_path / "moved").resolve()
