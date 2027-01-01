"""GDD v2 kernel: the pure reducer of the goal pipeline, over the types of `gdd_kernel_types`.

`reduce(state, event, policy, mode)` returns the next factory state and the effects an executor
must run. An executor changes no state: it runs the effects of a batch in order and reports each
outcome as a new event carrying that effect's `effect_id` (`stop`, `notice` and `goal_landed` are
notifications without one), and each effect gets one outcome, so a merge that must be polled again
is a new effect. After a `failed` event the rest of the batch is void: run only what the
reducer returns next. The reducer does no I/O, reads no clock and uses no randomness; every fact,
timestamps included, arrives in an event. Only `gdd_store` calls it, and nothing calls that yet.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Literal, get_args

from agent_run import KILLED_EXITS, TIMEOUT_EXIT
from gdd_kernel_types import (
    DEFAULT_POLICY,
    NOTIFICATIONS,
    AgentStage,
    Approved,
    AskModel,
    ContractOk,
    Dispatch,
    Effect,
    Event,
    FactoryState,
    Failed,
    FailureClass,
    GateOutcome,
    GatesPassed,
    Goal,
    GoalError,
    GoalLanded,
    GoalStarted,
    GoalState,
    GoalStatus,
    Increment,
    Interrupted,
    KernelError,
    MergeVerdict,
    Mode,
    NoReadyGoal,
    Notice,
    OperatorResolved,
    Outcome,
    Policy,
    Reason,
    RecoveryChosen,
    ResetDone,
    ResultValidity,
    RunDone,
    RunGates,
    RunRecord,
    SimplifyRule,
    Step,
    StepDone,
    Stop,
)
from goal_headers import (
    MAX_FULL_CYCLE_HOURS,
    cycle_budget_header,
    head_lines,
    is_archived,
    oracle_required,
    state_header,
)
from nonconvergence import stop_reasons


# A transition's result. `None` effects mean the pending ones stay outstanding.
type _Next = tuple[GoalState, tuple[Effect, ...] | None]


def parse_goal(path: str, text: str) -> Goal:
    """A goal file's header block as a `Goal`; raises `GoalError` on a malformed header."""
    number = re.match(r"\d+", os.path.basename(path))
    if not number:
        raise GoalError(f"{path}: the file name must start with a numeric goal id")
    lines = head_lines(text)
    head = "".join(lines)
    word = state_header(head)
    statuses: tuple[GoalStatus, ...] = get_args(GoalStatus.__value__)
    status = next((name for name in statuses if name == word), None)
    if status is None:
        found_status = repr(word) if word else "is missing or"
        raise GoalError(f"{path}: Status header {found_status} not one of {', '.join(statuses)}")
    raw, budget = cycle_budget_header(lines)
    if raw is not None and budget is None:
        raise GoalError(f"{path}: Cycle Budget header {raw!r} is not a duration such as `2-4h`")
    requires_oracle = oracle_required(head)
    oracle = re.search(r"(?im)^[ \t*#-]*oracle[ \t*]*:(.*)$", head)
    if oracle and not requires_oracle and oracle[1].strip(" \t*").lower() != "none":
        line = oracle[0].strip()
        raise GoalError(f"{path}: Oracle header {line!r} must read `Oracle: required` or `none`")
    prerequisites: tuple[str, ...] = ()
    # A header line opens with the word, or labels an id list with it (`Hard prerequisites: 0003`);
    # the H1 title is neither. A near miss is refused, never read as "no prerequisites".
    near = (
        r"(?i)[\W\d_]*(?:pre[-_ ]?req"
        r"|(?:[a-z]+[ \t*]+){1,2}pre[-_ ]?req[^:]{0,30}:[ \t*]*(?:\d|none\b))"
    )
    body = [line.strip() for line in lines if line.strip()]
    if body and body[0].startswith("# "):
        del body[0]
    declared = [line for line in body if re.match(near, line)]
    if not declared:  # with no header at all, a goal id beside the word is a near miss too
        tied = r"(?i)(?=.*pre[-_ ]?req).*\b0\d{3}\b"
        declared = [line for line in body if re.match(tied, line)]
    if len(declared) > 1:
        raise GoalError(f"{path}: more than one Prerequisite header: {declared}")
    if declared:
        found = re.fullmatch(r"(?i)[ \t*#-]*prerequisites?[ \t*]*:(.*)", declared[0])
        value = found[1].strip(" \t*") if found else ""
        if value.lower() != "none":
            if not re.fullmatch(r"\d+(\s*,\s*\d+)*", value):
                raise GoalError(
                    f"{path}: Prerequisite header {declared[0]!r} is not `Prerequisite: none` "
                    "or a comma list of goal ids"
                )
            prerequisites = tuple(part.strip() for part in value.split(","))
    return Goal(
        id=number[0],
        path=path,
        status=status,
        prerequisites=prerequisites,
        cycle_budget_hours=budget.hours if budget else None,
        requires_oracle=requires_oracle,
    )


