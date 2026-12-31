"""GDD v2 kernel: the typed contracts and the pure reducer of the goal pipeline.

`reduce(state, event, policy, mode)` returns the next factory state and the effects an executor
must run. An executor changes no state: it runs the effects of a batch in order and reports each
outcome as a new event carrying that effect's `effect_id` (`stop` and `goal_landed` are
notifications without one). After a `failed` event the rest of the batch is void: run only what the
reducer returns next. The reducer does no I/O, reads no clock and uses no randomness; every fact,
timestamps included, arrives in an event. Nothing calls the kernel yet.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Literal, get_args

from agent_run import KILLED_EXITS, TIMEOUT_EXIT
from gdd_plan import STAGE_BUDGETS
from gdd_wave2 import FAILOVER_ERROR_RE
from goal_headers import (
    MAX_FULL_CYCLE_HOURS,
    cycle_budget_header,
    head_lines,
    is_archived,
    oracle_required,
    state_header,
)

type GoalStatus = Literal["ready", "provisional", "draft", "superseded", "completed"]
type Stage = Literal[
    "contract", "implement", "verify", "simplify", "apply", "review", "fix", "seal", "land", "reset"
]
type AgentStage = Literal["implement", "simplify", "apply", "review", "fix"]
# `dropped`: the model closed the goal (reslice, redesign or abandon); the factory moves on.
type PipelineStage = Stage | Literal["queued", "completed", "stopped", "dropped"]
type Verdict = Literal["DONE", "APPROVE", "MUST_FIX", "DECISION_NEEDED", "BLOCKED"]
type FailureClass = Literal[
    "timeout", "interrupted", "provider", "agent_error", "invalid_result", "gate_failed",
    "merge_blocked", "nonconvergent", "cap_reached", "red_line", "contract_invalid",
]
type Mode = Literal["auto", "supervised", "manual"]
type Action = Literal[
    "resume", "retry", "fallback", "wait_retry", "fix", "reland", "ask_model", "stop"
]
type Choice = Literal["reslice", "redesign", "abandon"]
# Why a merge was refused, typed by the pr-land executor: `base` (behind or conflicting), `thread`,
# `review` (blocking findings), `checks` (failed), `gates` (head or gates unverified), `pending`
# (checks or the machine review are not finished), or anything `other`.
type Blocker = Literal["base", "thread", "review", "checks", "gates", "pending", "other"]
type MergeOutcome = Literal["MERGE-OK", "MERGE-QUEUED", "BLOCKED"]
type RunState = Literal["running", "done", "failed", "killed", "stale", "unknown"]
type ResultValidity = Literal["valid", "invalid", "missing"]
type SimplifyRule = int | Literal["required"]  # substantive-line threshold, or always run
type StepName = Literal[
    "check_contract", "snapshot_scope", "commit", "commit_seal", "push", "open_pr", "pr_land",
    "rebase", "close", "reset_branch",
]


class GoalError(ValueError):
    """A goal file whose header block cannot be read; the message names the file and header."""


class KernelError(ValueError):
    """An event the current state cannot take."""


@dataclass(frozen=True)
class Goal:
    id: str
    path: str
    status: GoalStatus
    prerequisites: tuple[str, ...]
    cycle_budget_hours: float | None
    requires_oracle: bool


@dataclass(frozen=True)
class Finding:
    """One stage-result finding.

    The executor sets `key`, its identity across review rounds: the location without line numbers
    plus the normalized claim (`nonconvergence._finding_family`), never the reviewer's id.
    """

    id: str
    severity: Literal["P0", "P1", "P2", "P3"]
    location: str
    claim: str
    fix: str | None
    key: str


@dataclass(frozen=True)
class Increment:
    """What the branch changes against its base, measured by the gate executor."""

    substantive_lines: int
    human_code: bool = True  # False: only docs, data, config, generated, vendored or lockfiles
    mechanical: bool = False  # formatting, dependency bumps, lint-only fixes, renames


@dataclass(frozen=True)
class RunRecord:
    """The typed fields of a launcher `state.json` that classification reads.

    `error` is all the failure text (`error`, `errors` and the stderr tail).
    """

    state: RunState
    exit_code: int | None = None
    stale_recovered: bool = False
    stream_incomplete: bool = False
    error: str = ""


@dataclass(frozen=True)
class GateOutcome:
    """One gate command; `exit_code` is None when it never produced one."""

    exit_code: int | None
    timed_out: bool = False


@dataclass(frozen=True)
class Counts:
    """A number per agent stage, plus landing attempts."""

    implement: int = 0
    simplify: int = 0
    apply: int = 0
    review: int = 0
    fix: int = 0
    land: int = 0

    def get(self, name: AgentStage | Literal["land"]) -> int:
        return getattr(self, name)

    def bump(self, name: AgentStage | Literal["land"]) -> Counts:
        return replace(self, **{name: self.get(name) + 1})


# The recovery table (design section 5). Actions are tried in order, each once per step
# (`fallback` once per route); when they are used up, the goal escalates as `cap_reached`.
DEFAULT_RECOVERY: Mapping[FailureClass, tuple[Action, ...]] = {
    "timeout": ("resume", "retry"),
    "interrupted": ("resume", "retry"),
    "provider": ("fallback", "wait_retry"),
    "agent_error": ("retry",),
    "invalid_result": ("retry",),
    "gate_failed": ("fix",),
    "merge_blocked": ("reland",),
    "cap_reached": ("ask_model",),
    "nonconvergent": ("ask_model",),
    "red_line": ("stop",),
    "contract_invalid": ("stop",),
}


@dataclass(frozen=True)
class Policy:
    """The recovery table and the guard limits; a run plan overrides them."""

    recovery: Mapping[FailureClass, tuple[Action, ...]] = field(default_factory=dict)
    # `STAGE_BUDGETS`, but one more review than fix rounds: the table reviews every fix.
    # land: the PR loop after a refused merge, separate from the review-fix caps
    # (bot-review-loop.md): each re-seal, and each fix run in it, spends one.
    caps: Counts = Counts(**{**STAGE_BUDGETS, "review": STAGE_BUDGETS["fix"] + 1}, land=5)
    fallbacks: Counts = Counts()  # `fallback_roles` entries per stage
    simplify: SimplifyRule = 30
    provider_wait_s: float = 300.0

    def __post_init__(self) -> None:
        # A plan may reorder or drop a row's actions, or ask the model instead. Red lines and
        # broken contracts always stop, so no plan can retry past them.
        for failure, actions in self.recovery.items():
            if failure not in DEFAULT_RECOVERY:
                raise ValueError(f"recovery: unknown failure class {failure!r}")
            allowed = set(DEFAULT_RECOVERY[failure])
            if failure not in ("red_line", "contract_invalid"):
                allowed.add("ask_model")
            if not actions or not allowed.issuperset(actions):
                raise ValueError(
                    f"recovery.{failure}: {list(actions)} must be a non-empty choice of "
                    f"{sorted(allowed)}"
                )

    def actions(self, failure: FailureClass) -> tuple[Action, ...]:
        return self.recovery.get(failure, DEFAULT_RECOVERY[failure])

    @classmethod
    def from_run_plan(cls, plan: Mapping[str, Any]) -> Policy:
        """Overrides from a run plan: `budgets.rounds`, `fallback_roles` and `recovery`.

        `plan_problem` does not accept a `recovery` key yet; wiring the kernel adds it.
        """
        rounds = (plan.get("budgets") or {}).get("rounds") or {}
        caps = {stage: cap for stage, cap in rounds.items() if cap is not None}
        caps.setdefault("review", caps.get("fix", cls.caps.fix) + 1)
        routes = {
            stage: len(role.get("fallback_roles") or ())
            for stage, role in (plan.get("roles") or {}).items()
        }
        recovery = {name: tuple(actions) for name, actions in (plan.get("recovery") or {}).items()}
        return cls(recovery=recovery, caps=replace(cls.caps, **caps), fallbacks=Counts(**routes))


DEFAULT_POLICY = Policy()


# Effects. `effect_id` (event seq and batch index) and `goal_id` are filled when issued.


@dataclass(frozen=True, kw_only=True)
class _Effect:
    effect_id: str = ""
    goal_id: str = ""
    wait_s: float = 0.0  # wait this long before running


@dataclass(frozen=True, kw_only=True)
class Step(_Effect):
    """A mechanical step with no arguments of its own."""

    kind: StepName


@dataclass(frozen=True, kw_only=True)
class Dispatch(_Effect):
    kind: ClassVar[Literal["dispatch"]] = "dispatch"
    stage: AgentStage
    findings: tuple[Finding, ...] = ()
    detail: str = ""  # gate output, merge blockers or the failed attempt's error
    resume: str = ""  # session id to resume
    route: int | None = None  # index into the stage's `fallback_roles`


@dataclass(frozen=True, kw_only=True)
class RunGates(_Effect):
    kind: ClassVar[Literal["run_gates"]] = "run_gates"
    final: bool = False


@dataclass(frozen=True, kw_only=True)
class AskModel(_Effect):
    """The model picks `reslice`, `redesign` or `abandon`."""

    kind: ClassVar[Literal["ask_model"]] = "ask_model"
    failure: FailureClass
    detail: str


@dataclass(frozen=True, kw_only=True)
class Stop(_Effect):
    """Tell the owner; it has no outcome event."""

    kind: ClassVar[Literal["stop"]] = "stop"
    failure: FailureClass
    detail: str


@dataclass(frozen=True, kw_only=True)
class GoalLanded(_Effect):
    """The goal merged and its branch is reset; it has no outcome event."""

    kind: ClassVar[Literal["goal_landed"]] = "goal_landed"


type Effect = Step | Dispatch | RunGates | AskModel | Stop | GoalLanded


# Events. `seq` grows monotonically; `at` is the event time in seconds.


@dataclass(frozen=True, kw_only=True)
class _Event:
    seq: int
    at: float


@dataclass(frozen=True, kw_only=True)
class _Outcome(_Event):
    effect_id: str


@dataclass(frozen=True, kw_only=True)
class GoalStarted(_Event):
    kind: ClassVar[Literal["goal_started"]] = "goal_started"
    goal: Goal


@dataclass(frozen=True, kw_only=True)
class NoReadyGoal(_Event):
    kind: ClassVar[Literal["no_ready_goal"]] = "no_ready_goal"


@dataclass(frozen=True, kw_only=True)
class ContractOk(_Outcome):
    kind: ClassVar[Literal["contract_ok"]] = "contract_ok"
    simplify: SimplifyRule | None = None  # the contract's override


@dataclass(frozen=True, kw_only=True)
class RunDone(_Outcome):
    """A finished run with a valid stage result."""

    kind: ClassVar[Literal["run_done"]] = "run_done"
    verdict: Verdict
    summary: str = ""
    findings: tuple[Finding, ...] = ()
    overlap: tuple[str, ...] = ()  # paths outside the goal's scope


@dataclass(frozen=True, kw_only=True)
class GatesPassed(_Outcome):
    kind: ClassVar[Literal["gates_passed"]] = "gates_passed"
    increment: Increment
    overlap: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Failed(_Outcome):
    """Any effect failed; `failure` was classified once, at the effect boundary."""

    kind: ClassVar[Literal["failed"]] = "failed"
    failure: FailureClass
    detail: str = ""
    session_id: str = ""


@dataclass(frozen=True, kw_only=True)
class MergeVerdict(_Outcome):
    """`MERGE-OK` once the PR is merged; `MERGE-QUEUED` while it waits."""

    kind: ClassVar[Literal["merge_verdict"]] = "merge_verdict"
    verdict: MergeOutcome
    blockers: tuple[Blocker, ...] = ()
    detail: str = ""  # the thread, finding or check text a fix needs


@dataclass(frozen=True, kw_only=True)
class StepDone(_Outcome):
    """A mechanical step with no result of its own succeeded."""

    kind: ClassVar[Literal["step_done"]] = "step_done"


@dataclass(frozen=True, kw_only=True)
class ResetDone(_Outcome):
    kind: ClassVar[Literal["reset_done"]] = "reset_done"


@dataclass(frozen=True, kw_only=True)
class RecoveryChosen(_Outcome):
    kind: ClassVar[Literal["recovery_chosen"]] = "recovery_chosen"
    choice: Choice


@dataclass(frozen=True, kw_only=True)
class Approved(_Event):
    """The owner releases parked effects; the time they were held is not active cycle time."""

    kind: ClassVar[Literal["approved"]] = "approved"
    goal_id: str


@dataclass(frozen=True, kw_only=True)
class OperatorResolved(_Event):
    """The owner cleared a stop; the goal is queued again with its round counts."""

    kind: ClassVar[Literal["operator_resolved"]] = "operator_resolved"
    goal_id: str


type Outcome = (
    ContractOk | RunDone | GatesPassed | Failed | MergeVerdict | StepDone | ResetDone
    | RecoveryChosen
)
type Event = GoalStarted | NoReadyGoal | Outcome | Approved | OperatorResolved


@dataclass(frozen=True)
class GoalState:
    goal: Goal
    started_at: float
    stage: PipelineStage = "queued"
    pending: tuple[Effect, ...] = ()  # issued or parked, and not yet answered
    parked: bool = False
    rounds: Counts = Counts()
    tried: tuple[Action, ...] = ()  # recovery actions used by the current step
    route: int = 0  # fallback routes used by the current step
    fix_returns: Literal["review", "verify", "seal"] = "review"  # where a finished fix goes
    landing: bool = False  # a merge was refused, so later fixes go straight back to landing
    merged: bool = False
    simplify: SimplifyRule | None = None  # the contract's override
    skipped_simplify: str = ""  # why the simplify pass was skipped
    findings: frozenset[str] = frozenset()  # keys of the last MUST_FIX review
    open_counts: tuple[int, ...] = ()  # finding count of each MUST_FIX review
    waited: float = 0.0  # seconds parked, stopped or queued; not active cycle time
    waiting_since: float | None = None  # stopped, or a merge is queued or pending
    updated_at: float = 0.0  # the last event applied to this goal
    failure: FailureClass | None = None  # why the goal stopped or was dropped
    detail: str = ""
    choice: Choice | None = None


@dataclass(frozen=True)
class FactoryState:
    status: Literal["idle", "running", "stopped", "drained"] = "idle"
    current: str | None = None
    goals: tuple[GoalState, ...] = ()  # every goal ever started, in start order
    last_seq: int = 0

    def goal(self, goal_id: str) -> GoalState | None:
        return next((item for item in self.goals if item.goal.id == goal_id), None)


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
    if found := re.search(r"(?im)^[ \t*#-]*prerequisites?[ \t*]*:(.*)$", head):
        value = found[1].strip(" \t*")
        if value.lower() != "none":
            prerequisites = tuple(part.strip() for part in value.split(","))
            if not all(re.fullmatch(r"\d+", part) for part in prerequisites):
                raise GoalError(
                    f"{path}: Prerequisite header {value!r} is not `none` or a comma list of goal ids"
                )
    return Goal(
        id=number[0],
        path=path,
        status=status,
        prerequisites=prerequisites,
        cycle_budget_hours=budget.hours if budget else None,
        requires_oracle=requires_oracle,
    )


def next_goal(goals: Iterable[Goal], state: FactoryState) -> Goal | None:
    """The lowest-numbered startable goal whose prerequisites have all landed, or None.

    `goals` includes the completed ones: a prerequisite counts when its file says `completed`, it is
    archived (and not `superseded`), or this factory landed it. Archived goals never start.
    """
    goals = tuple(goals)
    landed = {
        int(goal.id)
        for goal in goals
        if goal.status == "completed" or (is_archived(goal.path) and goal.status != "superseded")
    }
    landed |= {int(item.goal.id) for item in state.goals if item.stage == "completed"}
    taken = {item.goal.id for item in state.goals if item.stage != "queued"}
    ready = [
        goal
        for goal in goals
        if goal.status == "ready"
        and not is_archived(goal.path)
        and goal.id not in taken
        and all(int(prerequisite) in landed for prerequisite in goal.prerequisites)
    ]
    return min(ready, key=lambda goal: (int(goal.id), goal.path), default=None)


def classify(
    run: RunRecord | None = None,
    result: ResultValidity | None = None,
    gate: GateOutcome | None = None,
) -> FailureClass | None:
    """The failure class of a finished run and its gate, or None when both succeeded.

    Typed fields decide; only `provider` is read from the error text.
    """
    if run is not None:
        if run.state == "running":
            raise ValueError("classify: the run is still running")
        if run.state != "done":
            if run.exit_code == TIMEOUT_EXIT:
                return "timeout"
            if run.stale_recovered or run.state in ("killed", "stale", "unknown"):
                return "interrupted"
            return "provider" if FAILOVER_ERROR_RE.search(run.error) else "agent_error"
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
            resolved = replace(current, failure=None, detail="")
            if not current.merged:
                return _put(state, replace(resolved, stage="queued")), ()
            goal_state, effects = replace(resolved, stage="completed"), (GoalLanded(),)
        case Approved() if current and current.parked and event.goal_id == current.goal.id:
            waited = current.waited + event.at - current.updated_at
            released = replace(current, parked=False, waited=waited, updated_at=event.at)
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
    if effects is None:  # the issued effects stay outstanding; `manual` parks before the next one
        parked = mode == "manual" and isinstance(event, StepDone)
        return _put(state, replace(goal_state, parked=parked)), ()
    entering_land = goal_state.stage == "land" and (current is None or current.stage != "land")
    park = mode == "manual" or (mode == "supervised" and entering_land)
    goal_state, effects = _issue(goal_state, effects, event, park=park)
    return _put(state, goal_state), effects


def replay(
    events: Iterable[Event], policy: Policy = DEFAULT_POLICY, mode: Mode = "auto"
) -> FactoryState:
    """Fold `reduce` over a log of accepted events, discarding effects.

    Pass the policy the log was written under. The mode may differ from the one in force then (it
    only decides `parked`), so a log written under several modes replays.
    """
    state = FactoryState()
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


def _active_hours(goal_state: GoalState, at: float) -> float:
    return (at - goal_state.started_at - goal_state.waited) / 3600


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
    """Number the effects, and hold them back when the mode dial parks them."""
    numbered = tuple(
        replace(effect, effect_id=f"{event.seq}.{index}", goal_id=goal_state.goal.id)
        for index, effect in enumerate(effects)
    )
    pending = tuple(effect for effect in numbered if not isinstance(effect, (Stop, GoalLanded)))
    parked = park and bool(pending)
    goal_state = replace(goal_state, pending=pending, parked=parked)
    return goal_state, () if parked else numbered


def _start(state: FactoryState, event: GoalStarted) -> _Next:
    goal = event.goal
    prior = state.goal(goal.id)
    if prior is None:
        goal_state = GoalState(goal=goal, started_at=event.at)
    elif prior.stage == "queued":  # resolved after a stop: caps and cycle time are not reset
        goal_state = replace(
            prior, goal=goal, waited=_waited(prior, event.at), waiting_since=None, landing=False
        )
    else:
        raise _no_transition(state, event, f"goal {goal.id} already ran ({prior.stage})")
    goal_state = replace(goal_state, stage="contract", tried=(), route=0)
    if goal.status != "ready" or is_archived(goal.path):
        why = "is archived" if is_archived(goal.path) else f"status is {goal.status!r}"
        return _stop(goal_state, "contract_invalid", f"goal {why}", event.at)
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
            dropped = replace(
                goal_state, stage="dropped", choice=event.choice,
                failure=effect.failure, detail=effect.detail,
            )
            return dropped, ()


def _forward(goal_state: GoalState) -> GoalState:
    """A new step starts with a fresh recovery budget."""
    return replace(goal_state, tried=(), route=0)


def _contract_ok(goal_state: GoalState, event: ContractOk, policy: Policy) -> _Next:
    hours = goal_state.goal.cycle_budget_hours
    if hours is not None and hours > MAX_FULL_CYCLE_HOURS:
        detail = f"Cycle Budget {hours:g}h exceeds {MAX_FULL_CYCLE_HOURS:g}h; reslice the goal"
        return _stop(goal_state, "contract_invalid", detail, event.at)
    goal_state = replace(_forward(goal_state), simplify=event.simplify)
    snapshot = Step(kind="snapshot_scope")
    return _dispatch(goal_state, policy, event.at, Dispatch(stage="implement"), before=(snapshot,))


def _run_done(goal_state: GoalState, event: RunDone, effect: Effect, policy: Policy) -> _Next:
    if event.overlap:
        return _scope_stop(goal_state, event.overlap, event.at)
    stage, verdict = goal_state.stage, event.verdict
    said = f"{stage} returned {verdict}" + (f": {event.summary}" if event.summary else "")
    if verdict == "DECISION_NEEDED":  # an ambiguous or contradictory contract
        return _stop(goal_state, "contract_invalid", said, event.at)
    if verdict == "BLOCKED":
        return _escalate(goal_state, "nonconvergent", said)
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
    if verdict == "APPROVE":
        return _seal(goal_state)
    return _must_fix(goal_state, event, policy)


def _seal(goal_state: GoalState, *, before: tuple[Effect, ...] = ()) -> _Next:
    seal = (*before, Step(kind="commit_seal"), RunGates(final=True))
    return replace(goal_state, stage="seal"), seal


def _must_fix(goal_state: GoalState, event: RunDone, policy: Policy) -> _Next:
    """Fix the findings, unless the review loop has stopped converging."""
    keys = frozenset(finding.key for finding in event.findings)
    repeated = sorted(goal_state.findings & keys)
    counts = (*goal_state.open_counts, len(event.findings))
    goal_state = replace(goal_state, findings=keys, open_counts=counts, fix_returns="review")
    if repeated:
        return _escalate(goal_state, "nonconvergent", f"repeated findings: {'; '.join(repeated)}")
    if len(counts) >= 3 and counts[-3] <= counts[-2] <= counts[-1]:
        detail = f"open findings did not drop over two fix rounds: {counts[-3:]}"
        return _escalate(goal_state, "nonconvergent", detail)
    dispatch = Dispatch(stage="fix", findings=event.findings)
    return _dispatch(goal_state, policy, event.at, dispatch)


def _gates_passed(goal_state: GoalState, event: GatesPassed, policy: Policy) -> _Next:
    if event.overlap:
        return _scope_stop(goal_state, event.overlap, event.at)
    goal_state = _forward(goal_state)
    if goal_state.stage == "seal":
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
    if event.verdict == "MERGE-QUEUED" or set(event.blockers) == {"pending"}:
        return replace(goal_state, waiting_since=event.at), None
    blockers = frozenset(event.blockers) - {"pending"}
    detail = f"merge blocked: {', '.join(event.blockers) or 'no reason'}"
    detail = f"{detail}\n{event.detail}" if event.detail else detail
    actions = policy.actions("merge_blocked")
    if actions[0] != "reland" or not blockers or "other" in blockers:
        return _escalate(goal_state, "merge_blocked", detail)
    goal_state = replace(_forward(goal_state), landing=True)
    if "base" not in blockers and blockers & {"thread", "review", "checks"}:
        fixing = replace(goal_state, fix_returns="seal")  # then `pr_land` again
        return _dispatch(fixing, policy, event.at, Dispatch(stage="fix", detail=detail))
    if goal_state.rounds.land >= policy.caps.land:
        return _escalate(goal_state, "cap_reached", f"land round cap {policy.caps.land}: {detail}")
    goal_state = replace(goal_state, rounds=goal_state.rounds.bump("land"))
    # A new base needs a new seal and gates on the new head.
    return _seal(goal_state, before=(Step(kind="rebase"),) if "base" in blockers else ())


def _recover(goal_state: GoalState, event: Failed, effect: Effect, policy: Policy) -> _Next:
    """The recovery table applied to the failed effect (design section 5)."""
    next_state, effects = _recovery(goal_state, event, effect, policy)
    if goal_state.merged and any(isinstance(item, AskModel) for item in effects or ()):
        # The goal is merged, so there is nothing to reslice or abandon: the owner cleans up.
        detail = f"cleanup after merge failed ({event.failure}): {event.detail}"
        return _stop(goal_state, "red_line", detail, event.at)
    return next_state, effects


def _recovery(goal_state: GoalState, event: Failed, effect: Effect, policy: Policy) -> _Next:
    failure, detail = event.failure, event.detail
    # `gdd.py commit` runs the gates for the seal and the push, so those can report them too.
    if failure == "gate_failed" and effect.kind not in ("run_gates", "commit_seal", "push"):
        raise KernelError(
            f"no transition for ({goal_state.stage}, failed): gate_failed cannot answer {effect.kind}"
        )
    if failure in ("red_line", "contract_invalid"):
        return _stop(goal_state, failure, detail, event.at)
    if isinstance(effect, AskModel):
        return _ask_failed(goal_state, failure, effect, policy, event.at)
    if failure in ("cap_reached", "nonconvergent", "merge_blocked"):
        return _escalate(goal_state, failure, detail)
    for action in policy.actions(failure):
        if action == "ask_model":
            return _escalate(goal_state, failure, detail)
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
            appended = "\n".join(filter(None, (effect.detail, detail)))
            again = replace(effect, resume="", wait_s=0.0, detail=appended)
            return _dispatch(used, policy, event.at, again)
        elif action == "wait_retry":
            again = replace(effect, resume="", wait_s=policy.provider_wait_s)
            return _dispatch(used, policy, event.at, again, counted=False)
        elif action == "fallback" and goal_state.route < policy.fallbacks.get(effect.stage):
            again = replace(effect, resume="", wait_s=0.0, route=goal_state.route)
            used = replace(used, route=goal_state.route + 1)
            return _dispatch(used, policy, event.at, again, counted=False)
    return _escalate(goal_state, "cap_reached", f"recovery used up for {failure}: {detail}")


def _ask_failed(
    goal_state: GoalState, failure: FailureClass, ask: AskModel, policy: Policy, at: float
) -> _Next:
    """Wait out a provider outage until the cycle cap; otherwise ask once more, then abandon."""
    again = replace(ask, wait_s=policy.provider_wait_s if failure == "provider" else 0.0)
    if failure == "provider" and _active_hours(goal_state, at) < MAX_FULL_CYCLE_HOURS:
        return goal_state, (again,)
    if "retry" not in goal_state.tried:
        return replace(goal_state, tried=("retry",)), (again,)
    dropped = replace(
        goal_state, stage="dropped", choice="abandon", failure=ask.failure,
        detail=f"ask_model failed ({failure}): {ask.detail}",
    )
    return dropped, ()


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
    stage, rounds, caps = dispatch.stage, goal_state.rounds, policy.caps
    # A fix in the PR loop spends a land round, not one of the authoring `fix` rounds.
    spends = "land" if stage == "fix" and goal_state.fix_returns == "seal" else stage
    hours = _active_hours(goal_state, at)
    refusal = ""
    if hours >= MAX_FULL_CYCLE_HOURS:
        refusal = f"{hours:.1f}h active reaches the {MAX_FULL_CYCLE_HOURS:g}h cycle cap"
    elif counted and rounds.get(spends) >= caps.get(spends):
        refusal = f"{spends} round cap {caps.get(spends)} reached"
    elif stage == "fix" and goal_state.fix_returns == "review" and rounds.review >= caps.review:
        # Retried reviews can use up the round this fix would need.
        refusal = f"review round cap {caps.review} reached, so a fix could not be reviewed"
    if refusal:
        return _escalate(goal_state, "cap_reached", refusal, before=before)
    if counted:
        goal_state = replace(goal_state, rounds=rounds.bump(spends))
    return replace(goal_state, stage=stage), (*before, dispatch)


def _escalate(
    goal_state: GoalState, failure: FailureClass, detail: str, *, before: tuple[Effect, ...] = ()
) -> _Next:
    """Ask the model for a recovery; the goal stays at the stage that needs it."""
    return _forward(goal_state), (*before, AskModel(failure=failure, detail=detail))


def _stop(goal_state: GoalState, failure: FailureClass, detail: str, at: float) -> _Next:
    stopped = replace(
        _forward(goal_state), stage="stopped", failure=failure, detail=detail, waiting_since=at
    )
    return stopped, (Stop(failure=failure, detail=detail),)


def _scope_stop(goal_state: GoalState, paths: tuple[str, ...], at: float) -> _Next:
    """Overlap or drift is another writer's work: the owner decides who owns the paths."""
    return _stop(goal_state, "red_line", f"paths outside the goal's scope: {', '.join(paths)}", at)
