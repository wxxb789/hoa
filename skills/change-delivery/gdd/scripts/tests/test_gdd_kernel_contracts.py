"""`gdd_kernel` contracts: `parse_goal`, `next_goal`, `classify` and the run plan's `Policy`."""

from __future__ import annotations

from typing import cast

import pytest
from gdd_kernel import (
    DEFAULT_RECOVERY,
    Action,
    Counts,
    FailureClass,
    FactoryState,
    GateOutcome,
    Goal,
    GoalError,
    GoalState,
    GoalStatus,
    PipelineStage,
    Policy,
    ResultValidity,
    RunRecord,
    RunState,
    classify,
    next_goal,
    parse_goal,
)

PATH = "docs/goals/0007-example.md"


def test_parse_goal_reads_the_header_block() -> None:
    text = (
        "# Goal 0007\r\n\r\n"
        "Status: ready (revalidated)\r\n"
        "Cycle Budget: 8-16h (justified: one schema change; max 24h full cycle)\r\n"
        "Prerequisite: 0005, 0006\r\n"
        "Oracle: required\r\n"
    )
    assert parse_goal(PATH, text) == Goal("0007", PATH, "ready", ("0005", "0006"), 16.0, True)


@pytest.mark.parametrize(
    ("header", "status", "prerequisites", "hours", "oracle"),
    [
        ("Status: provisional — revalidate before activation", "provisional", (), None, False),
        ("**Status:** draft\n**Prerequisite:** 0001", "draft", ("0001",), None, False),
        ("State: superseded\nPrerequisite: none", "superseded", (), None, False),
        ("Status: Completed (PR #1)\n- Prerequisites: None\nOracle: none", "completed", (), None,
         False),
        ("Status: ready\nCycle Budget: 90m\n**Oracle**: **required**", "ready", (), 1.5, True),
        # Only the first 15 lines are the header block.
        ("Status: ready" + "\n" * 15 + "Prerequisite: 0001\nOracle: required", "ready", (), None,
         False),
    ],
    ids=["suffix", "bold", "State alias", "plural and none", "bold oracle value", "past line 15"],
)
def test_parse_goal_header_forms(
    header: str, status: str, prerequisites: tuple[str, ...], hours: float | None, oracle: bool
) -> None:
    goal = parse_goal(PATH, header)
    assert (goal.status, goal.prerequisites, goal.cycle_budget_hours, goal.requires_oracle) == (
        status, prerequisites, hours, oracle,
    )


@pytest.mark.parametrize(
    ("path", "text", "message"),
    [
        ("docs/goals/first.md", "Status: ready", "numeric goal id"),
        (PATH, "# Goal", "Status header is missing"),
        (PATH, "Status: archived", "Status header 'archived'"),
        (PATH, "Status: ready\nCycle Budget: about a day", "Cycle Budget header 'about a day'"),
        (PATH, "Status: ready\nCycle Budget:", "Cycle Budget header ''"),
        (PATH, "Status: ready\nPrerequisite: 0001 and 0002",
         "Prerequisite header '0001 and 0002'"),
        (PATH, "Status: ready\nPrerequisite: 0001, ", "Prerequisite header '0001,'"),
        (PATH, "Status: ready\nPrerequisite:", "Prerequisite header ''"),
        (PATH, "Status: ready\nOracle: yes", "Oracle header 'Oracle: yes'"),
        # The shared grammar does not see bold around the colon: refuse rather than skip it.
        (PATH, "Status: ready\n**Oracle:** required", "Oracle header"),
    ],
    ids=["no id", "no status", "unknown status", "bad budget", "empty budget", "prose list",
         "trailing comma", "empty prerequisite", "bad oracle", "bold oracle key"],
)
def test_parse_goal_names_the_file_and_header(path: str, text: str, message: str) -> None:
    with pytest.raises(GoalError) as error:
        parse_goal(path, text)
    assert str(error.value).startswith(f"{path}: ")
    assert message in str(error.value)


def goal(
    number: str, status: GoalStatus = "ready", *prerequisites: str, folder: str = "goals"
) -> Goal:
    return Goal(number, f"docs/{folder}/{number}-x.md", status, prerequisites, None, False)


def factory(**stages: PipelineStage) -> FactoryState:
    """A factory that knows goals `g0001=stage`, ..."""
    known = tuple(GoalState(goal(name[1:]), 0.0, stage=stage) for name, stage in stages.items())
    return FactoryState(goals=known)


ARCHIVE = "goals/archive"