def next_goal(goals: Iterable[Goal], state: FactoryState) -> Goal | None:
    """The startable goal to run next, or None: a resolved one first, then the lowest number.

    Startable means `ready` with every prerequisite landed. `goals` includes the completed ones: a
    prerequisite counts when its file says `completed`, it is archived (and not `superseded`), or
    this factory landed it. Archived goals never start.
    """
    goals = tuple(goals)
    landed = {
        int(goal.id)
        for goal in goals
        if goal.status == "completed" or (is_archived(goal.path) and goal.status != "superseded")
    }
    landed |= {int(item.goal.id) for item in state.goals if item.stage == "completed"}
    taken = {int(item.goal.id) for item in state.goals if item.stage != "queued"}
    queued = {int(item.goal.id) for item in state.goals if item.stage == "queued"}
    ready = [
        goal
        for goal in goals
        if goal.status == "ready"
        and not is_archived(goal.path)
        and int(goal.id) not in taken
        and all(int(prerequisite) in landed for prerequisite in goal.prerequisites)
    ]
    # A goal queued again after a stop comes first: its unfinished work is still on the branch.
    return min(
        ready, key=lambda goal: (int(goal.id) not in queued, int(goal.id), goal.path), default=None
    )


def classify(
    run: RunRecord | None = None,
    result: ResultValidity | None = None,
    gate: GateOutcome | None = None,
) -> FailureClass | None:
    """The failure class of a finished run and its gate, or None when both succeeded.

    Typed fields decide; `run.error` is never read.
    """
    if run is not None:
        if run.state == "running":
            raise ValueError("classify: the run is still running")
        if run.state != "done":
            if run.exit_code == TIMEOUT_EXIT:
                return "timeout"
            if run.stale_recovered or run.state in ("killed", "stale", "unknown"):
                return "interrupted"
            return "provider" if run.provider_failure else "agent_error"
        if result != "valid":
            return "interrupted" if run.stream_incomplete else "invalid_result"
    if gate is None or (gate.exit_code == 0 and not gate.timed_out):
        return None
    if gate.timed_out:
        return "timeout"
    if gate.exit_code is None:  # the command did not launch
        return "agent_error"
    # A signal kill says nothing about the code, so it must not cost a fix round.
    return "interrupted" if gate.exit_code < 0 or gate.exit_code in KILLED_EXITS else "gate_failed"


def simplify_skip_reason(increment: Increment, rule: SimplifyRule) -> str:
    """Why the simplify pass is skipped, or "" to run it (phase 3, step 1)."""
    if rule == "required":
        return ""
    if not increment.human_code:
        return "docs-only"
    if increment.mechanical:
        return "mechanical"
    return "sub-threshold" if increment.substantive_lines < rule else ""


def reduce(
    state: FactoryState, event: Event, policy: Policy, mode: Mode
) -> tuple[FactoryState, tuple[Effect, ...]]:
    """The next state and the effects to run. Pure: no input is mutated.

    `mode` only filters: it sets `parked` and holds effects back. The same events give the same
    state otherwise, and an outcome is accepted even when this mode would have parked its effect
    (it already ran).
    """
    if event.seq <= state.last_seq:
        raise KernelError(f"event seq {event.seq} is not after {state.last_seq}")
    state = replace(state, last_seq=event.seq)
    current = state.goal(state.current) if state.current else None
    match event:
        case NoReadyGoal() if state.status in ("idle", "drained"):
            return replace(state, status="drained"), ()
        case GoalStarted() if state.status in ("idle", "drained"):
            goal_state, effects = _start(state, event)
        case OperatorResolved() if current and current.stage == "stopped":
            if event.goal_id != current.goal.id:
                raise _no_transition(state, event, f"goal {event.goal_id} is not stopped")
            lifted = current.over_budget or event.over_budget  # for the rest of the goal
            resolved = replace(current, failure=None, detail="", choice=None, over_budget=lifted)
            if not current.merged:
                return _put(state, replace(resolved, stage="queued")), ()
            landed = replace(resolved, stage="completed", resume_at=None)
            goal_state, effects = landed, (GoalLanded(),)
        case Approved() if current and current.parked and event.goal_id == current.goal.id:
            # Parked time is not active time; time already counted as waiting is not counted twice.
            idle_s = event.at - current.updated_at if current.waiting_since is None else 0.0
            released = replace(
                current, parked=False, waited=current.waited + idle_s, updated_at=event.at
            )
            # `manual` approves one effect at a time; `supervised` releases the landing batch.
            held = current.pending[:1] if mode == "manual" else current.pending
            return _put(state, released), held
        case (
            ContractOk() | RunDone() | GatesPassed() | Failed() | MergeVerdict() | StepDone()
            | ResetDone() | RecoveryChosen()
        ) if current and state.status == "running":
            goal_state, effects = _outcome(current, event, policy)
        case _:
            raise _no_transition(state, event)
    goal_state = replace(goal_state, updated_at=event.at)
    if effects is None:  # one step of the batch is done; `manual` parks before the next one
        return _put(state, replace(goal_state, parked=mode == "manual")), ()
    entering_land = goal_state.stage == "land" and (current is None or current.stage != "land")
    park = mode == "manual" or (mode == "supervised" and entering_land)
    goal_state, effects = _issue(goal_state, effects, event, park=park)
    return _put(state, goal_state), effects


