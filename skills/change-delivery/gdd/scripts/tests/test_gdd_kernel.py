"""`gdd_kernel.reduce`: the goal pipeline, its guards, the recovery table and the mode dial."""

from __future__ import annotations

import copy
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, TypedDict, Unpack, get_args, get_origin

import pytest
from gdd_kernel import reduce, replay
from gdd_kernel_support import (
    ASK,
    CLEANUP,
    F1,
    F2,
    F3,
    FINAL,
    GOAL,
    HOUR,
    LANDING,
    MODES,
    NOW,
    SEAL,
    SEQ,
    T0,
    Carries,
    answer,
    ask,
    assert_effects,
    at_stage,
    bare,
    done,
    failed,
    gates,
    idle,
    merge,
    notice,
    run,
    step,
    stop,
    tell,
    verdict,
)
from gdd_kernel_types import (
    DEFAULT_POLICY,
    NOTIFICATIONS,
    Action,
    AgentStage,
    Approved,
    AskModel,
    Blocker,
    Choice,
    ContractOk,
    Counts,
    Dispatch,
    Effect,
    Event,
    Failed,
    FailureClass,
    FactoryState,
    Finding,
    GatesPassed,
    Goal,
    GoalLanded,
    GoalStarted,
    GoalState,
    Increment,
    KernelError,
    MergeOutcome,
    MergeVerdict,
    Mode,
    NoReadyGoal,
    OperatorResolved,
    PipelineStage,
    Policy,
    RecoveryChosen,
    ResetDone,
    RunDone,
    RunGates,
    SimplifyRule,
    Step,
    StepDone,
)


@dataclass(frozen=True)
class Row:
    name: str
    before: FactoryState
    event: Event
    stage: PipelineStage
    effects: tuple[Effect, ...]
    fields: Mapping[str, object] = field(default_factory=dict)  # more `GoalState` fields to check
    policy: Policy = DEFAULT_POLICY
    lands: bool = False  # `supervised` parks here


IMPLEMENT = at_stage("implement", run("implement"), rounds=Counts(implement=1))
CONTRACT = at_stage("contract", step("check_contract"))
VERIFY = at_stage("verify", RunGates(), rounds=Counts(implement=1))
REVIEW = at_stage("review", run("review"), rounds=Counts(review=1))
LAND = at_stage("land", step("pr_land"))
PUSH = at_stage("land", *LANDING)
RESET = at_stage("reset", *CLEANUP, merged=True)
ASKING = at_stage("review", ASK)
ASKING_REVIEW = at_stage(
    "review",
    replace(ASK, retry=("review", (run("review"),))),
    rounds=Counts(review=1),
)
ASKING_AT_CAP = at_stage(
    "review", replace(ASK, retry=("review", (run("review"),))), rounds=Counts(review=3)
)
POLL = step("pr_land", wait_s=60.0)
ORACLE_GOAL = replace(GOAL, requires_oracle=True)
FALLBACKS = Policy(fallbacks=Counts(implement=2))
TOKENS = Policy(token_cap=1000)
ROOMY = Policy(caps=Counts(5, 5, 5, 5, 5, 5))
GREW_AT_SEAL = replace(
    ask("nonconvergent", "diff_growth", "d"), retry=("seal", SEAL), growth=True
)


def over(failure: FailureClass, *actions: Action) -> Policy:
    return Policy(recovery={failure: actions})


def simplify_row(
    name: str,
    event: GatesPassed,
    reason: str,
    *,
    override: SimplifyRule | None = None,
    policy: Policy = DEFAULT_POLICY,
) -> Row:
    """A verify-stage row: `reason` is why the simplify pass is skipped."""
    stage: AgentStage = "review" if reason else "simplify"
    before = at_stage("verify", RunGates(), simplify=override)
    rounds = Counts().bump(stage)
    return Row(
        name, before, event, stage, (step("commit"), run(stage)),
        {"skipped_simplify": reason, "rounds": rounds}, policy,
    )


