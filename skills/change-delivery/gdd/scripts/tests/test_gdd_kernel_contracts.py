"""`gdd_kernel` contracts: `parse_goal`, `next_goal`, `classify` and the run plan's `Policy`."""

from __future__ import annotations

from typing import cast

import pytest
from gdd_kernel import classify, next_goal, parse_goal, reduce
from gdd_kernel_support import ask, assert_effects, at_stage, failed, run
from gdd_kernel_types import (
    DEFAULT_RECOVERY,
    Action,
    Counts,
    Effect,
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
        # Titles, prose and other words are not the header, even with `prerequisite` in them.
        ("# Goal 0007: drop the prerequisite field\nStatus: ready", "ready", (), None, False),
        ("Status: ready\nThe change has no prerequisite work to do.", "ready", (), None, False),
        ("Status: ready\n- No prerequisite is needed: the parser is pure.", "ready", (), None, False),
        ("Status: ready\nWe drop the old prerequisite parser: 2 copies remain.", "ready", (), None,
         False),
        ("Status: provisional, once prerequisite 0003 lands\nPrerequisite: 0003", "provisional",
         ("0003",), None, False),
        ("\n# Prerequisite cleanup\nStatus: ready", "ready", (), None, False),
        # Only the first 15 lines are the header block.
        ("Status: ready" + "\n" * 15 + "Prerequisite: 0001\nOracle: required", "ready", (), None,
         False),
    ],
    ids=["suffix", "bold", "State alias", "plural and none", "bold oracle value", "title",
         "prose", "prose with a colon", "prose with a count", "an id in prose beside a header",
         "title after a blank", "past line 15"],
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
         "Prerequisite header 'Prerequisite: 0001 and 0002'"),
        (PATH, "Status: ready\nPrerequisite: 0001, ", "Prerequisite header 'Prerequisite: 0001,'"),
        (PATH, "Status: ready\nPrerequisite:", "Prerequisite header 'Prerequisite:'"),
        (PATH, "Status: ready\nPrerequisite goals: 0003", "'Prerequisite goals: 0003' is not"),
        (PATH, "Status: ready\nPrerequisites (hard): 0003", "'Prerequisites (hard): 0003' is not"),
        (PATH, "Status: ready\nPrerequisite - 0003", "'Prerequisite - 0003' is not"),
        (PATH, "Status: ready\n1. Prerequisite: 0003", "'1. Prerequisite: 0003' is not"),
        (PATH, "Status: ready\nHard prerequisites: 0003", "'Hard prerequisites: 0003' is not"),
        (PATH, "Status: ready\nPre-requisite: 0003", "'Pre-requisite: 0003' is not"),
        (PATH, "Status: ready\nNeeds prerequisite goals 0003",
         "'Needs prerequisite goals 0003' is not"),
        (PATH, "Status: ready\nThese must land prerequisites: 0003",
         "'These must land prerequisites: 0003' is not"),
        (PATH, "Status: ready\nPrereq: 0003", "'Prereq: 0003' is not"),
        (PATH, "Status: ready\nPrerequisite: none\nPrerequisite: 0003",
         "more than one Prerequisite header: ['Prerequisite: none', 'Prerequisite: 0003']"),
        (PATH, "Status: ready\nOracle: yes", "Oracle header 'Oracle: yes'"),
        # The shared grammar does not see bold around the colon: refuse rather than skip it.
        (PATH, "Status: ready\n**Oracle:** required", "Oracle header"),
    ],
    ids=["no id", "no status", "unknown status", "bad budget", "empty budget", "prose list",
         "trailing comma", "empty prerequisite", "key suffix", "key note", "dash for colon",
         "numbered line", "key prefix", "hyphenated", "three words first, no colon",
         "three words first", "abbreviated", "declared twice", "bad oracle", "bold oracle key"],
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
        ((goal("0003"), goal("0007")), factory(g0007="queued"), "0007"),
        ((goal("0003"), goal("0004")), factory(g3="completed"), "0004"),
        ((), factory(), None),
    ],
    ids=["lowest id", "numeric order", "only ready starts", "prerequisite not landed",
         "prerequisite completed", "prerequisite landed by the factory", "prerequisite unknown",
         "archived counts as landed", "superseded does not land", "already run", "queued again",
         "a resolved goal comes first", "ran under another padding", "no goals"],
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
    provider_failure: bool = False,
) -> RunRecord:
    return RunRecord(state, exit_code, stale_recovered, stream_incomplete, error, provider_failure)