def replay(
    events: Iterable[Event],
    policy: Policy = DEFAULT_POLICY,
    mode: Mode = "auto",
    *,
    start: FactoryState | None = None,
) -> FactoryState:
    """Fold `reduce` over a log of accepted events, discarding effects.

    Pass the policy the events were accepted under; where a log changes it, fold the parts in turn,
    each from the `start` that the one before it gave. The mode may differ from the one in force
    then (it only decides `parked`), so a log written under several modes replays.
    """
    state = FactoryState() if start is None else start
    for event in events:
        if isinstance(event, Approved):  # the goal was parked when this was accepted
            state = _park(state)
        state, _ = reduce(state, event, policy, mode)
    return state


def _park(state: FactoryState) -> FactoryState:
    current = state.goal(state.current) if state.current else None
    return _put(state, replace(current, parked=True)) if current and current.pending else state


def _no_transition(state: FactoryState, event: Event, why: str = "") -> KernelError:
    current = state.goal(state.current) if state.current else None
    stage = current.stage if current else state.status
    return KernelError(f"no transition for ({stage}, {event.kind})" + (f": {why}" if why else ""))


def _waited(goal_state: GoalState, at: float) -> float:
    since = goal_state.waiting_since
    return goal_state.waited + (at - since if since is not None else 0.0)


def _over_cycle(goal_state: GoalState, at: float) -> str:
    """Why the cap on a goal's active time is reached, or ""."""
    hours = (at - goal_state.started_at - goal_state.waited) / 3600
    if hours < MAX_FULL_CYCLE_HOURS:
        return ""
    return f"{hours:.1f}h active reaches the {MAX_FULL_CYCLE_HOURS:g}h cycle cap"


def _put(state: FactoryState, goal_state: GoalState) -> FactoryState:
    """Store a goal and derive the factory status from its stage."""
    goal_id = goal_state.goal.id
    if state.goal(goal_id) is None:
        goals = (*state.goals, goal_state)
    else:
        goals = tuple(goal_state if item.goal.id == goal_id else item for item in state.goals)
    if goal_state.stage in ("queued", "completed", "dropped"):
        return replace(state, status="idle", current=None, goals=goals)
    status = "stopped" if goal_state.stage == "stopped" else "running"
    return replace(state, status=status, current=goal_id, goals=goals)


def _issue(
    goal_state: GoalState, effects: tuple[Effect, ...], event: Event, *, park: bool
) -> tuple[GoalState, tuple[Effect, ...]]:
    """Number the effects; the mode dial holds back the ones that run something."""
    numbered = tuple(
        replace(effect, effect_id=f"{event.seq}.{index}", goal_id=goal_state.goal.id)
        for index, effect in enumerate(effects)
    )
    pending = tuple(effect for effect in numbered if not isinstance(effect, NOTIFICATIONS))
    parked = park and bool(pending)
    goal_state = replace(goal_state, pending=pending, parked=parked)
    if parked:
        return goal_state, tuple(e for e in numbered if isinstance(e, NOTIFICATIONS))
    return goal_state, numbered


def _start(state: FactoryState, event: GoalStarted) -> _Next:
    goal = event.goal
    prior = state.goal(goal.id)
    if prior is None:
        goal_state = GoalState(goal=goal, started_at=event.at)
    elif prior.stage == "queued":  # resolved after a stop: caps and cycle time are not reset
        goal_state = replace(prior, goal=goal, waited=_waited(prior, event.at), waiting_since=None)
    else:
        raise _no_transition(state, event, f"goal {goal.id} already ran ({prior.stage})")
    goal_state = replace(goal_state, stage="contract", tried=(), route=0)
    if goal.status != "ready" or is_archived(goal.path):
        why = "is archived" if is_archived(goal.path) else f"status is {goal.status!r}"
        return _stop(goal_state, "contract_invalid", "not_ready", f"goal {why}", event.at)
    return goal_state, (Step(kind="check_contract"),)