TRANSITIONS = [
    # Factory and contract.
    Row("start a ready goal", FactoryState(), tell(GoalStarted, goal=GOAL), "contract",
        (step("check_contract"),)),
    Row("start from drained", FactoryState(status="drained"), tell(GoalStarted, goal=GOAL),
        "contract", (step("check_contract"),)),
    Row("start a goal that is not ready", FactoryState(),
        tell(GoalStarted, goal=replace(GOAL, status="draft")), "stopped",
        (stop("contract_invalid", "not_ready"),)),
    Row("start an archived goal", FactoryState(),
        tell(GoalStarted, goal=replace(GOAL, path="docs/goals/archive/0001-first.md")), "stopped",
        (stop("contract_invalid", "not_ready"),)),
    Row("restart keeps rounds and skips the wait",
        idle("queued", rounds=Counts(implement=1), waiting_since=T0 + 10),
        tell(GoalStarted, goal=GOAL), "contract", (step("check_contract"),),
        {"rounds": Counts(implement=1), "waited": 50.0}),
    Row("contract ok", CONTRACT, answer(ContractOk), "implement",
        (step("snapshot_scope"), run("implement")), {"rounds": Counts(implement=1)}),
    Row("contract keeps its simplify override", CONTRACT, answer(ContractOk, simplify="required"),
        "implement", (step("snapshot_scope"), run("implement")), {"simplify": "required"}),
    Row("contract budget over 24h",
        at_stage("contract", step("check_contract"), goal=replace(GOAL, cycle_budget_hours=36.0)),
        answer(ContractOk), "stopped",
        (stop("contract_invalid", "budget_over_cap"),)),
    Row("a budget of exactly 24h is allowed",
        at_stage("contract", step("check_contract"), goal=replace(GOAL, cycle_budget_hours=24.0)),
        answer(ContractOk), "implement", (step("snapshot_scope"), run("implement"))),
    Row("a required oracle that is not frozen",
        at_stage("contract", step("check_contract"), goal=ORACLE_GOAL), answer(ContractOk),
        "stopped", (stop("contract_invalid", "oracle_not_frozen"),)),
    Row("a required oracle that is frozen",
        at_stage("contract", step("check_contract"), goal=ORACLE_GOAL),
        answer(ContractOk, oracle_frozen=True), "implement",
        (step("snapshot_scope"), run("implement"))),
    Row("24h of active work", CONTRACT, answer(ContractOk, at=T0 + 24 * HOUR), "contract",
        (step("snapshot_scope"), ask("cap_reached", "cycle_cap"))),
    Row("waiting time is not active time", at_stage("contract", step("check_contract"), waited=HOUR),
        answer(ContractOk, at=T0 + 24 * HOUR), "implement",
        (step("snapshot_scope"), run("implement"))),
    # Implement, and verdicts any stage can return.
    Row("implement done", IMPLEMENT, done(), "verify", (RunGates(),)),
    Row("work outside the scope", IMPLEMENT, done(overlap=("src/x.py",)), "stopped",
        (stop("red_line", "out_of_scope"),)),
    Row("blocked run", IMPLEMENT, verdict("BLOCKED", summary="no fixture"), "implement",
        (ask("nonconvergent", "blocked"),)),
    Row("decision needed", IMPLEMENT, verdict("DECISION_NEEDED", summary="which API?"), "stopped",
        (stop("contract_invalid", "decision_needed"),)),
    Row("a verdict the stage cannot give", IMPLEMENT, verdict("APPROVE"), "implement",
        (run("implement", detail=Carries("APPROVE")),),
        {"rounds": Counts(implement=2), "tried": ("retry",)}),
    # Verify and the simplify skip rule.
    simplify_row("30 substantive lines", gates(30), ""),
    simplify_row("29 substantive lines", gates(29), "sub-threshold"),
    simplify_row("docs only", gates(500, human_code=False), "docs-only"),
    simplify_row("mechanical", gates(500, mechanical=True), "mechanical"),
    simplify_row("required by the contract outranks a skip", gates(1, human_code=False), "",
                 override="required"),
    simplify_row("required by the profile outranks the contract", gates(1), "", override=500,
                 policy=Policy(simplify="required")),
    simplify_row("contract threshold", gates(50), "sub-threshold", override=100),
    simplify_row("profile threshold", gates(50), "sub-threshold", policy=Policy(simplify=100)),
    Row("gates saw work outside the scope", VERIFY, gates(overlap=("a.py", "b.py")), "stopped",
        (stop("red_line", "out_of_scope"),)),
    # Simplify and apply.
    Row("simplify findings go to apply",
        at_stage("simplify", run("simplify"), rounds=Counts(simplify=1)), done(findings=(F1,)),
        "apply", (run("apply", findings=(F1,)),), {"rounds": Counts(simplify=1, apply=1)}),
    Row("simplify found nothing", at_stage("simplify", run("simplify")), done(), "review",
        (run("review"),)),
    Row("apply done", at_stage("apply", run("apply")), done(), "review",
        (step("commit"), run("review"))),
    # Review and fix.
    Row("approve", REVIEW, verdict("APPROVE"), "seal", SEAL),
    Row("must fix", REVIEW, verdict("MUST_FIX", findings=(F1,)), "fix",
        (run("fix", findings=(F1,)),),
        {"findings": frozenset({F1.key}), "open_counts": (1,), "rounds": Counts(review=1, fix=1)}),
    Row("approval ends the compared reviews",
        at_stage("review", run("review"), findings=frozenset({F1.key}), open_counts=(1,)),
        verdict("APPROVE"), "seal", SEAL, {"findings": frozenset(), "open_counts": ()}),
    Row("a review fix is reviewed after an earlier gate fix",
        at_stage("review", run("review"), fix_returns="verify"),
        verdict("MUST_FIX", findings=(F1,)), "fix", (run("fix", findings=(F1,)),),
        {"fix_returns": "review"}),
    Row("must fix without findings", REVIEW, verdict("MUST_FIX"), "review",
        (run("review", detail=Carries("MUST_FIX")),)),
    Row("a review cannot say done", REVIEW, done(), "review",
        (run("review", detail=Carries("DONE")),)),
    Row("repeated finding",
        at_stage("review", run("review"), findings=frozenset({F1.key}), open_counts=(1,)),
        verdict("MUST_FIX", findings=(F1,)), "review",
        (ask("nonconvergent", "repeated_findings"),)),
    Row("a stall that also grew keeps both signals",
        at_stage("review", run("review"), findings=frozenset({F1.key}), initial_net_loc=400),
        verdict("MUST_FIX", findings=(F1,), net_loc=601), "review",
        (replace(ask("nonconvergent", "repeated_findings"), growth=True),)),
    Row("findings not dropping over two fix rounds",
        at_stage("review", run("review"), open_counts=(2, 2)),
        verdict("MUST_FIX", findings=(F1, F2)), "review",
        (ask("nonconvergent", "findings_not_dropping"),),
        policy=ROOMY),
    Row("findings dropping",
        at_stage("review", run("review"), open_counts=(3, 2), rounds=Counts(review=3, fix=2)),
        verdict("MUST_FIX", findings=(F1, F2)), "fix", (run("fix", findings=(F1, F2)),),
        policy=ROOMY),
    Row("the second fix round runs",
        at_stage("review", run("review"), rounds=Counts(review=2, fix=1)),
        verdict("MUST_FIX", findings=(F3,)), "fix", (run("fix", findings=(F3,)),),
        {"rounds": Counts(review=2, fix=2)}),
    Row("fix round cap",
        at_stage("review", run("review"), rounds=Counts(review=3, fix=2)),
        verdict("MUST_FIX", findings=(F3,)), "review",
        (ask("cap_reached", "round_cap"),)),
    Row("retried reviews leave no round for a fix",
        at_stage("review", run("review"), rounds=Counts(review=3, fix=1)),
        verdict("MUST_FIX", findings=(F3,)), "review",
        (ask("cap_reached", "unreviewable_fix"),)),
    Row("fix done", at_stage("fix", run("fix"), rounds=Counts(review=2, fix=2)), done(), "review",
        (step("commit"), run("review")), {"rounds": Counts(review=3, fix=2)}),
    Row("review round cap", at_stage("fix", run("fix"), rounds=Counts(review=3, fix=2)), done(),
        "fix", (step("commit"), ask("cap_reached", "round_cap"))),
    Row("a gate fix re-verifies", at_stage("fix", run("fix"), fix_returns="verify"), done(),
        "verify", (RunGates(),)),
    Row("a landing fix seals again", at_stage("fix", run("fix"), fix_returns="seal", landing=True),
        done(), "seal", SEAL),
    # Seal, land and reset.
    Row("final gates pass", at_stage("seal", FINAL), gates(), "land", LANDING, lands=True),
    Row("merged", LAND, merge("MERGE-OK"), "reset", CLEANUP, {"merged": True}),
    Row("a queued merge is polled again", LAND, merge("MERGE-QUEUED"), "land", (POLL,),
        {"waiting_since": NOW, "rounds": Counts()}),
    Row("pending checks are polled again", LAND, merge("BLOCKED", "pending"), "land", (POLL,),
        {"waiting_since": NOW}),
    Row("a red base stops the line", LAND, merge("BLOCKED", "base_red"), "land",
        (notice("base_red"), POLL), {"waiting_since": None, "rounds": Counts()}),
    Row("a red base at the cycle cap", LAND,
        replace(merge("BLOCKED", "base_red"), at=T0 + 24 * HOUR), "land",
        (notice("base_red"), ask("cap_reached", "cycle_cap"))),
    Row("a red base waits before anything is fixed", LAND,
        merge("BLOCKED", "base_red", "thread", "other"), "land",
        (notice("base_red"), POLL)),
    Row("base behind", LAND, merge("BLOCKED", "base"), "seal", (step("rebase"), *SEAL),
        {"landing": True, "rounds": Counts(land=1)}),
    Row("base behind with an open thread", LAND, merge("BLOCKED", "thread", "base"), "seal",
        (step("rebase"), *SEAL)),
    Row("open thread", LAND, merge("BLOCKED", "thread", detail="T1: rename"), "fix",
        (run("fix", detail=Carries("T1: rename")),),
        {"fix_returns": "seal", "rounds": Counts(land=1)}),
    Row("blocking review", LAND, merge("BLOCKED", "review", "pending"), "fix",
        (run("fix", detail=Carries("review")),)),
    Row("failed checks", LAND, merge("BLOCKED", "checks"), "fix",
        (run("fix", detail=Carries("checks")),)),
    Row("unverified gates", LAND, merge("BLOCKED", "gates"), "seal", SEAL),
    Row("unfixable refusal", LAND, merge("BLOCKED", "base", "other"), "land",
        (ask("merge_blocked", "merge_refused"),)),
    Row("refusal without a reason", LAND, merge("BLOCKED"), "land",
        (ask("merge_blocked", "merge_refused"),)),
    Row("land round cap", at_stage("land", step("pr_land"), rounds=Counts(land=5)),
        merge("BLOCKED", "base"), "land",
        (ask("cap_reached", "round_cap"),)),
    Row("a landing fix does not need an authoring fix round",
        at_stage("land", step("pr_land"), rounds=Counts(fix=2)), merge("BLOCKED", "thread"),
        "fix", (run("fix", detail=Carries("thread")),), {"rounds": Counts(fix=2, land=1)}),
    Row("no land round for a landing fix",
        at_stage("land", step("pr_land"), rounds=Counts(land=5)), merge("BLOCKED", "thread"),
        "land", (ask("cap_reached", "round_cap"),)),
    Row("reset done", at_stage("reset", step("reset_branch"), merged=True), answer(ResetDone),
        "completed", (GoalLanded(),)),
    # Diff growth: measured from the implementation, checked before a fix and before landing.
    Row("growth is measured from the implementation",
        at_stage("implement", run("implement"), growth_retried=True), done(net_loc=120), "verify",
        (RunGates(),), {"initial_net_loc": 120, "growth_retried": False}),
    Row("a fix loop that outgrows the implementation",
        at_stage("review", run("review"), initial_net_loc=400),
        verdict("MUST_FIX", findings=(F1,), net_loc=601), "review",
        (replace(ask("nonconvergent", "diff_growth"), growth=True),), {"initial_net_loc": 601}),
    Row("growth under the ratio is fixed", at_stage("review", run("review"), initial_net_loc=400),
        verdict("MUST_FIX", findings=(F1,), net_loc=600), "fix", (run("fix", findings=(F1,)),),
        {"initial_net_loc": 400}),
    Row("a grown diff does not land", at_stage("seal", FINAL, initial_net_loc=40),
        gates(net_loc=191), "seal",
        (replace(ask("nonconvergent", "diff_growth"), growth=True),),
        {"initial_net_loc": 191}),
    Row("growth under the floor lands", at_stage("seal", FINAL, initial_net_loc=40),
        gates(net_loc=190), "land", LANDING, lands=True),
    # The run plan's token cap, over the usage the runs report.
    Row("the token cap counts the finished run",
        at_stage("review", run("review"), tokens=900),
        verdict("MUST_FIX", findings=(F1,), tokens=100), "review",
        (ask("cap_reached", "token_cap"),), policy=TOKENS),
    Row("under the token cap the fix runs", at_stage("review", run("review"), tokens=900),
        verdict("MUST_FIX", findings=(F1,), tokens=99), "fix", (run("fix", findings=(F1,)),),
        {"tokens": 999}, policy=TOKENS),
    Row("a run of unknown usage stops dispatch under a token cap", REVIEW,
        verdict("MUST_FIX", findings=(F1,)), "review",
        (ask("cap_reached", "usage_unknown"),), policy=TOKENS),
    Row("a failed run counts its usage", IMPLEMENT, failed("agent_error", tokens=1200),
        "implement", (ask("cap_reached", "token_cap"),),
        policy=TOKENS),
    # Stops and the model's choice.
    Row("operator resolves a stop", at_stage("stopped", failure="red_line", waiting_since=T0),
        tell(OperatorResolved, goal_id="0001"), "queued", (), {"failure": None}),
    Row("operator resolves a stop after the merge", at_stage("stopped", merged=True),
        tell(OperatorResolved, goal_id="0001"), "completed", (GoalLanded(),)),
    Row("the model abandons", ASKING, answer(RecoveryChosen, choice="abandon"), "dropped",
        (notice("abandoned"),),
        {"choice": "abandon", "failure": "cap_reached"}),
    Row("the model reslices", ASKING_REVIEW, answer(RecoveryChosen, choice="reslice"), "stopped",
        (stop("contract_invalid", "model_choice"),),
        {"choice": "reslice", "resume_at": None}),
    Row("the model redesigns", ASKING_REVIEW, answer(RecoveryChosen, choice="redesign"),
        "stopped", (stop("contract_invalid", "model_choice"),),
        {"choice": "redesign", "resume_at": None}),
    Row("the model wants the contract clarified", ASKING_REVIEW,
        answer(RecoveryChosen, choice="clarify"), "stopped",
        (stop("contract_invalid", "model_choice"),),
        {"choice": "clarify", "resume_at": ("review", (run("review"),))}),
    Row("a justified retry runs again", ASKING_REVIEW,
        answer(RecoveryChosen, choice="justified_retry", detail="one rule for both paths"),
        "review", (run("review", detail="one rule for both paths"),),
        {"rounds": Counts(review=2)}),
    Row("a justified retry past a cap needs the owner", ASKING_AT_CAP,
        answer(RecoveryChosen, choice="justified_retry", detail="one rule"), "stopped",
        (stop("contract_invalid", "model_choice"),), {"rounds": Counts(review=3)}),
    Row("a retry that names no change needs the owner", ASKING_REVIEW,
        answer(RecoveryChosen, choice="justified_retry"), "stopped",
        (stop("contract_invalid", "model_choice"),)),
    Row("a blank change is no change", ASKING_REVIEW,
        answer(RecoveryChosen, choice="justified_retry", detail=" \n"), "stopped",
        (stop("contract_invalid", "model_choice"),)),
    Row("growth before landing is retried as a fix", at_stage("seal", GREW_AT_SEAL),
        answer(RecoveryChosen, choice="justified_retry", detail="one rule"), "fix",
        (run("fix", detail="d\none rule"),), {"fix_returns": "review", "growth_retried": True}),
    Row("that fix returns to landing after a refused merge",
        at_stage("seal", GREW_AT_SEAL, landing=True),
        answer(RecoveryChosen, choice="justified_retry", detail="one rule"), "fix",
        (run("fix", detail="d\none rule"),), {"fix_returns": "seal", "rounds": Counts(land=1)}),
    Row("a second growth stop in the spell takes no justified retry",
        at_stage("review", replace(ASK, retry=("fix", (run("fix"),)), growth=True,
                                   justifiable=False)),
        answer(RecoveryChosen, choice="justified_retry", detail="one rule"), "stopped",
        (stop("contract_invalid", "model_choice"),),
        {"resume_at": ("fix", (run("fix"),))}),
]

