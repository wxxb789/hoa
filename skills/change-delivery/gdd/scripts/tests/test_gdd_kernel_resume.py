"""`gdd_kernel.reduce` after a stop: the owner's answer resumes the step that was interrupted."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

import pytest
from gdd_kernel import reduce
from gdd_kernel_support import (
    ASK,
    F1,
    FINAL,
    GOAL,
    HOUR,
    LANDING,
    NOW,
    SEAL,
    T0,
    answer,
    at_stage,
    bare,
    done,
    failed,
    gates,
    merge,
    run,
    step,
    verdict,
)
from gdd_kernel_types import (
    DEFAULT_POLICY,
    AskModel,
    Choice,
    ContractOk,
    Counts,
    Effect,
    Event,
    FactoryState,
    Goal,
    GoalStarted,
    OperatorResolved,
    PipelineStage,
    Policy,
    RecoveryChosen,
    RunGates,
    StepDone,
)


TOKENS = Policy(token_cap=1000)


def turn(
    state: FactoryState, event: Event, policy: Policy = DEFAULT_POLICY
) -> tuple[FactoryState, tuple[Effect, ...]]:
    state, effects = reduce(state, event, policy, "auto")
    return state, bare(effects)


def restart(
    state: FactoryState,
    goal: Goal = GOAL,
    at: float = NOW,
    policy: Policy = DEFAULT_POLICY,
    over_budget: bool = False,
) -> tuple[FactoryState, tuple[Effect, ...]]:
    """The owner clears the stop and the factory starts the goal again."""
    resolved = OperatorResolved(
        seq=state.last_seq + 1, at=at, goal_id=goal.id, over_budget=over_budget
    )
    state, effects = turn(state, resolved, policy)
    assert effects == ()
    return turn(state, GoalStarted(seq=state.last_seq + 1, at=at, goal=goal), policy)


def resume(
    state: FactoryState,
    at: float = NOW,
    policy: Policy = DEFAULT_POLICY,
    over_budget: bool = False,
) -> tuple[FactoryState, tuple[Effect, ...]]:
    """`restart`, then the contract check passes."""
    state, _ = restart(state, at=at, policy=policy, over_budget=over_budget)
    check = state.goals[0].pending[0]
    ok = ContractOk(seq=state.last_seq + 1, at=at, effect_id=check.effect_id)
    return turn(state, ok, policy)


DEFAULT_ROUNDS = Counts()


def question(
    stage: PipelineStage,
    again: Effect,
    rounds: Counts = DEFAULT_ROUNDS,
    findings: tuple[str, ...] = (),
) -> FactoryState:
    """A goal waiting for the model, which was asked about `again`."""
    asked = replace(ASK, retry=(stage, (again,)))
    return at_stage(
        stage, asked, rounds=rounds, findings=frozenset(findings),
        open_counts=(len(findings),) if findings else (), landing=bool(findings),
    )


@dataclass(frozen=True)
class Resume:
    name: str
    before: FactoryState
    stop: Event
    stage: PipelineStage
    effects: tuple[Effect, ...]
    rounds: Counts = Counts()
    granted: Counts = Counts()
    fields: Mapping[str, object] = field(default_factory=dict)


OVERLAP = ("x.py",)
RESUMES = [
    Resume("a fix resumes at fix, not at implement",
           at_stage("fix", run("fix", findings=(F1,)), rounds=Counts(implement=2, review=1, fix=1)),
           done(overlap=OVERLAP), "fix", (run("fix", findings=(F1,)),),
           Counts(implement=2, review=1, fix=2)),
    Resume("a run with no round left gets one",
           at_stage("implement", run("implement", resume="s1", route=0),
                    rounds=Counts(implement=2)),
           verdict("DECISION_NEEDED"), "implement", (run("implement"),), Counts(implement=3),
           Counts(implement=1)),
    Resume("a fix out of fix and review rounds gets one of each",
           at_stage("fix", run("fix"), rounds=Counts(review=3, fix=2)), failed("red_line"), "fix",
           (run("fix"),), Counts(review=3, fix=3), Counts(review=1, fix=1)),
    Resume("verify runs its gates again", at_stage("verify", RunGates()), gates(overlap=OVERLAP),
           "verify", (RunGates(),)),
    Resume("the landing batch runs again", at_stage("land", *LANDING), failed("red_line"), "land",
           LANDING),
    Resume("a polled merge is checked at once", at_stage("land", step("pr_land", wait_s=60.0)),
           failed("red_line"), "land", (step("pr_land"),)),
    Resume("a tree the owner may have changed is sealed again", at_stage("seal", FINAL),
           gates(overlap=OVERLAP), "seal", SEAL),
    Resume("an unfinished seal batch runs as it was", at_stage("seal", step("rebase"), *SEAL),
           failed("red_line"), "seal", (step("rebase"), *SEAL)),
    Resume("a landing fix still returns to landing",
           at_stage("fix", run("fix"), fix_returns="seal", landing=True, rounds=Counts(land=1)),
           failed("contract_invalid"), "fix", (run("fix"),), Counts(land=2),
           fields={"fix_returns": "seal", "landing": True}),
    Resume("an unanswered question is asked again", question("review", run("review")),
           failed("red_line"), "review", (replace(ASK, retry=("review", (run("review"),))),)),
]


@pytest.mark.parametrize("row", RESUMES, ids=lambda row: row.name)
def test_a_resolved_goal_resumes_the_interrupted_step(row: Resume) -> None:
    state, effects = turn(row.before, row.stop)
    assert state.status == "stopped" and [effect.kind for effect in effects] == ["stop"]
    state, effects = resume(state)
    goal_state = state.goals[0]
    assert (goal_state.stage, effects) == (row.stage, row.effects)
    assert (goal_state.rounds, goal_state.granted) == (row.rounds, row.granted)
    assert {name: getattr(goal_state, name) for name in row.fields} == dict(row.fields)


@pytest.mark.parametrize(
    "goal", [replace(GOAL, status="draft"), GOAL], ids=["draft goal", "failed check"]
)
def test_a_stop_before_the_contract_passes_keeps_the_resume_point(goal: Goal) -> None:
    before = at_stage("fix", run("fix"), rounds=Counts(fix=1))
    state, _ = turn(before, done(overlap=OVERLAP))
    state, _ = restart(state, goal)
    if state.status == "running":  # the goal is ready, so this time its check fails
        check = state.goals[0].pending[0]
        state, _ = turn(state, replace(failed("red_line"), seq=99, effect_id=check.effect_id))
    assert state.status == "stopped"
    state, effects = resume(state)
    assert effects == (run("fix"),)


def test_a_contract_check_the_model_could_not_pass_keeps_the_resume_point() -> None:
    state, _ = turn(at_stage("fix", run("fix"), rounds=Counts(fix=1)), done(overlap=OVERLAP))
    state, _ = restart(state)
    for _attempt in range(2):  # one retry, then the model is asked
        check = state.goals[0].pending[0]
        state, _ = turn(state, replace(failed("agent_error"), seq=state.last_seq + 1,
                                       effect_id=check.effect_id))
    state, _ = choose(state, "clarify")
    state, effects = resume(state)
    assert effects == (run("fix"),)


@pytest.mark.parametrize("choice", ["reslice", "redesign"])
def test_a_rewritten_contract_is_implemented_again_with_a_fresh_allowance(choice: str) -> None:
    spent = Counts(implement=2, simplify=1, apply=1, review=3, fix=2)
    before = question("review", run("review"), spent, findings=(F1.key,))
    state, _ = turn(before, answer(RecoveryChosen, choice=choice))
    state, effects = resume(state)
    goal_state = state.goals[0]
    assert effects == (step("snapshot_scope"), run("implement"))
    assert goal_state.rounds == replace(spent, implement=3)  # no counter is reset
    assert goal_state.granted == spent
    assert (goal_state.landing, goal_state.findings, goal_state.open_counts) == (
        False, frozenset(), (),
    )


@pytest.mark.parametrize(
    ("before", "chosen", "effect", "granted"),
    [
        (question("review", run("review"), Counts(review=3)),
         answer(RecoveryChosen, choice="clarify"), run("review"), Counts(review=1)),
        (question("fix", run("fix", findings=(F1,)), Counts(review=2, fix=2)),
         answer(RecoveryChosen, choice="justified_retry", detail="one rule"),
         run("fix", findings=(F1,), detail="one rule"), Counts(fix=1)),
        (at_stage("seal",
                  replace(ASK, failure="nonconvergent", reason="diff_growth", retry=("seal", SEAL),
                          growth=True),
                  rounds=Counts(fix=2)),
         answer(RecoveryChosen, choice="justified_retry", detail="one rule"),
         run("fix", detail="d\none rule"), Counts(fix=1)),
    ],
    ids=["clarify", "a justified retry keeps its change", "so does one for growth before landing"],
)
def test_the_owner_resumes_what_the_model_could_not(
    before: FactoryState, chosen: Event, effect: Effect, granted: Counts
) -> None:
    state, _ = turn(before, chosen)
    assert state.status == "stopped"
    state, effects = resume(state)
    assert (effects, state.goals[0].granted) == ((effect,), granted)


@pytest.mark.parametrize("over_budget", [False, True], ids=["plain", "over budget"])
def test_the_owner_never_extends_the_cycle_cap(over_budget: bool) -> None:
    late = T0 + 24 * HOUR
    state, _ = turn(at_stage("review", run("review")), failed("red_line", at=late))
    # Waiting for the owner is not active time.
    state, effects = resume(state, at=late + HOUR, over_budget=over_budget)
    (asked,) = effects
    assert isinstance(asked, AskModel) and asked.reason == "cycle_cap"


def escalate(state: FactoryState, event: Event) -> FactoryState:
    """Apply `event`, finish the steps issued with it, and return once the model is asked."""
    state, _ = turn(state, event)
    while (effect := state.goals[0].pending[0]).kind != "ask_model":
        state, _ = turn(state, StepDone(seq=state.last_seq + 1, at=NOW, effect_id=effect.effect_id))
    return state


def choose(
    state: FactoryState, choice: Choice, detail: str = "", policy: Policy = DEFAULT_POLICY
) -> tuple[FactoryState, tuple[Effect, ...]]:
    ask_id = state.goals[0].pending[0].effect_id
    chosen = RecoveryChosen(
        seq=state.last_seq + 1, at=NOW, effect_id=ask_id, choice=choice, detail=detail
    )
    return turn(state, chosen, policy)


@pytest.mark.parametrize("used", [100, None], ids=["cap reached", "usage unknown"])
def test_only_the_owner_lifts_the_token_cap_and_for_the_rest_of_the_goal(used: int | None) -> None:
    before = at_stage("review", run("review"), tokens=900)
    asked, _ = turn(before, verdict("MUST_FIX", findings=(F1,), tokens=used), TOKENS)
    stopped, _ = choose(asked, "clarify", policy=TOKENS)
    _, effects = resume(stopped, policy=TOKENS)  # without the override it still fails closed
    assert [effect.kind for effect in effects] == ["ask_model"]
    state, effects = resume(stopped, policy=TOKENS, over_budget=True)
    assert effects == (run("fix", findings=(F1,)),)
    # A later stop, resolved without the flag, keeps the cap lifted.
    fix_id = state.goals[0].pending[0].effect_id
    again = replace(failed("red_line"), seq=state.last_seq + 1, effect_id=fix_id)
    state, _ = turn(state, again, TOKENS)
    _, effects = resume(state, policy=TOKENS)
    assert effects == (run("fix", findings=(F1,)),)


REPEATED = at_stage(
    "review", run("review"), findings=frozenset({F1.key}), open_counts=(1,),
    rounds=Counts(review=2, fix=1),
)


@pytest.mark.parametrize(
    ("before", "event", "resumed", "rounds", "granted"),
    [
        (REPEATED, verdict("MUST_FIX", findings=(F1,)), (run("fix", findings=(F1,)),),
         Counts(review=2, fix=2), Counts()),
        (at_stage("implement", run("implement"), rounds=Counts(implement=1)), verdict("BLOCKED"),
         (run("implement"),), Counts(implement=2), Counts()),
        (at_stage("fix", run("fix"), rounds=Counts(review=3, fix=2)), done(), (run("review"),),
         Counts(review=4, fix=2), Counts(review=1)),
        (at_stage("verify", RunGates(), rounds=Counts(fix=2)), failed("gate_failed", "1 failed"),
         (run("fix", detail="1 failed"),), Counts(fix=3), Counts(fix=1)),
        (at_stage("land", step("pr_land"), rounds=Counts(land=5)), merge("BLOCKED", "base"),
         (step("rebase"), *SEAL), Counts(land=5), Counts()),
        (at_stage("seal", FINAL, initial_net_loc=40), gates(net_loc=191), SEAL, Counts(), Counts()),
    ],
    ids=["repeated finding", "blocked run", "review cap", "no round for a gate fix", "land cap",
         "diff growth before landing"],
)
def test_an_escalation_resumes_what_it_refused(
    before: FactoryState,
    event: Event,
    resumed: tuple[Effect, ...],
    rounds: Counts,
    granted: Counts,
) -> None:
    state, _ = choose(escalate(before, event), "clarify")
    state, effects = resume(state)
    goal_state = state.goals[0]
    assert (effects, goal_state.rounds, goal_state.granted) == (resumed, rounds, granted)


def test_a_justified_retry_of_a_repeated_finding_runs_without_the_owner() -> None:
    asked = escalate(REPEATED, verdict("MUST_FIX", findings=(F1,)))
    state, effects = choose(asked, "justified_retry", "one rule for every path")
    assert effects == (run("fix", findings=(F1,), detail="one rule for every path"),)
    assert (state.status, state.goals[0].stage) == ("running", "fix")