# The effects each outcome event can answer; `failed` answers any.
_ANSWERS: Mapping[type, tuple[str, ...]] = {
    ContractOk: ("check_contract",),
    RunDone: ("dispatch",),
    GatesPassed: ("run_gates",),
    MergeVerdict: ("pr_land",),
    StepDone: (
        "snapshot_scope", "commit", "commit_seal", "push", "open_pr", "rebase", "close",
    ),
    ResetDone: ("reset_branch",),
    RecoveryChosen: ("ask_model",),
}


def _outcome(goal_state: GoalState, event: Outcome, policy: Policy) -> _Next:
    """One row of the goal pipeline table (design section 4); effects are answered in order."""
    effect = goal_state.pending[0] if goal_state.pending else None
    answers = _ANSWERS.get(type(event))
    if (
        effect is None
        or effect.effect_id != event.effect_id
        or (answers and effect.kind not in answers)
    ):
        expected = f"{effect.kind} {effect.effect_id}" if effect else "nothing"
        raise KernelError(
            f"no transition for ({goal_state.stage}, {event.kind}): effect {event.effect_id!r} "
            f"does not answer the next pending effect ({expected})"
        )
    goal_state = replace(goal_state, waited=_waited(goal_state, event.at), waiting_since=None)
    if isinstance(effect, Dispatch) and isinstance(event, RunDone | Failed):
        goal_state = replace(
            goal_state,
            tokens=goal_state.tokens + (event.tokens or 0),
            unmetered_runs=goal_state.unmetered_runs + (event.tokens is None),
        )
    match event:
        case Failed():
            return _recover(goal_state, event, effect, policy)
        case StepDone():
            return replace(_forward(goal_state), pending=goal_state.pending[1:]), None
        case ContractOk():
            return _contract_ok(goal_state, event, policy)
        case RunDone():
            return _run_done(goal_state, event, effect, policy)
        case GatesPassed():
            return _gates_passed(goal_state, event, policy)
        case MergeVerdict():
            return _merge_verdict(goal_state, event, policy)
        case ResetDone():
            return replace(_forward(goal_state), stage="completed"), (GoalLanded(),)
        case RecoveryChosen():
            assert isinstance(effect, AskModel)  # `_ANSWERS` checked the kind
            return _chosen(goal_state, event, effect, policy)


def _chosen(goal_state: GoalState, event: RecoveryChosen, ask: AskModel, policy: Policy) -> _Next:
    """Drop the goal, run a justified retry within the caps, or stop it for the owner."""
    choice, retry = event.choice, ask.retry
    # A retry is justified only when it names what changes, and it never passes a cap.
    if choice == "justified_retry" and ask.justifiable and event.detail.strip() and retry:
        stage, batch = retry
        run = batch[0]
        if ask.growth:  # the one this growth spell takes
            goal_state = replace(goal_state, growth_retried=True)
            if not isinstance(run, Dispatch):  # the diff was about to land: a fix makes the change
                returns = "seal" if goal_state.landing else "review"
                goal_state = replace(goal_state, fix_returns=returns)
                stage, run = "fix", Dispatch(stage="fix", detail=ask.detail)
        if isinstance(run, Dispatch):
            detail = _joined(run.detail, event.detail)
            again = replace(run, resume="", wait_s=0.0, route=None, detail=detail)
            if not _refusal(goal_state, policy, event.at, run.stage):
                return _dispatch(_forward(goal_state), policy, event.at, again)
            retry = (stage, (again,))  # the owner's resume carries the change
    if choice == "abandon":
        return _drop(goal_state, ask.failure, "abandoned", ask.detail)
    # The owner takes it from here. A rewritten contract is implemented afresh; otherwise the goal
    # resumes `retry`, or an earlier point when only the contract check, which runs anyway, failed.
    if choice in ("reslice", "redesign"):
        goal_state = replace(goal_state, findings=frozenset(), open_counts=(), landing=False)
        retry = None
    elif retry and retry[0] == "contract":
        retry = goal_state.resume_at
    detail = _joined(f"the model chose {choice} after {ask.failure}: {ask.detail}", event.detail)
    goal_state = replace(goal_state, choice=choice, pending=())
    stopped, effects = _stop(goal_state, "contract_invalid", "model_choice", detail, event.at)
    return replace(stopped, resume_at=retry), effects


def _drop(goal_state: GoalState, failure: FailureClass, reason: Reason, detail: str) -> _Next:
    dropped = replace(
        goal_state, stage="dropped", choice="abandon", failure=failure, detail=detail,
        resume_at=None,
    )
    told = f"goal dropped after {failure}, so goals that require it cannot start: {detail}"
    return dropped, (Notice(reason=reason, detail=told),)


def _forward(goal_state: GoalState) -> GoalState:
    """A new step starts with a fresh recovery budget."""
    return replace(goal_state, tried=(), route=0)