OK = ran("done", 0)
# An ordinary failure whose text holds a number that an HTTP status also has.
ROWS_ERROR = "AssertionError: expected 500 rows, got 499"


@pytest.mark.parametrize(
    ("record", "result", "gate", "expected"),
    [
        (None, None, None, None),
        (OK, "valid", GateOutcome(0), None),
        (ran("done", 0, stream_incomplete=True), "valid", None, None),
        (OK, "missing", None, "invalid_result"),
        (OK, "invalid", None, "invalid_result"),
        (ran("done", 0, stream_incomplete=True), "missing", None, "interrupted"),
        (ran("failed", 124, provider_failure=True), None, None, "timeout"),
        (ran("failed", -1, stale_recovered=True), None, None, "interrupted"),
        (ran("killed", 143), None, None, "interrupted"),
        (ran("stale", None), None, None, "interrupted"),
        (ran("unknown", None), None, None, "interrupted"),
        (ran("failed", provider_failure=True), None, None, "provider"),
        (ran("failed", error=ROWS_ERROR), None, None, "agent_error"),
        (ran("failed", error="429 Too Many Requests"), None, None, "agent_error"),
        (ran("failed", error="TypeError: bad input"), "valid", None, "agent_error"),
        (None, None, GateOutcome(1), "gate_failed"),
        (OK, "valid", GateOutcome(2), "gate_failed"),
        (None, None, GateOutcome(None, timed_out=True), "timeout"),
        (None, None, GateOutcome(None), "agent_error"),
        (None, None, GateOutcome(-9), "interrupted"),
        (None, None, GateOutcome(-6), "interrupted"),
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


@pytest.mark.parametrize(
    ("record", "effect"),
    [
        (ran("failed", provider_failure=True), run("implement", route=0)),
        (ran("failed", error=ROWS_ERROR), ask("cap_reached", "round_cap")),
    ],
    ids=["typed evidence takes a fallback route", "error text stays behind the round cap"],
)
def test_only_typed_evidence_reroutes_a_run_past_the_round_caps(
    record: RunRecord, effect: Effect
) -> None:
    before = at_stage("implement", run("implement"), rounds=Counts(implement=2))
    failure = classify(record)
    assert failure
    state, effects = reduce(before, failed(failure), Policy(fallbacks=Counts(implement=1)), "auto")
    assert_effects(effects, (effect,))
    assert state.goals[0].rounds == Counts(implement=2)


def test_classify_refuses_a_running_run() -> None:
    with pytest.raises(ValueError, match="still running"):
        classify(RunRecord("running"))


def test_policy_from_run_plan() -> None:
    plan = {
        "budgets": {"rounds": {"implement": 4, "fix": None}, "token_cap": 500},
        "roles": {"review": {"fallback_roles": [{"agent": "a"}, {"agent": "b"}]}},
        "recovery": {"timeout": ["retry"]},
    }
    policy = Policy.from_run_plan(plan)
    assert policy.caps == Counts(implement=4, simplify=2, apply=2, review=3, fix=2, land=5)
    assert policy.fallbacks == Counts(review=2)
    assert policy.token_cap == 500
    assert policy.actions("timeout") == ("retry",)
    assert policy.actions("provider") == DEFAULT_RECOVERY["provider"]
    assert Policy.from_run_plan({}) == Policy()
    # One review more than fix rounds; a plan may set `review` higher.
    assert Policy.from_run_plan({"budgets": {"rounds": {"fix": 4}}}).caps.review == 5
    assert Policy.from_run_plan({"budgets": {"rounds": {"fix": 1, "review": 4}}}).caps.review == 4


@pytest.mark.parametrize(
    ("plan", "message"),
    [
        ({"budgets": {"rounds": {"review": 2}}}, r"budgets\.rounds\.review: 2 .*fix \+ 1 \(3\)"),
        ({"budgets": {"rounds": {"fix": 4, "review": 4}}}, r"review: 4 .*fix \+ 1 \(5\)"),
        ({"recovery": {"timeout": "retry"}}, r"recovery\.timeout: 'retry' must be a list"),
        ({"recovery": ["retry"]}, r"recovery: \['retry'\] must map"),
    ],
    ids=["review below the default fix", "review below the plan's fix", "action string",
         "not a table"],
)
def test_policy_from_run_plan_names_the_bad_value(plan: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Policy.from_run_plan(plan)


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
