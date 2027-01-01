"""Launcher invocation, active-run discovery, wait observation, and lineage sidecar."""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import agent_run
import gdd_process
import stage_result

from gdd_plan import LaunchError, run_root, unused_plan_run_name

LINEAGE_FILE = "lineage.json"


def active_runs(repo_path):
    """(name, run_dir) for runs reserving repo_path, including unresolved native runs."""
    active = []
    for state_path in glob.glob(os.path.join(run_root(), "*", "*", "state.json")):
        run_dir = os.path.dirname(state_path)
        state = agent_run.read_state(run_dir)
        if agent_run.externally_owned(state):
            # The orchestrator owns execution; a dead/offline monitor cannot release its worktree.
            if state.get("state") not in ("running", "unknown") or os.path.exists(
                os.path.join(run_dir, "finalized")
            ):
                continue
        elif agent_run.observed_state(run_dir, state) != "running":
            continue
        cwd = state.get("cwd")
        if not cwd:
            continue
        if os.path.realpath(os.path.expanduser(cwd)) != repo_path:
            continue
        name = state.get("name") or os.path.basename(run_dir)
        active.append((name, run_dir))
    return active


def still_running(run_dir, state):
    """True while `--wait` should keep polling this run.

    A headless run is finished once its observed state leaves `running`. An external
    adapter settles its own unconfirmed start, so its `unknown` state is polled while
    the adapter's monitor is alive instead of reporting a live worker as ended.
    """
    if agent_run.observed_state(run_dir, state) == "running":
        return True
    return (
        agent_run.externally_owned(state)
        and state.get("state") == "unknown"
        and agent_run.run_alive(run_dir, state)
    )


def launcher_command(launcher):
    """Run Python launchers without relying on a shebang or executable bit."""
    path = os.path.expanduser(launcher)
    if path.lower().endswith(".py"):
        return [agent_run.interpreter(), path]
    if os.name == "nt" and path.lower().endswith((".cmd", ".bat")):
        return agent_run.command_prefix(path)
    return [path]


def _lineage_text(value, limit, label):
    """Trim one lineage string and hold it to the TypeScript field bounds.

    The observer validates in TypeScript, where `.length` counts UTF-16 units and
    an astral character is two of them; checking the UTF-16 length as well keeps
    values this writer accepts acceptable to that reader.
    """
    if not isinstance(value, str):
        raise ValueError(f"{label} is not a string")
    trimmed = value.strip()
    if not trimmed:
        raise ValueError(f"{label} is empty")
    if len(trimmed) > limit:
        raise ValueError(f"{label} is longer than {limit} codepoints")
    if len(trimmed.encode("utf-16-le")) // 2 > limit:
        raise ValueError(f"{label} is wider than {limit} UTF-16 units")
    return trimmed


def lineage_payload(goal, stage):
    """The lineage fields this dispatcher owns: the dispatch's own goal and stage.

    Fields a launcher writes first are preserved by `write_lineage_sidecar`. Core
    never probes an orchestrator's environment, so a headless run pays nothing for
    an adapter it does not use.
    """
    return {
        "goal": _lineage_text(goal, 256, "goal"),
        "stage": _lineage_text(stage, 32, "stage"),
    }


def resolve_lineage_dir(root_dir, run_name, run_dir):
    """The run directory when it is exactly `<run_root>/<date>/<run_name>`.

    Both sides resolve symlinks before the comparison: a run root reached through
    a link still matches its real path, while a run directory whose link points
    outside the root stops containing it. Anything else — outside the root, other
    depths, a different name than the launcher printed, a missing directory —
    raises, so nothing is created and nothing is written outside the root.
    """
    root = Path(os.path.expanduser(root_dir)).resolve()
    target = Path(os.path.expanduser(run_dir)).resolve()
    try:
        relative = target.relative_to(root)
    except ValueError:
        raise ValueError(f"run dir {target} is outside GDD_RUN_ROOT {root}") from None
    parts = relative.parts
    if (
        len(parts) != 2
        or parts[1] != run_name
        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", parts[0])
    ):
        raise ValueError(f"run dir {target} is not <GDD_RUN_ROOT>/<date>/{run_name}")
    if not target.is_dir():
        raise ValueError(f"run dir does not exist: {target}")
    return target