def _contract_ok(goal_state: GoalState, event: ContractOk, policy: Policy) -> _Next:
    hours = goal_state.goal.cycle_budget_hours
    if hours is not None and hours > MAX_FULL_CYCLE_HOURS:
        detail = f"Cycle Budget {hours:g}h exceeds {MAX_FULL_CYCLE_HOURS:g}h; reslice the goal"
        return _stop(goal_state, "contract_invalid", "budget_over_cap", detail, event.at)
    if goal_state.goal.requires_oracle and not event.oracle_frozen:
        detail = "Oracle: required, but the goal has no frozen oracle"
        return _stop(goal_state, "contract_invalid", "oracle_not_frozen", detail, event.at)
    interrupted = goal_state.resume_at
    goal_state = replace(_forward(goal_state), simplify=event.simplify, resume_at=None)
    if interrupted:
        return _resume(goal_state, interrupted, policy, event.at)
    # A restart with nothing to resume is a rewritten contract: the rounds spent stay counted and
    # it gets a fresh allowance on top of them. On a first start both are zero.
    goal_state = replace(goal_state, granted=goal_state.rounds)
    snapshot = Step(kind="snapshot_scope")
    return _dispatch(goal_state, policy, event.at, Dispatch(stage="implement"), before=(snapshot,))


def _resume(goal_state: GoalState, interrupted: Interrupted, policy: Policy, at: float) -> _Next:
    """Run the interrupted step again: a repeated run spends a round, a step keeps its batch."""
    stage, batch = interrupted
    goal_state = replace(goal_state, stage=stage)
    first = batch[0]
    if isinstance(first, Dispatch):
        again = replace(first, resume="", wait_s=0.0, route=None)
        return _dispatch(_grant(goal_state, policy, again.stage), policy, at, again)
    if isinstance(first, RunGates) and first.final:  # the owner may have changed the tree
        return _seal(goal_state)
    return goal_state, tuple(replace(effect, wait_s=0.0) for effect in batch)


def _run_done(goal_state: GoalState, event: RunDone, effect: Effect, policy: Policy) -> _Next:
    if event.overlap:
        return _scope_stop(goal_state, event.overlap, event.at)
    stage, verdict = goal_state.stage, event.verdict
    said = f"{stage} returned {verdict}" + (f": {event.summary}" if event.summary else "")
    if verdict == "DECISION_NEEDED":  # an ambiguous or contradictory contract
        return _stop(goal_state, "contract_invalid", "decision_needed", said, event.at)
    if verdict == "BLOCKED":
        return _escalate(goal_state, "nonconvergent", "blocked", said)
    accepted = ("APPROVE", "MUST_FIX") if stage == "review" else ("DONE",)
    if verdict not in accepted or (verdict == "MUST_FIX" and not event.findings):
        detail = f"{stage} returned {verdict} with {len(event.findings)} findings"
        invalid = Failed(
            seq=event.seq, at=event.at, effect_id=event.effect_id,
            failure="invalid_result", detail=detail,
        )
        return _recover(goal_state, invalid, effect, policy)
    goal_state = _forward(goal_state)
    commit = (Step(kind="commit"),)
    if stage == "implement":  # diff growth is measured from here
        goal_state = replace(goal_state, initial_net_loc=event.net_loc, growth_retried=False)
    if stage == "implement" or (stage == "fix" and goal_state.fix_returns == "verify"):
        return replace(goal_state, stage="verify"), (RunGates(),)
    if stage == "fix" and goal_state.fix_returns == "seal":
        return _seal(goal_state)
    if stage == "simplify" and event.findings:  # report only: nothing to commit yet
        dispatch = Dispatch(stage="apply", findings=event.findings)
        return _dispatch(goal_state, policy, event.at, dispatch)
    if stage == "simplify":
        return _dispatch(goal_state, policy, event.at, Dispatch(stage="review"))
    if stage in ("apply", "fix"):
        return _dispatch(goal_state, policy, event.at, Dispatch(stage="review"), before=commit)
    if verdict == "APPROVE":  # it ends the run of reviews the nonconvergence guard compares
        return _seal(replace(goal_state, findings=frozenset(), open_counts=()))
    return _must_fix(goal_state, event, policy)


def _seal(
    goal_state: GoalState, *, before: tuple[Effect, ...] = ()
) -> tuple[GoalState, tuple[Effect, ...]]:
    seal = (*before, Step(kind="commit_seal"), RunGates(final=True))
    return replace(goal_state, stage="seal"), seal