RECOVERY = [
    Row("timeout resumes the session", IMPLEMENT, failed("timeout", session_id="s1"), "implement",
        (run("implement", resume="s1"),), {"rounds": Counts(implement=2), "tried": ("resume",)}),
    Row("interrupted resumes the session", IMPLEMENT, failed("interrupted", session_id="s1"),
        "implement", (run("implement", resume="s1"),)),
    Row("timeout without a session retries", IMPLEMENT, failed("timeout", "max_time"), "implement",
        (run("implement", detail="max_time"),), {"tried": ("retry",)}),
    Row("a resume counts as a round",
        at_stage("implement", run("implement", resume="s1"), rounds=Counts(implement=2),
                 tried=("resume",)),
        failed("timeout", session_id="s1"), "implement",
        (ask("cap_reached", "round_cap"),)),
    Row("after one resume, retry",
        at_stage("implement", run("implement"), tried=("resume",)),
        failed("timeout", "max_time", session_id="s1"), "implement",
        (run("implement", detail="max_time"),), {"tried": ("resume", "retry")}),
    Row("after resume and retry, escalate",
        at_stage("implement", run("implement"), tried=("resume", "retry")),
        failed("interrupted", "host died", session_id="s1"), "implement",
        (ask("cap_reached", "recovery_used_up"),)),
    Row("provider falls back without a round", IMPLEMENT, failed("provider"), "implement",
        (run("implement", route=0),), {"rounds": Counts(implement=1), "route": 1},
        policy=FALLBACKS),
    Row("provider takes the next route",
        at_stage("implement", run("implement", route=0), route=1, tried=("fallback",)),
        failed("provider"), "implement", (run("implement", route=1),), {"route": 2},
        policy=FALLBACKS),
    Row("provider waits once the routes are used",
        at_stage("implement", run("implement", route=1), route=2, tried=("fallback", "fallback")),
        failed("provider"), "implement", (run("implement", route=1, wait_s=300.0),),
        policy=FALLBACKS),
    Row("provider without fallbacks waits", IMPLEMENT, failed("provider"), "implement",
        (run("implement", wait_s=300.0),),
        {"rounds": Counts(implement=1), "tried": ("wait_retry",)}),
    Row("provider after the wait escalates",
        at_stage("implement", run("implement"), tried=("wait_retry",)), failed("provider", "429"),
        "implement", (ask("cap_reached", "recovery_used_up"),)),
    Row("agent error retries with the error", IMPLEMENT, failed("agent_error", "boom"),
        "implement", (run("implement", detail="boom"),), {"rounds": Counts(implement=2)}),
    Row("agent error twice", at_stage("implement", run("implement"), tried=("retry",)),
        failed("agent_error", "boom"), "implement",
        (ask("cap_reached", "recovery_used_up"),)),
    Row("invalid result appends the error",
        at_stage("implement", run("implement", detail="earlier")),
        failed("invalid_result", "$.verdict"), "implement",
        (run("implement", detail="earlier\n$.verdict"),)),
    Row("gates fail after implement", VERIFY, failed("gate_failed", "1 failed"), "fix",
        (run("fix", detail="1 failed"),),
        {"fix_returns": "verify", "rounds": Counts(implement=1, fix=1)}),
    Row("gates fail with no fix round left",
        at_stage("verify", RunGates(), rounds=Counts(fix=2)), failed("gate_failed"), "verify",
        (ask("cap_reached", "round_cap"),)),
    Row("final gates fail", at_stage("seal", FINAL), failed("gate_failed", "lint"), "fix",
        (run("fix", detail="lint"),), {"fix_returns": "review"}),
    Row("final gates fail while landing", at_stage("seal", FINAL, landing=True),
        failed("gate_failed"), "fix", (run("fix"),), {"fix_returns": "seal"}),
    Row("seal gates fail", at_stage("seal", *SEAL), failed("gate_failed"), "fix", (run("fix"),)),
    Row("push gates fail", PUSH, failed("gate_failed"), "fix", (run("fix"),),
        {"fix_returns": "review"}),
    Row("a retried landing fix spends a land round",
        at_stage("fix", run("fix"), fix_returns="seal", landing=True,
                 rounds=Counts(fix=2, land=1)),
        failed("agent_error"), "fix", (run("fix"),), {"rounds": Counts(fix=2, land=2)}),
    Row("merge blocked as a failure", LAND, failed("merge_blocked", "protected"), "land",
        (ask("merge_blocked", "effect_failed"),)),
    Row("cap reached asks the model", IMPLEMENT, failed("cap_reached", "token cap"), "implement",
        (ask("cap_reached", "effect_failed"),)),
    Row("nonconvergence asks the model", IMPLEMENT, failed("nonconvergent", "oracle"),
        "implement", (ask("nonconvergent", "effect_failed"),)),
    Row("red line stops", IMPLEMENT, failed("red_line", "force push"), "stopped",
        (stop("red_line", "effect_failed"),)),
    Row("broken contract stops", CONTRACT, failed("contract_invalid", "no proof"), "stopped",
        (stop("contract_invalid", "effect_failed"),)),
    Row("a failed step runs again with the rest", PUSH, failed("agent_error"), "land", LANDING,
        {"tried": ("retry",), "unmetered_runs": 0}, policy=TOKENS),
    Row("a step waits out the provider", PUSH, failed("provider"), "land",
        (step("push", wait_s=300.0), step("open_pr"), step("pr_land"))),
    Row("a step that fails again escalates", at_stage("land", *LANDING, tried=("retry",)),
        failed("agent_error"), "land",
        (ask("cap_reached", "recovery_used_up"),)),
    Row("gates that did not launch run again", VERIFY, failed("agent_error"), "verify",
        (RunGates(),)),
    # A run plan reorders or drops actions, or asks the model instead.
    Row("plan skips resume", IMPLEMENT, failed("timeout", session_id="s1"), "implement",
        (run("implement"),), policy=over("timeout", "retry")),
    Row("plan asks on timeout", IMPLEMENT, failed("timeout", "max_time"), "implement",
        (ask("timeout", "effect_failed"),), policy=over("timeout", "ask_model")),
    Row("plan asks on a failed gate", VERIFY, failed("gate_failed", "x"), "verify",
        (ask("gate_failed", "effect_failed"),), policy=over("gate_failed", "ask_model")),
    Row("plan asks on a refused merge", LAND, merge("BLOCKED", "base"), "land",
        (ask("merge_blocked", "merge_refused"),),
        policy=over("merge_blocked", "ask_model")),
    # The model call itself fails.
    Row("a failed choice is asked again", ASKING, failed("agent_error"), "review", (ASK,),
        {"tried": ("retry",)}),
    Row("a choice that fails twice drops the goal",
        at_stage("review", ASK, tried=("retry",)), failed("invalid_result"), "dropped",
        (notice("ask_failed"),),
        {"choice": "abandon", "failure": "cap_reached"}),
    Row("asking waits out the provider", at_stage("review", ASK, tried=("retry",)),
        failed("provider"), "review", (replace(ASK, wait_s=300.0),)),
    Row("a provider outage ends at the cycle cap", at_stage("review", ASK, tried=("retry",)),
        failed("provider", at=T0 + 25 * HOUR), "dropped",
        (notice("ask_failed"),), {"choice": "abandon"}),
    # After the merge there is nothing to reslice: the owner cleans up.
    Row("cleanup runs again", RESET, failed("agent_error"), "reset", CLEANUP),
    Row("cleanup that keeps failing stops",
        at_stage("reset", *CLEANUP, merged=True, tried=("retry",)),
        failed("agent_error", "locked"), "stopped",
        (stop("red_line", "cleanup_failed"),)),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("row", TRANSITIONS + RECOVERY, ids=lambda row: row.name)
def test_transition(row: Row, mode: Mode) -> None:
    state, effects = reduce(row.before, row.event, row.policy, mode)
    goal_state = state.goals[0]
    assert goal_state.stage == row.stage
    assert {name: getattr(goal_state, name) for name in row.fields} == dict(row.fields)
    assert state.last_seq == SEQ + 1
    ended = row.stage in ("queued", "completed", "dropped")
    status = "idle" if ended else "stopped" if row.stage == "stopped" else "running"
    assert (state.status, state.current) == (status, None if ended else "0001")
    # Notifications have no outcome and are never parked; they lead their batch.
    told = tuple(e for e in row.effects if isinstance(e, NOTIFICATIONS))
    awaited = tuple(e for e in row.effects if not isinstance(e, NOTIFICATIONS))
    parks = bool(awaited) and (mode == "manual" or (mode == "supervised" and row.lands))
    assert goal_state.parked is parks
    assert_effects(effects, told if parks else row.effects)
    if parks:
        assert_effects(goal_state.pending, awaited)
    else:
        assert goal_state.pending == tuple(e for e in effects if not isinstance(e, NOTIFICATIONS))
    issued = (*effects, *goal_state.pending) if parks else effects
    assert [e.effect_id for e in issued] == [f"{SEQ + 1}.{i}" for i in range(len(issued))]
    assert {e.goal_id for e in issued} <= {"0001"}


@pytest.mark.parametrize(
    ("before", "left"), [(PUSH, LANDING[1:]), (RESET, CLEANUP[1:])], ids=["push", "close"]
)
@pytest.mark.parametrize("mode", MODES)
def test_a_finished_step_leaves_the_rest_of_its_batch(
    before: FactoryState, left: tuple[Effect, ...], mode: Mode
) -> None:
    state, effects = reduce(before, answer(StepDone), DEFAULT_POLICY, mode)
    goal_state = state.goals[0]
    assert effects == ()
    assert bare(goal_state.pending) == left
    assert goal_state.parked is (mode == "manual")  # `manual` parks before the next one


@pytest.mark.parametrize("mode", MODES)
def test_a_merge_poll_is_a_new_effect_with_one_outcome(mode: Mode) -> None:
    state, effects = reduce(LAND, merge("MERGE-QUEUED"), DEFAULT_POLICY, mode)
    poll = state.goals[0].pending[0]
    assert (poll.kind, poll.effect_id, poll.wait_s) == ("pr_land", f"{SEQ + 1}.0", 60.0)
    assert bare(effects) == (() if mode == "manual" else (POLL,))
    again = MergeVerdict(seq=SEQ + 2, at=NOW, effect_id=f"{SEQ}.0", verdict="MERGE-OK")
    with pytest.raises(KernelError, match="does not answer"):  # the first id is answered
        reduce(state, again, DEFAULT_POLICY, mode)
    approved_at, seq = NOW + HOUR, SEQ + 2
    if mode == "manual":
        state, effects = reduce(
            state, Approved(seq=seq, at=approved_at, goal_id="0001"), DEFAULT_POLICY, mode
        )
        assert bare(effects) == (POLL,)
        seq += 1
    merged = MergeVerdict(seq=seq, at=NOW + 2 * HOUR, effect_id=poll.effect_id, verdict="MERGE-OK")
    goal_state = reduce(state, merged, DEFAULT_POLICY, mode)[0].goals[0]
    # Polling is not active time, and time parked while polling is counted only once.
    assert (goal_state.stage, goal_state.waited) == ("reset", 2 * HOUR)


def test_a_red_base_is_reported_once_until_it_has_been_green() -> None:
    state, told = LAND, []
    for blocker in ("base_red", "base_red", "pending", "base_red"):
        poll = state.goals[0].pending[0]
        event = MergeVerdict(
            seq=state.last_seq + 1, at=NOW, effect_id=poll.effect_id, verdict="BLOCKED",
            blockers=(blocker,),
        )
        state, effects = reduce(state, event, DEFAULT_POLICY, "auto")
        told.append("notice" in [effect.kind for effect in effects])
    assert told == [True, False, False, True]


def test_no_ready_goal_drains_the_factory() -> None:
    state, effects = reduce(FactoryState(), tell(NoReadyGoal), DEFAULT_POLICY, "auto")
    assert (state.status, effects) == ("drained", ())


def drive(state: FactoryState, event: Event, mode: Mode) -> tuple[GoalState, tuple[Effect, ...]]:
    state, effects = reduce(state, event, DEFAULT_POLICY, mode)
    return state.goals[0], bare(effects)


def follow(state: FactoryState, *events: Event) -> tuple[FactoryState, tuple[Effect, ...]]:
    """Apply `events` in order, each as the answer to the next pending effect, with roomy caps."""
    effects: tuple[Effect, ...] = ()
    for event in events:
        pending = state.goals[0].pending[0]
        answered = replace(event, seq=state.last_seq + 1, effect_id=pending.effect_id)
        state, effects = reduce(state, answered, ROOMY, "auto")
    return state, bare(effects)


def fix_round(net_loc: int, *findings: Finding) -> tuple[Event, ...]:
    """A fix that leaves `net_loc` lines, its commit, and the review that asks for `findings`."""
    review = verdict("MUST_FIX", findings=findings, net_loc=net_loc)
    return done(net_loc=net_loc), answer(StepDone), review


# implement (400 lines), gates, commit, review, fix (601 lines), commit, review.
GREW_IN_A_FIX = (
    done(net_loc=400), gates(5, net_loc=400), answer(StepDone),
    verdict("MUST_FIX", findings=(F1, F2), net_loc=400), *fix_round(601, F3),
)


def test_growth_left_by_a_fix_run_asks_the_model() -> None:
    _, effects = follow(IMPLEMENT, *GREW_IN_A_FIX)
    assert_effects(effects, (replace(ask("nonconvergent", "diff_growth"), growth=True),))


@pytest.mark.parametrize(
    ("rounds", "justifiable"),
    [(fix_round(1000, F1, F2), False), ((*fix_round(610, F1, F2), *fix_round(1000, F3)), True)],
    ids=["the retried fix grew again", "a check passed in between"],
)
def test_each_growth_spell_takes_one_justified_retry(
    rounds: tuple[Event, ...], justifiable: bool
) -> None:
    asked, _ = follow(IMPLEMENT, *GREW_IN_A_FIX)
    retry = answer(RecoveryChosen, choice="justified_retry", detail="one rule")
    state, effects = follow(asked, retry)
    assert effects == (run("fix", findings=(F3,), detail="one rule"),)
    _, effects = follow(state, *rounds)
    grew = replace(ask("nonconvergent", "diff_growth"), growth=True, justifiable=justifiable)
    assert_effects(effects, (grew,))


def test_manual_approves_one_effect_at_a_time() -> None:
    state, effects = reduce(CONTRACT, answer(ContractOk), DEFAULT_POLICY, "manual")
    assert effects == ()
    state, effects = reduce(
        state, Approved(seq=12, at=NOW + HOUR, goal_id="0001"), DEFAULT_POLICY, "manual"
    )
    assert bare(effects) == (step("snapshot_scope"),)
    assert state.goals[0].waited == HOUR
    state, effects = reduce(
        state, StepDone(seq=13, at=NOW + HOUR, effect_id="11.0"), DEFAULT_POLICY, "manual"
    )
    assert effects == () and state.goals[0].parked
    state, effects = reduce(
        state, Approved(seq=14, at=NOW + HOUR, goal_id="0001"), DEFAULT_POLICY, "manual"
    )
    assert bare(effects) == (run("implement"),)


def test_a_stricter_mode_takes_the_outcome_of_an_effect_that_already_ran() -> None:
    state, _ = reduce(CONTRACT, answer(ContractOk), DEFAULT_POLICY, "auto")
    goal_state, effects = drive(state, StepDone(seq=12, at=NOW, effect_id="11.0"), "manual")
    assert effects == () and goal_state.parked
    parked, _ = reduce(CONTRACT, answer(ContractOk), DEFAULT_POLICY, "manual")
    goal_state, effects = drive(parked, StepDone(seq=12, at=NOW, effect_id="11.0"), "auto")
    assert bare(goal_state.pending) == (run("implement"),) and not goal_state.parked


def test_supervised_approval_releases_the_whole_landing() -> None:
    state, effects = reduce(at_stage("seal", FINAL), gates(), DEFAULT_POLICY, "supervised")
    assert effects == ()
    approved = Approved(seq=12, at=NOW, goal_id="0001")
    goal_state, effects = drive(state, approved, "supervised")
    assert effects == LANDING and not goal_state.parked


@pytest.mark.parametrize(
    ("before", "event", "message"),
    [
        (IMPLEMENT, RunDone(seq=SEQ, at=NOW, effect_id="10.0", verdict="DONE", net_loc=0),
         "seq 10 is not"),
        (IMPLEMENT, done(effect=1), r"effect '10.1' does not answer .*dispatch 10.0"),
        (PUSH, merge("MERGE-OK", effect=2), r"\(land, merge_verdict\).*push 10.0"),
        (at_stage("verify", step("commit")), failed("gate_failed"),
         r"\(verify, failed\): gate_failed cannot answer commit"),
        (idle("completed"), tell(GoalStarted, goal=GOAL), r"goal 0001 already ran \(completed\)"),
        (idle("dropped"), tell(GoalStarted, goal=GOAL), r"goal 0001 already ran \(dropped\)"),
        (at_stage("stopped"), tell(OperatorResolved, goal_id="0002"), "goal 0002 is not stopped"),
        (at_stage("land", step("push"), parked=True), tell(Approved, goal_id="0002"),
         r"\(land, approved\)"),
        (IMPLEMENT, tell(Approved, goal_id="0001"), r"\(implement, approved\)"),
    ],
    ids=["replayed seq", "unknown effect", "out of order", "gate_failed on a commit",
         "completed goal", "dropped goal", "another goal resolved", "another goal approved",
         "approval of a goal that is not parked"],
)
def test_rejected_events(before: FactoryState, event: Event, message: str) -> None:
    with pytest.raises(KernelError, match=message):
        reduce(before, event, DEFAULT_POLICY, "auto")


def members(alias: object) -> list:
    """Every class or literal value of a `type` alias, through nested aliases, in order."""
    value = getattr(alias, "__value__", alias)
    if get_origin(value) is Literal:
        return list(get_args(value))
    parts = get_args(value)
    return [item for part in parts for item in members(part)] if parts else [value]


# (stage, probe state, the event kinds it takes). Every other pair must be a named error.
PROBES: list[tuple[str, FactoryState, set[str]]] = [
    ("idle", FactoryState(last_seq=SEQ), {"goal_started", "no_ready_goal"}),
    ("drained", FactoryState(status="drained", last_seq=SEQ), {"goal_started", "no_ready_goal"}),
    ("stopped", at_stage("stopped"), {"operator_resolved"}),
    ("land", at_stage("land", step("push"), parked=True), {"approved", "step_done", "failed"}),
    ("contract", CONTRACT, {"contract_ok", "failed"}),
    ("implement", at_stage("implement", step("snapshot_scope")), {"step_done", "failed"}),
    ("implement", IMPLEMENT, {"run_done", "failed"}),
    ("verify", VERIFY, {"gates_passed", "failed"}),
    ("simplify", at_stage("simplify", run("simplify")), {"run_done", "failed"}),
    ("apply", at_stage("apply", run("apply")), {"run_done", "failed"}),
    ("review", REVIEW, {"run_done", "failed"}),
    ("review", ASKING, {"recovery_chosen", "failed"}),
    ("fix", at_stage("fix", run("fix")), {"run_done", "failed"}),
    ("seal", at_stage("seal", *SEAL), {"step_done", "failed"}),
    ("seal", at_stage("seal", FINAL), {"gates_passed", "failed"}),
    ("land", PUSH, {"step_done", "failed"}),
    ("land", at_stage("land", step("open_pr"), step("pr_land")), {"step_done", "failed"}),
    ("land", LAND, {"merge_verdict", "failed"}),
    ("reset", RESET, {"step_done", "failed"}),
    ("reset", at_stage("reset", step("reset_branch")), {"reset_done", "failed"}),
]
EVENTS: list[Event] = [
    tell(GoalStarted, goal=GOAL), tell(NoReadyGoal), answer(ContractOk), done(), gates(),
    failed("agent_error"), merge("MERGE-OK"), answer(StepDone), answer(ResetDone),
    answer(RecoveryChosen, choice="abandon"), tell(Approved, goal_id="0001"),
    tell(OperatorResolved, goal_id="0001"),
]


@pytest.mark.parametrize(("stage", "before", "handled"), PROBES)
def test_every_stage_takes_or_names_every_event(
    stage: str, before: FactoryState, handled: set[str]
) -> None:
    taken = set()
    for event in EVENTS:
        try:
            reduce(before, event, DEFAULT_POLICY, "auto")
        except KernelError as error:
            assert f"({stage}, {event.kind})" in str(error)
        else:
            taken.add(event.kind)
    assert taken == handled


def test_probes_cover_every_stage_and_event_kind() -> None:
    assert {event.kind for event in EVENTS} == {cls.kind for cls in members(Event)}
    # A queued, completed or dropped goal is not current: the factory is idle.
    stages = {stage for stage, _, _ in PROBES} - {"idle", "drained"}
    assert stages | {"queued", "completed", "dropped"} == set(members(PipelineStage))


class Head(TypedDict):
    """The fields every outcome event carries."""

    seq: int
    at: float
    effect_id: str


def random_event(rng: random.Random, state: FactoryState, seq: int, at: float) -> Event:
    """A mostly plausible next event, with failures and refusals mixed in."""
    current = state.goal(state.current) if state.current else None
    if current is None:
        queued = [item.goal for item in state.goals if item.stage == "queued"]
        if queued and rng.random() < 0.8:
            return GoalStarted(seq=seq, at=at, goal=queued[0])
        if rng.random() < 0.1:
            return NoReadyGoal(seq=seq, at=at)
        number = f"{rng.randrange(1, 60):04d}"
        status = "ready" if rng.random() < 0.9 else "draft"
        goal = Goal(number, f"docs/goals/{number}-x.md", status, (), rng.choice((2.0, 36.0)), False)
        return GoalStarted(seq=seq, at=at, goal=goal)
    if current.stage == "stopped":
        over = rng.random() < 0.3
        return OperatorResolved(seq=seq, at=at, goal_id=current.goal.id, over_budget=over)
    if current.parked:
        return Approved(seq=seq, at=at, goal_id=current.goal.id)
    effect = current.pending[0]
    if rng.random() < 0.2:
        failure = rng.choice(
            [name for name in members(FailureClass)
             if name not in ("red_line", "contract_invalid", "gate_failed")]
        )
        session = rng.choice(("", "s1"))
        return Failed(
            seq=seq, at=at, effect_id=effect.effect_id, failure=failure, session_id=session,
            tokens=rng.choice((0, 100)),
        )
    overlap = ("x.py",) if rng.random() < 0.02 else ()
    head = Head(seq=seq, at=at, effect_id=effect.effect_id)
    return respond_to(rng, effect, head, overlap)


def respond_to(
    rng: random.Random, effect: Effect, head: Head, overlap: tuple[str, ...]
) -> Event:
    """A random but well-typed outcome of `effect`."""
    match effect:
        case Dispatch():
            found = tuple(rng.sample((F1, F2, F3), rng.randrange(3)))
            usual = ("APPROVE", "MUST_FIX") if effect.stage == "review" else ("DONE",)
            value = rng.choice(usual if rng.random() < 0.95 else ("BLOCKED", "DECISION_NEEDED"))
            return RunDone(
                verdict=value, net_loc=rng.randrange(500), findings=found, overlap=overlap,
                tokens=100 if rng.random() < 0.98 else None, **head,
            )
        case RunGates():
            if rng.random() < 0.2:
                return Failed(failure="gate_failed", **head)
            increment = Increment(
                rng.randrange(90), rng.randrange(500), rng.random() < 0.8, rng.random() < 0.2
            )
            return GatesPassed(increment=increment, overlap=overlap, **head)
        case Step(kind="pr_land"):
            value = rng.choice(members(MergeOutcome))
            blockers = tuple(rng.sample(members(Blocker), rng.randrange(3)))
            return MergeVerdict(verdict=value, blockers=blockers, **head)
        case Step(kind="check_contract"):
            return ContractOk(simplify=rng.choice((None, 10, "required")), **head)
        case Step(kind="reset_branch"):
            return ResetDone(**head)
        case AskModel():
            choice = rng.choice(members(Choice))
            return RecoveryChosen(choice=choice, detail=rng.choice(("", "new rule")), **head)
    return StepDone(**head)


def unparked(state: FactoryState) -> FactoryState:
    return replace(state, goals=tuple(replace(item, parked=False) for item in state.goals))


@pytest.mark.parametrize("seed", range(30))
def test_random_runs_are_pure_replayable_and_within_bounds(seed: int) -> None:
    rng = random.Random(seed)
    mode: Mode = MODES[seed % 3]
    policy = Policy(fallbacks=Counts(implement=1, review=2)) if seed % 2 else DEFAULT_POLICY
    if seed % 5 == 0:
        policy = replace(policy, token_cap=1500)
    state, log, issued, at = FactoryState(), [], [], T0
    for seq in range(1, 250):
        at += rng.choice((1.0, 60.0, HOUR))
        event = random_event(rng, state, seq, at)
        before = copy.deepcopy((state, event, policy))
        try:
            after, effects = reduce(state, event, policy, mode)
        except KernelError:
            assert (state, event, policy) == before
            continue
        assert (state, event, policy) == before, "reduce mutated its input"
        assert reduce(*before[:2], before[2], mode) == (after, effects)
        state = after
        log.append(event)
        issued += [effect.effect_id for effect in effects]
        for effect in effects:
            assert effect.kind != "stop" or effect.failure in ("red_line", "contract_invalid")
            if effect.kind == "dispatch" and policy.token_cap is not None:
                ran = state.goal(effect.goal_id)
                within = ran and ran.tokens < policy.token_cap and not ran.unmetered_runs
                assert ran and (ran.over_budget or within)
        for goal_state in state.goals:
            current = goal_state.goal.id == state.current
            assert current is (goal_state.stage not in ("queued", "completed", "dropped"))
            assert bool(goal_state.pending) is (current and goal_state.stage != "stopped")
            assert not (goal_state.parked and mode == "auto")
            assert goal_state.resume_at is None or goal_state.stage in (
                "contract", "stopped", "queued"
            )
            for name in ("implement", "simplify", "apply", "review", "fix", "land"):
                cap = policy.caps.get(name) + goal_state.granted.get(name)
                assert goal_state.rounds.get(name) <= cap
    assert state.goals
    assert len(issued) == len(set(issued))
    assert replay(log, policy, mode) == state == replay(tuple(log), policy, mode)
    for other in MODES:  # the mode only filters effects: any log replays under any mode
        assert unparked(replay(log, policy, other)) == unparked(state)


def succeed(effect: Effect, **head: Unpack[Head]) -> Event:
    match effect.kind:
        case "check_contract":
            return ContractOk(**head)
        case "dispatch":
            value = "APPROVE" if effect.stage == "review" else "DONE"
            return RunDone(verdict=value, net_loc=80, **head)
        case "run_gates":
            return GatesPassed(increment=Increment(80, 80), **head)
        case "pr_land":
            return MergeVerdict(verdict="MERGE-OK", **head)
        case "reset_branch":
            return ResetDone(**head)
        case "ask_model":
            return RecoveryChosen(choice="abandon", **head)
    return StepDone(**head)


def run_until_over(respond: Callable[..., Event]) -> GoalState:
    state, _ = reduce(FactoryState(), tell(GoalStarted, goal=GOAL), DEFAULT_POLICY, "auto")
    for turn in range(1, 400):
        current = state.goals[0]
        if not current.pending:
            return current
        effect = current.pending[0]
        event = respond(effect, seq=SEQ + 1 + turn, at=T0 + turn * 600, effect_id=effect.effect_id)
        state, _ = reduce(state, event, DEFAULT_POLICY, "auto")
    pytest.fail(f"the goal never ended: {state.goals[0]}")


@pytest.mark.parametrize("failure", sorted(members(FailureClass)))
def test_a_goal_that_keeps_failing_ends(failure: FailureClass) -> None:
    def respond(effect: Effect, **head: Unpack[Head]) -> Event:
        if failure == "gate_failed" and effect.kind != "run_gates":
            return succeed(effect, **head)
        return Failed(failure=failure, session_id="s1", **head)

    assert run_until_over(respond).stage in ("stopped", "dropped")


@pytest.mark.parametrize(
    "blocker", ["base", "base_red", "thread", "review", "checks", "gates", "other"]
)
def test_a_merge_that_keeps_being_refused_ends(blocker: Blocker) -> None:
    def respond(effect: Effect, **head: Unpack[Head]) -> Event:
        if effect.kind == "pr_land":
            return MergeVerdict(verdict="BLOCKED", blockers=(blocker,), **head)
        return succeed(effect, **head)

    assert run_until_over(respond).stage == "dropped"


def test_a_successful_goal_completes() -> None:
    assert run_until_over(succeed).stage == "completed"
