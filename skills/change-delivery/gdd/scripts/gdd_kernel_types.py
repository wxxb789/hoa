"""The data of the GDD v2 kernel: records, effects, events, state and the run plan's `Policy`.

Data and its boundary parsers: frozen dataclasses, `Literal`s, a `Policy` that validates itself and
`run_record`, which reads a launcher's `state.json`. `gdd_kernel` holds the behaviour: it parses
goals and classifies into these types, and `reduce` takes and returns them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Literal, get_args

# Constants the runner, the run plan and nonconvergence share with the kernel; they import them here.
# Exit codes of an interrupted child, and of a run that hit its time limit.
KILLED_EXITS = (130, -2, 137, -9, 143, -15)
TIMEOUT_EXIT = 124
# Dispatches per agent stage.
STAGE_BUDGETS = {"implement": 2, "simplify": 2, "apply": 2, "review": 2, "fix": 2}


def diff_grew(initial: int | None, net_loc: int) -> bool:
    """The `diff_growth` rule: more than 150 net lines and over half of the initial diff."""
    if initial is None:
        return False
    return net_loc - initial > 150 and 2 * (net_loc - initial) > max(0, initial)


type GoalStatus = Literal["ready", "provisional", "draft", "superseded", "completed"]
type Stage = Literal[
    "contract", "implement", "verify", "simplify", "apply", "review", "fix", "seal", "land", "reset"
]
type AgentStage = Literal["implement", "simplify", "apply", "review", "fix"]
# `dropped`: the model abandoned the goal; the factory moves on.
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
# The answer to `ask_model`. `abandon` drops the goal; a `justified_retry` that names its change,
# fits the caps and answers a `justifiable` question runs again; every other answer stops for the
# owner. A diff-growth question is justifiable once per growth spell (the stops up to the next
# growth check that passes), and its retry is always a fix run, even when landing was next.
type Choice = Literal["reslice", "redesign", "clarify", "justified_retry", "abandon"]
# Why a merge was refused, typed by the pr-land executor: `base` (behind or conflicting), `base_red`
# (the base branch's required CI is red), `thread`, `review` (blocking findings), `checks` (failed),
# `gates` (head or gates unverified), `pending` (checks or the machine review are not finished), or
# anything `other`.
type Blocker = Literal[
    "base", "base_red", "thread", "review", "checks", "gates", "pending", "other"
]
type MergeOutcome = Literal["MERGE-OK", "MERGE-QUEUED", "BLOCKED"]
# Which path issued a `stop`, `notice` or `ask_model`. Programs and tests read this; `detail` is
# free text for whoever reads the effect.
type Reason = Literal[
    "not_ready", "budget_over_cap", "oracle_not_frozen",  # the goal's contract
    "decision_needed", "blocked", "out_of_scope",  # a run's answer and its scope
    "effect_failed",  # a `failed` event: its class stops or asks, or the run plan says to ask
    "recovery_used_up", "cleanup_failed",
    "repeated_findings", "findings_not_dropping", "diff_growth",  # the review loop
    "cycle_cap", "token_cap", "usage_unknown",  # `usage_unknown`: a run reported no tokens
    "round_cap", "unreviewable_fix",  # `unreviewable_fix`: no review round left for a fix
    "merge_refused", "base_red",  # landing
    "model_choice",  # `GoalState.choice` says which
    "abandoned", "ask_failed",  # why a goal was dropped
]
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


class RunStateError(ValueError):
    """A launcher `state.json` that `run_record` cannot classify; `key` is the offending key."""

    def __init__(self, key: str, value: object, expected: str) -> None:
        super().__init__(f"state.json {key}: {value!r} is not {expected}")
        self.key = key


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
    """What the branch changes against its base, measured by the gate executor.

    `net_loc` is added minus deleted lines, new files included, as nonconvergence counts them.
    """

    substantive_lines: int
    net_loc: int
    human_code: bool = True  # False: only docs, data, config, generated, vendored or lockfiles
    mechanical: bool = False  # formatting, dependency bumps, lint-only fixes, renames


@dataclass(frozen=True)
class RunRecord:
    """The typed fields of a launcher `state.json` that classification reads, and its error text.

    `error` is all the failure text (`error`, `errors` and the stderr tail), for humans: no failure
    class is decided from it.
    """

    state: RunState
    exit_code: int | None = None
    stale_recovered: bool = False
    stream_incomplete: bool = False
    error: str = ""
    provider_failure: bool = False
    """The model provider failed the run's request: quota, rate limit, overload or outage.

    Only structured producer evidence sets it: an error event's HTTP status (402, 429 or 5xx) or
    the host's typed error kind, never error or stderr text, nor a value the host took from that
    text. A launcher records that evidence as
    `provider_failure`, which `run_record` reads. Without it this stays False, and a failed run that
    did not time out or die is an `agent_error`, whose retry spends a round (fail closed).
    """


def run_record(state: Mapping[str, object], stderr_tail: str = "") -> RunRecord:
    """A launcher's `state.json` object as a `RunRecord`; raises `RunStateError` on a bad shape.

    A missing or unrecognized `state` is `unknown`, as the launchers read it. `error` is the `error`
    and `errors` texts plus `stderr_tail`. Without a `provider_failure` key there is no evidence.
    """
    states: tuple[RunState, ...] = get_args(RunState.__value__)
    exit_code = state.get("exit")
    if exit_code is not None and type(exit_code) is not int:
        raise RunStateError("exit", exit_code, "an integer or null")
    flags: dict[str, bool] = {}
    for key in ("stale_recovered", "stream_incomplete"):
        value = state.get(key, False)
        if not isinstance(value, bool):
            raise RunStateError(key, value, "a boolean")
        flags[key] = value
    match state.get("provider_failure"):
        case None:
            failed_by_provider = False
        case {"status": int() | None as status, "kind": str() | None as kind, "source": str()} if (
            not isinstance(status, bool) and (kind if status is None else status >= 400)
        ):
            failed_by_provider = True
        case other:
            raise RunStateError("provider_failure", other, "null or {status, kind, source}")
    listed = state.get("errors")
    texts = (state.get("error"), *(listed if isinstance(listed, list) else ()), stderr_tail)
    return RunRecord(
        state=next((name for name in states if name == state.get("state")), "unknown"),
        exit_code=exit_code,
        error="\n".join(dict.fromkeys(str(text) for text in texts if text)),
        provider_failure=failed_by_provider,
        **flags,
    )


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
    # (gdd-pr-land: bot-review-loop.md): each re-seal, and each fix run in it, spends one.
    caps: Counts = Counts(**{**STAGE_BUDGETS, "review": STAGE_BUDGETS["fix"] + 1}, land=5)
    fallbacks: Counts = Counts()  # `fallback_roles` entries per stage
    simplify: SimplifyRule = 30
    # No dispatch once the goal's runs report this many tokens, or one reports none, unless the
    # owner resolved the goal with `over_budget`.
    token_cap: int | None = None
    provider_wait_s: float = 300.0
    merge_wait_s: float = 60.0  # before polling a queued, pending or red-base merge again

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
        """Overrides from a run plan: `budgets.rounds`, `budgets.token_cap`, `fallback_roles` and
        `recovery`.

        Every fix is reviewed, so `review` defaults to fix + 1 and a lower one is refused: its last
        fix rounds could never run. `plan_problem` does not accept a `recovery` key yet; wiring the
        kernel adds it.
        """
        budgets = plan.get("budgets") or {}
        rounds = budgets.get("rounds") or {}
        caps = {stage: cap for stage, cap in rounds.items() if cap is not None}
        fix = caps.get("fix", cls.caps.fix)
        if caps.setdefault("review", fix + 1) <= fix:
            raise ValueError(
                f"budgets.rounds.review: {caps['review']} must be at least fix + 1 ({fix + 1}), "
                "or the last fix round cannot be reviewed"
            )
        routes = {
            stage: len(role.get("fallback_roles") or ())
            for stage, role in (plan.get("roles") or {}).items()
        }
        recovery = plan.get("recovery") or {}
        if not isinstance(recovery, Mapping):
            raise ValueError(f"recovery: {recovery!r} must map failure classes to action lists")
        for name, actions in recovery.items():
            if not isinstance(actions, (list, tuple)):
                raise ValueError(f"recovery.{name}: {actions!r} must be a list of actions")
        return cls(
            recovery={name: tuple(actions) for name, actions in recovery.items()},
            caps=replace(cls.caps, **caps),
            fallbacks=Counts(**routes),
            token_cap=budgets.get("token_cap"),
        )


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
    # Gate output, merge blockers, the failed attempt's error, or a justified retry's change.
    detail: str = ""
    resume: str = ""  # session id to resume
    route: int | None = None  # index into the stage's `fallback_roles`


@dataclass(frozen=True, kw_only=True)
class RunGates(_Effect):
    kind: ClassVar[Literal["run_gates"]] = "run_gates"
    final: bool = False


@dataclass(frozen=True, kw_only=True)
class AskModel(_Effect):
    """The model picks a `Choice` about `retry`, the stage and step that could not go on."""

    kind: ClassVar[Literal["ask_model"]] = "ask_model"
    failure: FailureClass
    reason: Reason
    detail: str
    retry: Interrupted | None = None
    growth: bool = False  # the diff-growth stop fired
    justifiable: bool = True  # False: a justified retry is the owner's to give


@dataclass(frozen=True, kw_only=True)
class Stop(_Effect):
    """Tell the owner; it has no outcome event."""

    kind: ClassVar[Literal["stop"]] = "stop"
    failure: FailureClass
    reason: Reason
    detail: str


@dataclass(frozen=True, kw_only=True)
class Notice(_Effect):
    """Tell the owner what needs no answer (a red base, a dropped goal); it has no outcome."""

    kind: ClassVar[Literal["notice"]] = "notice"
    reason: Reason
    detail: str


@dataclass(frozen=True, kw_only=True)
class GoalLanded(_Effect):
    """The goal merged and its branch is reset; it has no outcome event."""

    kind: ClassVar[Literal["goal_landed"]] = "goal_landed"


type Effect = Step | Dispatch | RunGates | AskModel | Stop | Notice | GoalLanded
# Effects with no outcome: never pending and never parked.
NOTIFICATIONS = (Stop, Notice, GoalLanded)
# A stage and its unanswered effects: the step a stop or an escalation interrupted.
type Interrupted = tuple[PipelineStage, tuple[Effect, ...]]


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
    oracle_frozen: bool = False  # the goal has one; later drift is a `contract_invalid` failure


@dataclass(frozen=True, kw_only=True)
class RunDone(_Outcome):
    """A finished run with a valid stage result."""

    kind: ClassVar[Literal["run_done"]] = "run_done"
    verdict: Verdict
    net_loc: int  # `Increment.net_loc` of the tree the run left
    summary: str = ""
    findings: tuple[Finding, ...] = ()
    overlap: tuple[str, ...] = ()  # paths outside the goal's scope
    tokens: int | None = None  # the usage the launcher reports; None when it reports none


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
    tokens: int | None = None  # of a failed run, as in `RunDone`; 0 when no run started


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
    detail: str = ""  # what changes: a `justified_retry` must say


@dataclass(frozen=True, kw_only=True)
class Approved(_Event):
    """The owner releases parked effects; the time they were held is not active cycle time."""

    kind: ClassVar[Literal["approved"]] = "approved"
    goal_id: str


@dataclass(frozen=True, kw_only=True)
class OperatorResolved(_Event):
    """The owner cleared a stop; the goal is queued again with its round counts.

    Its next `contract_ok` resumes the step the stop interrupted, granting the rounds that step
    lacks. After a reslice or redesign there is no step: the goal is implemented again with a fresh
    allowance. No counter is reset and the 24h cycle cap is never extended. The token cap is lifted
    only by `over_budget`, and then for the rest of the goal.
    """

    kind: ClassVar[Literal["operator_resolved"]] = "operator_resolved"
    goal_id: str
    over_budget: bool = False  # the owner's `--over-budget`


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
    findings: frozenset[str] = frozenset()  # keys of the last MUST_FIX review; APPROVE clears them
    open_counts: tuple[int, ...] = ()  # finding count of each MUST_FIX review since an APPROVE
    # Seconds that are not active time: parked, stopped, queued for another start, or polling a
    # queued or pending merge. Polling a red base is active time.
    waited: float = 0.0
    waiting_since: float | None = None  # stopped, or a queued or pending merge is being polled
    updated_at: float = 0.0  # the last event applied to this goal
    failure: FailureClass | None = None  # why the goal stopped or was dropped
    detail: str = ""
    choice: Choice | None = None  # the model's choice that stopped or dropped the goal
    resume_at: Interrupted | None = None  # what a stop interrupted
    granted: Counts = Counts()  # rounds an owner's answer added to the caps
    tokens: int = 0  # reported by this goal's runs
    unmetered_runs: int = 0  # runs that reported no usage
    over_budget: bool = False  # the owner lifted the token cap for this goal
    # Diff growth is measured from the implementation, then from the last diff it stopped at.
    initial_net_loc: int | None = None
    growth_retried: bool = False  # the current growth spell has had its justified retry
    base_red_reported: bool = False  # the owner has heard that the base is red


@dataclass(frozen=True)
class FactoryState:
    status: Literal["idle", "running", "stopped", "drained"] = "idle"
    current: str | None = None
    goals: tuple[GoalState, ...] = ()  # every goal ever started, in start order
    last_seq: int = 0

    def goal(self, goal_id: str) -> GoalState | None:
        return next((item for item in self.goals if item.goal.id == goal_id), None)
