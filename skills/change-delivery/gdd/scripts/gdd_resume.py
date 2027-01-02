"""Managed resume: whether `gdd.py stage --resume-run <run>` may continue a run's Host session.

The run must be this goal's own dispatch of this stage and still its latest attempt: not resumed
before, with no later dispatch of the stage or of an authoring stage and no later delivery row (`gates`
through `done`). It must have run in this worktree and ended `failed`, `killed` or `stale` with no
surviving agent. It needs a session id and a route that declares `resume=True`, and only the bundled
runner takes the session. Anything else is a typed `Refusal`, and nothing is launched.
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

import agent_run
import skill_config
from gdd_commit import git_inventory, pending_paths
from gdd_launch import LINEAGE_FILE
from gdd_plan import dispatch_run_name, ledger_rows
from gdd_stage import AUTHORING_STAGES, render_template

RESUMABLE_STATES = ("failed", "killed", "stale")
# Any row of these stages says the increment has left authoring; `blocked` only records a failed run.
DELIVERY_STAGES = ("gates", "pr", "babysit", "merge", "done")
LISTED_PATHS = 50

type RefusalCode = Literal[
    "custom_launcher", "unknown_run", "not_owned", "unreadable_lineage", "already_resumed", "superseded",
    "other_worktree", "external_owner", "not_resumable_state", "agent_alive", "no_session", "route_mismatch",
    "route_without_resume",
]


@dataclass(frozen=True)
class Refusal:
    """Why a run cannot be resumed; `gdd.py` prints it as one JSON line."""

    code: RefusalCode
    run: str
    detail: str


@dataclass(frozen=True)
class Resumption:
    """What to launch: the ended run's Host session, with the settings the session belongs to."""

    run: str
    state: str
    session_id: str
    agent: str
    model: str | None
    thinking: str | None
    profile: str | None
    dirty_paths: tuple[str, ...]

    def prompt(self, templates: str, repo: str, stage_prompt: str) -> str:
        """The stage prompt behind the resume preamble from `templates`/resume.md."""
        with open(os.path.join(templates, "resume.md"), encoding="utf-8") as handle:
            preamble = handle.read()
        values = {"REPO_PATH": repo, "RESUMED_RUN": self.run, "RESUMED_STATE": self.state}
        # File names are data, not template text: they follow the rendered preamble, JSON-quoted.
        paths = [f"- {json.dumps(path, ensure_ascii=False)}" for path in self.dirty_paths[:LISTED_PATHS]]
        if len(self.dirty_paths) > LISTED_PATHS:
            paths.append(f"- and {len(self.dirty_paths) - LISTED_PATHS} more: see `git status`")
        listed = "\n".join(paths) or "- none"
        return f"{render_template(preamble, values)}\n{listed}\n\n{stage_prompt}"


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _launched_profile(run_dir: str) -> str | None:
    """The `--profile` in the argv the runner recorded for this run; the Host keeps the session there."""
    plan = agent_run.read_json(os.path.join(run_dir, "run.json"), {})
    argv = plan.get("argv") if isinstance(plan, dict) else None
    if not isinstance(argv, list) or "--profile" not in argv[:-1]:
        return None
    return _text(argv[argv.index("--profile") + 1])


def check_resume(
    run: str,
    *,
    repo: str,
    goal: str,
    stage: str,
    state_path: str,
    repo_name: str,
    repos: Collection[str],
    bundled_runner: bool,
    agent: str | None,
    model: str | None,
    thinking: str | None,
    profile: str | None,
) -> Resumption | Refusal:
    """The launch that continues `run`, or the first reason there is none.

    `agent`, `model`, `thinking` and `profile` are the command-line flags: the route must be the run's
    own, and the others are the run's unless their flag replaces them.
    """

    def refuse(code: RefusalCode, detail: str) -> Refusal:
        return Refusal(code, run, detail)

    if not bundled_runner:
        return refuse("custom_launcher", "only the bundled runner takes a session to resume; unset GDD_LAUNCHER")
    run_dir = agent_run.find_run(run)  # the newest of that name, as the runner's own commands read it
    state = agent_run.read_state(run_dir) if run_dir else {}
    if not run_dir or not state:
        return refuse("unknown_run", f"no run of that name records a state under {agent_run.run_root()}")

    owned, continued_by, superseded_by = False, "", ""
    for row_stage, note in ledger_rows(state_path, repo_name, goal, repos=repos):
        # A dispatch row's note is `run=<name> [resume_run=<name>]`; other notes are free text.
        name = dispatch_run_name(note) if row_stage == stage or row_stage in AUTHORING_STAGES else None
        if name == run and row_stage == stage:
            owned, continued_by, superseded_by = True, "", ""  # the same name again is a new attempt
        elif name and row_stage == stage and f"resume_run={run}" in note.split():
            continued_by = name
        elif owned and (name or row_stage in DELIVERY_STAGES):
            superseded_by = f"{row_stage!r} dispatch {name!r}" if name else f"a {row_stage!r} row"
    if not owned:
        return refuse("not_owned", f"the ledger records no {stage!r} dispatch of it for goal {goal!r}")
    # The launch writes the sidecar best effort, so the ledger decides without one; a broken one does not.
    sidecar = os.path.join(run_dir, LINEAGE_FILE)
    if os.path.lexists(sidecar):
        lineage = agent_run.read_json(sidecar, None)
        if not isinstance(lineage, dict):
            return refuse("unreadable_lineage", f"{sidecar} is not a JSON object")
        for key, expected in (("goal", goal), ("stage", stage)):
            if lineage.get(key) and lineage[key] != expected:
                return refuse("not_owned", f"its lineage records {key} {lineage[key]!r}, not {expected!r}")
    if continued_by:
        return refuse("already_resumed", f"{continued_by!r} continued it; resume that run instead")
    if superseded_by:
        return refuse("superseded", f"{superseded_by} follows it; only the latest attempt can be resumed")

    cwd = _text(state.get("cwd"))
    if not cwd or not os.path.isdir(cwd) or not os.path.samefile(cwd, repo):
        return refuse("other_worktree", f"it ran in {cwd!r}, not in {repo!r}")
    if agent_run.externally_owned(state):
        return refuse("external_owner", "an orchestrator adapter owns it; use that adapter")
    observed = agent_run.observed_state(run_dir, state)
    if observed not in RESUMABLE_STATES:
        return refuse("not_resumable_state", f"it is {observed!r}, not one of {', '.join(RESUMABLE_STATES)}")
    if alive := agent_run.surviving_agent(state):
        return refuse("agent_alive", f"{alive}; a session takes one writer, so kill the run first")
    session_id = _text(state.get("session_id"))
    if not session_id:
        return refuse("no_session", "its state records no session_id")

    route = _text(state.get("agent")) or ""  # no recorded route is a route that is not installed
    if agent is not None and agent != route:
        return refuse("route_mismatch", f"the session belongs to route {route!r}, not {agent!r}")
    try:
        host = agent_run.load_route(route)
    except (agent_run.RouteError, skill_config.ConfigError) as error:
        return refuse("route_without_resume", str(error))
    if not host.resume:
        return refuse("route_without_resume", f"route {route!r} does not declare resume=True")

    if profile is None and "profile" in host.legacy:  # the routes that take the runner's --profile
        profile = _launched_profile(run_dir)

    return Resumption(
        run=run,
        state=observed,
        session_id=session_id,
        agent=route,
        model=_text(state.get("model")) if model is None else model,
        thinking=_text(state.get("thinking")) if thinking is None else thinking,
        profile=profile,
        dirty_paths=tuple(sorted(pending_paths(git_inventory(repo)))),
    )