def _must_fix(goal_state: GoalState, event: RunDone, policy: Policy) -> _Next:
    """Fix the findings, unless the review loop has stopped converging."""
    keys = frozenset(finding.key for finding in event.findings)
    repeated = sorted(goal_state.findings & keys)
    counts = (*goal_state.open_counts, len(event.findings))
    goal_state = replace(goal_state, findings=keys, open_counts=counts, fix_returns="review")
    dispatch = Dispatch(stage="fix", findings=event.findings)
    stalled: Reason | None = None
    why = ""
    if repeated:
        stalled, why = "repeated_findings", f"repeated findings: {'; '.join(repeated)}"
    elif len(counts) >= 3 and counts[-3] <= counts[-2] <= counts[-1]:
        stalled = "findings_not_dropping"
        why = f"open findings did not drop over two fix rounds: {counts[-3:]}"
    goal_state, grown = _grown(goal_state, event.net_loc)
    if stalled or grown:  # a stall names the reason; `growth` still says that the diff grew
        return _escalate(
            goal_state, "nonconvergent", stalled or "diff_growth", _joined(why, grown),
            retry=("fix", (dispatch,)), growth=bool(grown),
        )
    return _dispatch(goal_state, policy, event.at, dispatch)


def _grown(goal_state: GoalState, net_loc: int) -> tuple[GoalState, str]:
    """Nonconvergence's `diff_growth` stop for a diff of `net_loc` lines: why it fires, or "".

    A stop moves the baseline to this size. A check that passes ends the growth spell, so the next
    growth gets its own justified retry.
    """
    first = goal_state.initial_net_loc
    if not stop_reasons([], net_loc=net_loc, initial_net_loc=first):
        return replace(goal_state, growth_retried=False), ""
    why = f"diff_growth: net lines grew from {first} to {net_loc}"
    return replace(goal_state, initial_net_loc=net_loc), why


def _gates_passed(goal_state: GoalState, event: GatesPassed, policy: Policy) -> _Next:
    if event.overlap:
        return _scope_stop(goal_state, event.overlap, event.at)
    goal_state = _forward(goal_state)
    if goal_state.stage == "seal":
        goal_state, grown = _grown(goal_state, event.increment.net_loc)
        if grown:
            _, again = _seal(goal_state)  # what an owner who accepts the growth runs
            retry = ("seal", again)
            return _escalate(
                goal_state, "nonconvergent", "diff_growth", grown, retry=retry, growth=True
            )
        landing = (Step(kind="push"), Step(kind="open_pr"), Step(kind="pr_land"))
        return replace(goal_state, stage="land"), landing
    # `required` from the contract or the profile outranks every skip condition.
    override = goal_state.simplify
    rule = policy.simplify if override is None or policy.simplify == "required" else override
    reason = simplify_skip_reason(event.increment, rule)
    goal_state = replace(goal_state, skipped_simplify=reason)
    dispatch = Dispatch(stage="review" if reason else "simplify")
    return _dispatch(goal_state, policy, event.at, dispatch, before=(Step(kind="commit"),))


def _merge_verdict(goal_state: GoalState, event: MergeVerdict, policy: Policy) -> _Next:
    if event.verdict == "MERGE-OK":
        steps = (Step(kind="close"), Step(kind="reset_branch"))
        return replace(_forward(goal_state), stage="reset", merged=True), steps
    red, told = "base_red" in event.blockers, goal_state.base_red_reported
    goal_state = replace(goal_state, base_red_reported=red)
    queued = event.verdict == "MERGE-QUEUED" or set(event.blockers) == {"pending"}
    if queued or red:  # a red base stops the line until it is green or the cycle cap
        goal_state = _forward(goal_state)
        news: tuple[Effect, ...] = ()
        if red and not told:  # someone has to fix the base, so the owner hears of it once
            why = f"the base is red; the merge waits (blockers: {', '.join(event.blockers)})"
            news = (Notice(reason="base_red", detail=why),)
        if not red:  # time in a queue or on checks is not active time
            goal_state = replace(goal_state, waiting_since=event.at)
        elif over := _over_cycle(goal_state, event.at):  # polling a red base is active time
            detail = f"{over} while the base is red"
            return _escalate(goal_state, "cap_reached", "cycle_cap", detail, before=news)
        return goal_state, (*news, Step(kind="pr_land", wait_s=policy.merge_wait_s))
    blockers = frozenset(event.blockers) - {"pending"}
    detail = f"merge blocked: {', '.join(event.blockers) or 'no reason'}"
    detail = f"{detail}\n{event.detail}" if event.detail else detail
    actions = policy.actions("merge_blocked")
    if actions[0] != "reland" or not blockers or "other" in blockers:
        return _escalate(goal_state, "merge_blocked", "merge_refused", detail)
    goal_state = replace(_forward(goal_state), landing=True)
    if "base" not in blockers and blockers & {"thread", "review", "checks"}:
        fixing = replace(goal_state, fix_returns="seal")  # then `pr_land` again
        return _dispatch(fixing, policy, event.at, Dispatch(stage="fix", detail=detail))
    # A new base needs a new seal and gates on the new head.
    before = (Step(kind="rebase"),) if "base" in blockers else ()
    sealing, batch = _seal(goal_state, before=before)
    cap = _cap(goal_state, policy, "land")
    if goal_state.rounds.land >= cap:
        detail = f"land round cap {cap}: {detail}"
        return _escalate(goal_state, "cap_reached", "round_cap", detail, retry=("seal", batch))
    return replace(sealing, rounds=sealing.rounds.bump("land")), batch


