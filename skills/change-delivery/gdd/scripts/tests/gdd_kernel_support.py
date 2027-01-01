"""Builders for `gdd_kernel` tests: states, events and the effects they should produce."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from gdd_kernel_types import (
    AgentStage,
    AskModel,
    Blocker,
    Dispatch,
    Effect,
    FactoryState,
    Failed,
    FailureClass,
    Finding,
    GatesPassed,
    Goal,
    GoalState,
    Increment,
    MergeOutcome,
    MergeVerdict,
    Mode,
    Notice,
    PipelineStage,
    Reason,
    RunDone,
    RunGates,
    Step,
    StepName,
    Stop,
    Verdict,
)

GOAL = Goal("0001", "docs/goals/0001-first.md", "ready", (), 4.0, False)
T0 = 1000.0
NOW = T0 + 60
HOUR = 3600.0
SEQ = 10
MODES: tuple[Mode, ...] = ("auto", "supervised", "manual")


class Carries(str):
    """An expected dispatch text that the kernel words: only this datum must be in it."""


def step(kind: StepName, wait_s: float = 0.0) -> Step:
    return Step(kind=kind, wait_s=wait_s)


def run(stage: AgentStage, **fields: object) -> Dispatch:
    return replace(Dispatch(stage=stage), **fields)


def ask(failure: FailureClass, reason: Reason, detail: str = "") -> AskModel:
    return AskModel(failure=failure, reason=reason, detail=detail)


def stop(failure: FailureClass, reason: Reason) -> Stop:
    return Stop(failure=failure, reason=reason, detail="")


def notice(reason: Reason) -> Notice:
    return Notice(reason=reason, detail="")


def finding(name: str) -> Finding:
    return Finding("F1", "P1", f"{name}:3", "wrong", None, f"{name}|wrong")


FINAL = RunGates(final=True)
SEAL = (step("commit_seal"), FINAL)
LANDING = (step("push"), step("open_pr"), step("pr_land"))
CLEANUP = (step("close"), step("reset_branch"))
ASK = ask("cap_reached", "round_cap", "d")
F1, F2, F3 = finding("a.py"), finding("b.py"), finding("c.py")


def batch(*effects: Effect) -> tuple[Effect, ...]:
    """Effects as the reducer issued them with event `SEQ`."""
    return tuple(replace(e, effect_id=f"{SEQ}.{i}", goal_id="0001") for i, e in enumerate(effects))


def bare(effects: tuple[Effect, ...]) -> tuple[Effect, ...]:
    return tuple(replace(effect, effect_id="", goal_id="") for effect in effects)


def assert_effects(actual: tuple[Effect, ...], expected: tuple[Effect, ...]) -> None:
    """Every field must be equal, except the text of a `stop`, `notice` or `ask_model`.

    That text is free; their `reason` says which path issued them.
    """
    assert len(actual) == len(expected), actual
    for got, want in zip(bare(actual), expected, strict=True):
        told = (Stop, Notice, AskModel)
        if isinstance(want, told) and isinstance(got, told):
            got = replace(got, detail=want.detail)
        if isinstance(want, AskModel) and isinstance(got, AskModel) and want.retry is None:
            got = replace(got, retry=None)
        if isinstance(want, Dispatch) and isinstance(got, Dispatch):
            if isinstance(want.detail, Carries):
                assert want.detail in got.detail, got
                got = replace(got, detail=want.detail)
        assert got == want


def at_stage(
    stage: PipelineStage, *effects: Effect, goal: Goal = GOAL, **fields: object
) -> FactoryState:
    """A factory whose current goal is at `stage`, waiting for `effects`."""
    goal_state = replace(GoalState(goal, T0, stage=stage, pending=batch(*effects)), **fields)
    status = "stopped" if stage == "stopped" else "running"
    return FactoryState(status=status, current=goal.id, goals=(goal_state,), last_seq=SEQ)


def idle(stage: PipelineStage, **fields: object) -> FactoryState:
    """An idle factory that already knows the goal."""
    goal_state = replace(GoalState(GOAL, T0, stage=stage), **fields)
    return FactoryState(goals=(goal_state,), last_seq=SEQ)


def answer[E](make: Callable[..., E], at: float = NOW, effect: int = 0, **fields: object) -> E:
    """The outcome of the pending effect number `effect`."""
    return make(seq=SEQ + 1, at=at, effect_id=f"{SEQ}.{effect}", **fields)


def tell[E](make: Callable[..., E], at: float = NOW, **fields: object) -> E:
    return make(seq=SEQ + 1, at=at, **fields)


def done(
    *,
    findings: tuple[Finding, ...] = (),
    overlap: tuple[str, ...] = (),
    effect: int = 0,
    net_loc: int = 80,
) -> RunDone:
    return answer(
        RunDone, effect=effect, verdict="DONE", net_loc=net_loc, findings=findings, overlap=overlap
    )


def verdict(
    value: Verdict,
    *,
    findings: tuple[Finding, ...] = (),
    summary: str = "",
    net_loc: int = 80,
    tokens: int | None = None,
) -> RunDone:
    return answer(
        RunDone, verdict=value, net_loc=net_loc, findings=findings, summary=summary, tokens=tokens
    )


def gates(
    lines: int = 80,
    *,
    human_code: bool = True,
    mechanical: bool = False,
    overlap: tuple[str, ...] = (),
    net_loc: int = 80,
) -> GatesPassed:
    increment = Increment(lines, net_loc, human_code, mechanical)
    return answer(GatesPassed, increment=increment, overlap=overlap)


def failed(
    failure: FailureClass,
    detail: str = "",
    *,
    session_id: str = "",
    at: float = NOW,
    tokens: int | None = None,
) -> Failed:
    return answer(
        Failed, at=at, failure=failure, detail=detail, session_id=session_id, tokens=tokens
    )


def merge(
    value: MergeOutcome, *blockers: Blocker, detail: str = "", effect: int = 0
) -> MergeVerdict:
    return answer(MergeVerdict, effect=effect, verdict=value, blockers=blockers, detail=detail)