@pytest.mark.parametrize(
    ("goals", "state", "expected"),
    [
        ((goal("0002"), goal("0001")), factory(), "0001"),
        ((goal("10"), goal("9")), factory(), "9"),
        ((goal("0001", "provisional"), goal("0002", "draft"), goal("0003", "superseded"),
          goal("0004", "completed"), goal("0005")), factory(), "0005"),
        ((goal("0001", "draft"), goal("0002", "ready", "0001")), factory(), None),
        ((goal("0001", "completed"), goal("0002", "ready", "0001")), factory(), "0002"),
        ((goal("0002", "ready", "0001"),), factory(g0001="completed"), "0002"),
        ((goal("0002", "ready", "0001"),), factory(), None),
        ((goal("0001", folder=ARCHIVE), goal("0002", "ready", "0001")), factory(), "0002"),
        ((goal("0001", "superseded", folder=ARCHIVE), goal("0002", "ready", "0001")), factory(),
         None),
        ((goal("0001"), goal("0002"), goal("0003"), goal("0004")),
         factory(g0001="stopped", g0002="dropped", g0003="completed"), "0004"),
        ((goal("0001"), goal("0002")), factory(g0001="queued"), "0001"),
        ((), factory(), None),
    ],
    ids=["lowest id", "numeric order", "only ready starts", "prerequisite not landed",
         "prerequisite completed", "prerequisite landed by the factory", "prerequisite unknown",
         "archived counts as landed", "superseded does not land", "already run", "queued again",
         "no goals"],
)
def test_next_goal(goals: tuple[Goal, ...], state: FactoryState, expected: str | None) -> None:
    chosen = next_goal(goals, state)
    assert (chosen.id if chosen else None) == expected
    assert next_goal(reversed(goals), state) == chosen


def ran(
    state: RunState,
    exit_code: int | None = 1,
    *,
    stale_recovered: bool = False,
    stream_incomplete: bool = False,
    error: str = "",
) -> RunRecord:
    return RunRecord(state, exit_code, stale_recovered, stream_incomplete, error)


OK = ran("done", 0)


@pytest.mark.parametrize(
    ("record", "result", "gate", "expected"),
    [
        (None, None, None, None),
        (OK, "valid", GateOutcome(0), None),
        (ran("done", 0, stream_incomplete=True), "valid", None, None),
        (OK, "missing", None, "invalid_result"),
        (OK, "invalid", None, "invalid_result"),
        (ran("done", 0, stream_incomplete=True), "missing", None, "interrupted"),
        (ran("failed", 124, error="429"), None, None, "timeout"),
        (ran("failed", -1, stale_recovered=True), None, None, "interrupted"),
        (ran("killed", 143), None, None, "interrupted"),
        (ran("stale", None), None, None, "interrupted"),
        (ran("unknown", None), None, None, "interrupted"),
        (ran("failed", error="429 Too Many Requests"), None, None, "provider"),
        (ran("failed", error="529: service overloaded"), None, None, "provider"),
        (ran("failed", error="TypeError: bad input"), "valid", None, "agent_error"),
        (None, None, GateOutcome(1), "gate_failed"),
        (OK, "valid", GateOutcome(2), "gate_failed"),
        (None, None, GateOutcome(None, timed_out=True), "timeout"),
        (None, None, GateOutcome(None), "agent_error"),
        (None, None, GateOutcome(-9), "interrupted"),
        (None, None, GateOutcome(137), "interrupted"),
    ],
)
def test_classify(
    record: RunRecord | None,
    result: ResultValidity | None,
    gate: GateOutcome | None,
    expected: str | None,
) -> None:
    assert classify(record, result, gate) == expected


def test_classify_refuses_a_running_run() -> None:
    with pytest.raises(ValueError, match="still running"):
        classify(RunRecord("running"))


def test_policy_from_run_plan() -> None:
    plan = {
        "budgets": {"rounds": {"implement": 4, "fix": None}},
        "roles": {"review": {"fallback_roles": [{"agent": "a"}, {"agent": "b"}]}},
        "recovery": {"timeout": ["retry"]},
    }
    policy = Policy.from_run_plan(plan)
    assert policy.caps == Counts(implement=4, simplify=2, apply=2, review=3, fix=2, land=5)
    assert policy.fallbacks == Counts(review=2)
    assert policy.actions("timeout") == ("retry",)
    assert policy.actions("provider") == DEFAULT_RECOVERY["provider"]
    assert Policy.from_run_plan({}) == Policy()
    # One review more than fix rounds, unless the plan sets `review` itself.
    assert Policy.from_run_plan({"budgets": {"rounds": {"fix": 4}}}).caps.review == 5
    assert Policy.from_run_plan({"budgets": {"rounds": {"fix": 4, "review": 1}}}).caps.review == 1


@pytest.mark.parametrize(
    ("recovery", "message"),
    [
        ({"flaky": ("retry",)}, "unknown failure class 'flaky'"),
        ({"red_line": ("retry",)}, r"recovery\.red_line: \['retry'\]"),
        ({"contract_invalid": ("ask_model",)}, r"recovery\.contract_invalid"),
        ({"cap_reached": ("retry",)}, r"recovery\.cap_reached"),
        ({"timeout": ()}, r"recovery\.timeout: \[\]"),
    ],
    ids=["unknown class", "past a red line", "past a contract", "past a cap", "no action"],
)
def test_policy_rejects_an_unsafe_override(
    recovery: dict[str, tuple[str, ...]], message: str
) -> None:
    with pytest.raises(ValueError, match=message):  # the values come from a plan file: untyped
        Policy(recovery=cast("dict[FailureClass, tuple[Action, ...]]", recovery))