def _recover(goal_state: GoalState, event: Failed, effect: Effect, policy: Policy) -> _Next:
    """The recovery table applied to the failed effect (design section 5)."""
    next_state, effects = _recovery(goal_state, event, effect, policy)
    if goal_state.merged and any(isinstance(item, AskModel) for item in effects or ()):
        # The goal is merged, so there is nothing to reslice or abandon: the owner cleans up.
        detail = f"cleanup after merge failed ({event.failure}): {event.detail}"
        return _stop(goal_state, "red_line", "cleanup_failed", detail, event.at)
    return next_state, effects


def _recovery(goal_state: GoalState, event: Failed, effect: Effect, policy: Policy) -> _Next:
    failure, detail = event.failure, event.detail
    # `gdd.py commit` runs the gates for the seal and the push, so those can report them too.
    if failure == "gate_failed" and effect.kind not in ("run_gates", "commit_seal", "push"):
        raise KernelError(
            f"no transition for ({goal_state.stage}, failed): gate_failed cannot answer {effect.kind}"
        )
    if failure in ("red_line", "contract_invalid"):
        return _stop(goal_state, failure, "effect_failed", detail, event.at)
    if isinstance(effect, AskModel):
        return _ask_failed(goal_state, failure, effect, policy, event.at)
    if failure in ("cap_reached", "nonconvergent", "merge_blocked"):
        return _escalate(goal_state, failure, "effect_failed", detail)
    for action in policy.actions(failure):
        if action == "ask_model":
            return _escalate(goal_state, failure, "effect_failed", detail)
        if action == "fix":
            # Verify-stage gates re-run directly; a refused PR re-lands; otherwise review again.
            returns = "seal" if goal_state.landing else "review"
            returns = "verify" if goal_state.stage == "verify" else returns
            fixing = replace(_forward(goal_state), fix_returns=returns)
            return _dispatch(fixing, policy, event.at, Dispatch(stage="fix", detail=detail))
        if action != "fallback" and action in goal_state.tried:
            continue
        used = replace(goal_state, tried=(*goal_state.tried, action))
        if not isinstance(effect, Dispatch):
            if action in ("retry", "wait_retry"):  # run the failed step and the rest again
                wait_s = policy.provider_wait_s if action == "wait_retry" else 0.0
                return used, (replace(effect, wait_s=wait_s), *goal_state.pending[1:])
        elif action == "resume" and event.session_id:
            again = replace(effect, resume=event.session_id, wait_s=0.0)
            return _dispatch(used, policy, event.at, again)
        elif action == "retry":
            again = replace(effect, resume="", wait_s=0.0, detail=_joined(effect.detail, detail))
            return _dispatch(used, policy, event.at, again)
        elif action == "wait_retry":
            again = replace(effect, resume="", wait_s=policy.provider_wait_s)
            return _dispatch(used, policy, event.at, again, counted=False)
        elif action == "fallback" and goal_state.route < policy.fallbacks.get(effect.stage):
            again = replace(effect, resume="", wait_s=0.0, route=goal_state.route)
            used = replace(used, route=goal_state.route + 1)
            return _dispatch(used, policy, event.at, again, counted=False)
    why = f"recovery used up for {failure}: {detail}"
    return _escalate(goal_state, "cap_reached", "recovery_used_up", why)


def _ask_failed(
    goal_state: GoalState, failure: FailureClass, ask: AskModel, policy: Policy, at: float
) -> _Next:
    """Wait out a provider outage until the cycle cap; otherwise ask once more, then abandon."""
    again = replace(ask, wait_s=policy.provider_wait_s if failure == "provider" else 0.0)
    if failure == "provider" and not _over_cycle(goal_state, at):
        return goal_state, (again,)
    if "retry" not in goal_state.tried:
        return replace(goal_state, tried=("retry",)), (again,)
    why = f"ask_model failed ({failure}): {ask.detail}"
    return _drop(goal_state, ask.failure, "ask_failed", why)


def _joined(*parts: str) -> str:
    return "\n".join(filter(None, parts))


def _cap(goal_state: GoalState, policy: Policy, name: AgentStage | Literal["land"]) -> int:
    return policy.caps.get(name) + goal_state.granted.get(name)