def write_lineage_sidecar(root_dir, run_name, run_dir, goal, stage, *, extra=None):
    """Write lineage.json inside the run directory, best effort only.

    The run has already started when this is called, so no failure here may fail
    the dispatch: an invalid value or unusable directory warns on stderr and
    leaves the launcher's state, the ledger and the reported launch success
    untouched. Fields a native launcher wrote before returning (such as its own
    `parentAgentId`) are kept; only this dispatcher's goal and stage are replaced.
    The file is replaced atomically through a temporary file in the same
    directory, so a reader never sees a partial object.
    """
    try:
        payload = lineage_payload(goal, stage)
        if isinstance(extra, dict):
            for key, value in extra.items():
                if value is not None:
                    payload[key] = value
        target = resolve_lineage_dir(root_dir, run_name, run_dir)
        existing = agent_run.read_json(os.path.join(target, LINEAGE_FILE), None)
        if isinstance(existing, dict):
            payload = {**existing, **payload}
        fd, temp_path = tempfile.mkstemp(
            dir=str(target), prefix="." + LINEAGE_FILE + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
            os.replace(temp_path, str(target / LINEAGE_FILE))
        except BaseException:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            raise
    except Exception as exc:
        reason = str(exc).strip() or exc.__class__.__name__
        print(f"gdd: warning: lineage sidecar not written: {reason}", file=sys.stderr)


def launch(
    launcher,
    prompt_path,
    repo,
    goal,
    stage,
    agent,
    model,
    thinking,
    max_time,
    attempt=None,
    profile=None,
    *,
    stage_omp_skills=False,
    with_skills=False,
    skills=None,
    lineage_extra=None,
    resume=None,
):
    resolved_run_root = run_root()
    name = f"{os.path.basename(repo)}-{goal}-{stage}"
    if attempt is not None:
        # A plan-governed re-dispatch must not alias the previous attempt's run dir.
        name = unused_plan_run_name(
            resolved_run_root, os.path.basename(repo), goal, stage, attempt
        )
    prefix = launcher_command(launcher)
    cmd = [
        *prefix,
        "start",
        "--name",
        name,
        "--prompt",
        prompt_path,
        "--cwd",
        repo,
        "--schema",
        stage_result.SCHEMA,
    ]
    for flag, value in (
        ("--model", model),
        ("--thinking", thinking),
        ("--max-time", max_time),
        ("--profile", profile),
        ("--resume", resume),
    ):
        if value:
            cmd += [flag, str(value)]
    if stage_omp_skills:
        cmd += ["--stage", str(stage)]
        if with_skills:
            cmd.append("--with-skills")
        for skill_spec in skills or ():
            if skill_spec:
                cmd += ["--skill", str(skill_spec)]
    # The final vector is what a Windows .cmd shim receives through cmd.exe; guard it after
    # every plan/flag/env value is in, immediately before the spawn.
    if prefix[1:2] == ["/c"] and (
        problem := agent_run.shim_hazard(prefix[-1], cmd[len(prefix) :])
    ):
        raise LaunchError(
            f"{problem}; configure a native executable or Python launcher"
        )
    # The launcher resolves its run root and agent from GDD_RUN_ROOT / GDD_AGENT; export
    # what this process resolved so a config-file value reaches it too.
    child_env = dict(os.environ)
    child_env["GDD_RUN_ROOT"] = resolved_run_root
    child_env["PYTHONIOENCODING"] = "utf-8"
    if agent:
        child_env["GDD_AGENT"] = agent
    try:
        proc = gdd_process.run(
            cmd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
        )
    except OSError as exc:
        raise LaunchError(str(exc)) from exc
    if proc.returncode != 0:
        reason = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise LaunchError(reason or f"exit {proc.returncode}")
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    run_name = name
    run_dir = None
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("started:"):
            run_name = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("run dir"):
            run_dir = stripped.split(":", 1)[1].strip()
    if not run_dir:
        run_dir = os.path.join(
            resolved_run_root, datetime.now().strftime("%Y-%m-%d"), run_name
        )
    write_lineage_sidecar(
        resolved_run_root, run_name, run_dir, goal, stage, extra=lineage_extra
    )
    return run_name, run_dir, resolved_run_root


def print_answer_head(run_dir, limit=40):
    path = os.path.join(run_dir, "answer.md")
    print(f"answer: {path}")
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if index >= limit:
                    break
                print(line.rstrip("\n"))
    except OSError as exc:
        print(f"answer: unknown ({exc})")