def _spends(goal_state: GoalState, stage: AgentStage) -> AgentStage | Literal["land"]:
    """The counter a run spends: a fix in the PR loop spends a land round, not a `fix` round."""
    return "land" if stage == "fix" and goal_state.fix_returns == "seal" else stage


def _short_of(
    goal_state: GoalState, policy: Policy, stage: AgentStage, counted: bool = True
) -> AgentStage | Literal["land"] | None:
    """The counter with no round left for a run of `stage`, or None."""
    spends = _spends(goal_state, stage)
    if counted and goal_state.rounds.get(spends) >= _cap(goal_state, policy, spends):
        return spends
    # A fix also needs the review that follows it, and retried reviews can use that round up.
    if stage == "fix" and goal_state.fix_returns == "review":
        if goal_state.rounds.review >= _cap(goal_state, policy, "review"):
            return "review"
    return None


def _refusal(
    goal_state: GoalState, policy: Policy, at: float, stage: AgentStage, counted: bool = True
) -> tuple[Reason, str] | None:
    """Why the cycle cap, the token cap or a round cap refuses a run of `stage`, or None."""
    if over := _over_cycle(goal_state, at):
        return "cycle_cap", over
    # Fail closed, since a run of unknown usage cannot be summed, unless the owner lifted the cap.
    if policy.token_cap is not None and not goal_state.over_budget:
        if goal_state.unmetered_runs:
            unknown = f"{goal_state.unmetered_runs} run(s) reported no usage"
            return "usage_unknown", f"token cap {policy.token_cap} cannot be checked: {unknown}"
        if goal_state.tokens >= policy.token_cap:
            return "token_cap", f"token cap {policy.token_cap} reached ({goal_state.tokens} used)"
    short = _short_of(goal_state, policy, stage, counted)
    if short is None:
        return None
    reached = f"{short} round cap {_cap(goal_state, policy, short)} reached"
    if short == _spends(goal_state, stage):
        return "round_cap", reached
    return "unreviewable_fix", f"{reached}, so a fix could not be reviewed"


def _grant(goal_state: GoalState, policy: Policy, stage: AgentStage) -> GoalState:
    """The owner's answer covers the rounds the restarted step lacks; no counter is reset."""
    while short := _short_of(goal_state, policy, stage):
        goal_state = replace(goal_state, granted=goal_state.granted.bump(short))
    return goal_state


def _dispatch(
    goal_state: GoalState,
    policy: Policy,
    at: float,
    dispatch: Dispatch,
    *,
    before: tuple[Effect, ...] = (),
    counted: bool = True,
) -> _Next:
    """Issue one agent run behind the cycle and round caps. Provider reroutes spend no round."""
    stage = dispatch.stage
    if refusal := _refusal(goal_state, policy, at, stage, counted):
        reason, why = refusal
        retry = (stage, (dispatch,))
        return _escalate(goal_state, "cap_reached", reason, why, before=before, retry=retry)
    if counted:
        goal_state = replace(goal_state, rounds=goal_state.rounds.bump(_spends(goal_state, stage)))
    return replace(goal_state, stage=stage), (*before, dispatch)


def _escalate(
    goal_state: GoalState,
    failure: FailureClass,
    reason: Reason,
    detail: str,
    *,
    before: tuple[Effect, ...] = (),
    retry: Interrupted | None = None,
    growth: bool = False,
) -> _Next:
    """Ask the model for a recovery; the goal stays at the stage that needs it.

    `retry` is what an owner resumes, by default the pending batch that could not go on. A `growth`
    stop takes a justified retry only while its spell has not used one.
    """
    retry = retry or (goal_state.stage, goal_state.pending)
    justifiable = not (growth and goal_state.growth_retried)
    ask = AskModel(
        failure=failure, reason=reason, detail=detail, retry=retry, growth=growth,
        justifiable=justifiable,
    )
    return _forward(goal_state), (*before, ask)


def _stop(
    goal_state: GoalState, failure: FailureClass, reason: Reason, detail: str, at: float
) -> _Next:
    if goal_state.pending and goal_state.stage != "contract":  # else an earlier point stays
        goal_state = replace(goal_state, resume_at=(goal_state.stage, goal_state.pending))
    stopped = replace(
        _forward(goal_state), stage="stopped", failure=failure, detail=detail, waiting_since=at
    )
    return stopped, (Stop(failure=failure, reason=reason, detail=detail),)


def _scope_stop(goal_state: GoalState, paths: tuple[str, ...], at: float) -> _Next:
    """Overlap or drift is another writer's work: the owner decides who owns the paths."""
    why = f"paths outside the goal's scope: {', '.join(paths)}"
    return _stop(goal_state, "red_line", "out_of_scope", why, at)
