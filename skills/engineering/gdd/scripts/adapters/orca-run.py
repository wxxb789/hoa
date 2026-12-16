#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Native Orca launcher: start|status|result|answer|kill|tail|list (stdlib only)."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

ADAPTER = os.path.abspath(__file__)
sys.path.insert(0, os.path.dirname(os.path.dirname(ADAPTER)))
sys.dont_write_bytecode = True  # no __pycache__ inside an installed skill
import agent_run as support
import gdd_process
import skill_config
import stage_result

# Every state `worker_dispatches.state` allows, mapped to the launcher contract.
STATES = {"starting": "running", "ready": "running", "stopping": "running",
          "succeeded": "done", "failed": "failed", "stopped": "killed",
          "abandoned": "killed", "start_unknown": "unknown", "stop_unknown": "unknown"}
EXITS = {"done": 0, "failed": 1, "killed": 143}
TERMINAL_NATIVE = ("succeeded", "failed", "stopped", "abandoned")
CLI_TIMEOUT_SECONDS = 60
CLAIM_WAIT_SECONDS = CLI_TIMEOUT_SECONDS / 2
ABS_WINDOWS = re.compile(r"^[A-Za-z]:[\\/]")


class ClaimTimeout(RuntimeError):
    """The claim is unavailable, not evidence that the native run ended."""


def parse_command(raw, key):
    if raw.lstrip().startswith("["):
        try:
            prefix = json.loads(raw)
        except ValueError:
            raise RuntimeError(f"{key} must be an executable path or a JSON argv array") from None
        if not isinstance(prefix, list) or not prefix or any(
                not isinstance(part, str) or not part for part in prefix):
            raise RuntimeError(f"{key} JSON argv must be a non-empty array of non-empty strings")
    else:
        prefix = [raw]
    binary = os.path.expanduser(prefix[0])
    binary = binary if os.path.dirname(binary) else shutil.which(binary)
    if not binary or not os.path.isfile(binary):
        raise RuntimeError(f"{key} is not an executable: {prefix[0]}")
    return [os.path.abspath(binary), *prefix[1:]]


def setting(key, default=None):
    """Resolve one adapter setting: environment, then [gdd] in hoa/skills.*, then default."""
    try:
        return skill_config.resolve("gdd", key, default=default, allow_repo=False)
    except skill_config.ConfigError as exc:
        raise RuntimeError(f"{key}: {exc}") from None


def configured_command():
    for key in ("HOA_ORCA_BIN", "ORCA_BIN"):
        if raw := os.environ.get(key, "").strip():
            return parse_command(raw, key)
    if raw := setting("HOA_ORCA_BIN"):
        return parse_command(raw, "HOA_ORCA_BIN")
    binary = shutil.which("orca")
    if not binary:
        raise RuntimeError("orca is not on PATH; set HOA_ORCA_BIN to an executable path or JSON argv array")
    return [os.path.abspath(binary)]


def command_argv(prefix, argv):
    args = [*prefix[1:], *argv]
    if hazard := support.shim_hazard(prefix[0], args):
        raise RuntimeError(f"{hazard}; configure HOA_ORCA_BIN as a JSON argv array naming the real "
                           "executable and CLI entrypoint (no shell)")
    return [*support.command_prefix(prefix[0]), *args]


def text_file(run_dir, name, text):
    Path(run_dir, name).write_text(text, encoding="utf-8", newline="")


@contextmanager
def claim(path):
    """Keep the inode in place so every reader competes for the same kernel lock."""
    deadline = time.monotonic() + CLAIM_WAIT_SECONDS
    with open(path, "a+b") as handle:
        while not gdd_process.try_file_lock(handle):
            if time.monotonic() >= deadline:
                raise ClaimTimeout(f"cannot acquire claim: {path}")
            time.sleep(0.05)
        # A waiter can still hold the old inode after the collector has moved the run.
        try:
            current = os.stat(path, follow_symlinks=False)
        except OSError as exc:
            raise ClaimTimeout(f"claim moved: {path}") from exc
        if not os.path.samestat(os.fstat(handle.fileno()), current):
            raise ClaimTimeout(f"claim moved: {path}")
        yield


def invoke(state, argv):
    """(exit, stdout, stderr, started); a spawn OSError proves the CLI never ran."""
    command = command_argv(state["orca_argv"], argv)
    cwd = state["cwd"] if os.path.isdir(state["cwd"]) else state["run_dir"]
    started = True
    try:
        result = gdd_process.run(command, cwd=cwd, capture_output=True, text=True,
                                 timeout=CLI_TIMEOUT_SECONDS, env=dict(os.environ))
        code, stdout, stderr = result.returncode, result.stdout, result.stderr
    except OSError as exc:
        started, code, stdout, stderr = False, -1, "", str(exc)
    except subprocess.TimeoutExpired as exc:
        code, stdout, stderr = -1, "", str(exc)
    with open(os.path.join(state["run_dir"], "cli.ndjson"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": support.now_iso(), "argv": command, "exit": code,
                                 "stdout": stdout, "stderr": stderr}, ensure_ascii=False) + "\n")
    if stderr:
        with open(os.path.join(state["run_dir"], "stderr.log"), "a", encoding="utf-8") as handle:
            handle.write(stderr + ("" if stderr.endswith("\n") else "\n"))
    return code, stdout, stderr, started


def receipt(stdout):
    """The `{"ok": ..., "result": ...}` envelope; None when the CLI printed nothing."""
    if not stdout.strip():
        return None
    try:
        payload = json.loads(stdout)
    except ValueError:
        raise RuntimeError("orca returned invalid JSON (see cli.ndjson)") from None
    if not isinstance(payload, dict):
        raise RuntimeError("orca returned a non-object JSON receipt (see cli.ndjson)")
    return payload


def reason(payload, stderr):
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message, code = str(error.get("message") or "").strip(), str(error.get("code") or "").strip()
            if message:
                return f"{code}: {message}" if code else message
    return stderr.strip() or "no result"


def strict(state, argv, action):
    code, stdout, stderr, _ = invoke(state, argv)
    payload = receipt(stdout)
    result = payload.get("result") if isinstance(payload, dict) else None
    if code == 0 and isinstance(result, dict):
        return result
    raise RuntimeError(f"orca {action}: exit {code}: {reason(payload, stderr)}")


def read_argv(state):
    return ["orchestration", "worker-read", "--environment", state.get("environment") or "local",
            "--dispatch", state.get("dispatch_id") or "<dispatch-id>", "--source", "auto",
            "--limit", "100", "--json"]


def assistant_text(result):
    """Final assistant text from a worker-read receipt, transcript first."""
    transcript = result.get("transcript")
    if isinstance(transcript, dict):
        for message in reversed(transcript.get("messages") or []):
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            parts = [block.get("text") for block in message.get("blocks") or []
                     if isinstance(block, dict) and block.get("type") == "text"
                     and isinstance(block.get("text"), str)]
            if text := "\n".join(parts).strip():
                return text
    terminal = result.get("terminal")
    if isinstance(terminal, dict) and isinstance(terminal.get("tail"), list):
        text = "\n".join(str(line) for line in terminal["tail"]).strip()
        if text:
            return text
    return ""


def fetch_answer(state):
    try:
        result = strict(state, read_argv(state), "worker-read")
    except RuntimeError as exc:
        state["answer_available"] = False
        state["answer_error"] = str(exc)
        return
    text = assistant_text(result)
    state["answer_available"] = bool(text)
    state["answer_argv"] = command_argv(state["orca_argv"], read_argv(state))
    state.pop("answer_error", None)
    if text:
        text_file(state["run_dir"], "answer.md", text + ("" if text.endswith("\n") else "\n"))


def publish(state):
    support.write_json(os.path.join(state["run_dir"], "state.json"), state)


def cwd_matches(actual, requested):
    return (isinstance(actual, str) and bool(actual.strip()) and
            os.path.normcase(os.path.realpath(actual)) == os.path.normcase(os.path.realpath(requested)))


def reported_cwd(workspace):
    """The absolute path a workspace id carries after `::`, when it carries one."""
    if not isinstance(workspace, str) or "::" not in workspace:
        return None
    tail = workspace.rsplit("::", 1)[1]
    return tail if ABS_WINDOWS.match(tail) or tail.startswith("/") else None


def finalize(state):
    run_dir = state["run_dir"]
    if schema := state.get("result_schema"):
        text = ""
        with suppress(OSError):
            text = Path(run_dir, "answer.md").read_text(encoding="utf-8")
        state.pop("result_error", None)
        state.update(stage_result.record(run_dir, text, None, schema))
    state.update(ended=support.now_iso(), duration_s=round(support.state_age_seconds(state), 1))
    exit_text = f"{state['exit']}\n"
    text_file(run_dir, "exit.code", exit_text)
    publish(state)
    text_file(run_dir, "finalized", exit_text)


def refresh_locked(run_dir):
    state = support.read_state(run_dir)
    if state.get("backend") != "orca":
        return {"name": os.path.basename(run_dir), "state": "unknown", "exit": None,
                "error": "missing or non-Orca state.json"}
    if os.path.exists(os.path.join(run_dir, "finalized")):
        return state
    previous = state.get("state"), state.get("orca_state"), state.get("waiting_on_human")
    try:
        if not state.get("dispatch_id"):
            raise RuntimeError("missing dispatch identity; the start outcome is unconfirmed")
        result = strict(state, ["orchestration", "worker-show",
                                "--environment", state.get("environment") or "local",
                                "--dispatch", state["dispatch_id"], "--json"], "worker-show")
        if result.get("dispatchId") != state["dispatch_id"]:
            raise RuntimeError("missing or mismatched dispatch in worker-show response")
        if not state.get("cwd_verified"):
            state["reported_cwd"] = reported_cwd(result.get("workspace"))
            if state["reported_cwd"] is not None:
                if not cwd_matches(state["reported_cwd"], state["cwd"]):
                    state["cwd_error"] = (
                        state.get("cwd_error") or
                        "worker-show reported a different cwd; dispatch provenance is unknown")
                    raise RuntimeError(state["cwd_error"])
                state["cwd_verified"] = True
                state.pop("cwd_error", None)
            elif state.get("cwd_error"):
                # An earlier observation proved the mismatch; silence never clears it.
                raise RuntimeError(state["cwd_error"])
        native = result.get("state")
        word = STATES.get(native, "unknown")
        wait = result.get("waitingOnHuman")
        if isinstance(wait, str) and wait.strip() and wait.strip() != "unknown":
            state["waiting_on_human"] = wait.strip()
        else:
            state.pop("waiting_on_human", None)
        state.update(state=word, orca_state=native, exit=EXITS.get(word))
        state.pop("error", None)
        liveness = result.get("liveness")
        if word == "running" and liveness in ("exited", "unverifiable"):
            # Its agent is no longer reachable, but Orca has recorded no outcome.
            state.update(state="unknown", exit=None,
                         error=f"agent liveness is {liveness} with no recorded outcome")
        elif word == "unknown":
            state["error"] = "unrecognized or unconfirmed Orca worker state"
    except (RuntimeError, KeyError) as exc:
        state.update(state="unknown", exit=None, orca_state=None, error=str(exc))
        state.pop("waiting_on_human", None)
    state["observed_at"] = support.now_iso()
    if previous != (state["state"], state.get("orca_state"), state.get("waiting_on_human")):
        with open(os.path.join(run_dir, "events.ndjson"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "orca_status", "at": state["observed_at"],
                                     "state": state["state"], "status": state.get("orca_state"),
                                     "waiting_on_human": state.get("waiting_on_human")},
                                    ensure_ascii=False) + "\n")
    if state["state"] in EXITS:
        fetch_answer(state)
        finalize(state)
    else:
        publish(state)
    return state


def refresh(run_dir):
    with claim(os.path.join(run_dir, "refresh")):
        state = refresh_locked(run_dir)
    if os.path.exists(os.path.join(run_dir, "finalized")):
        support.cleanup_supervisor(run_dir, state)
    return state


def find_run(name):
    if os.path.isdir(name):
        return os.path.abspath(name)
    slug = support.sanitize(name)
    if not slug:
        raise RuntimeError("empty run name")
    paths = sorted(glob.glob(os.path.join(support.run_root(), "*", glob.escape(slug))), reverse=True)
    if path := next(filter(os.path.isdir, paths), None):
        return path
    raise RuntimeError(f"no recorded run: {name}")


def start(args):
    if args.max_time:
        raise RuntimeError("--max-time is unsupported by orca; --timeout-ms bounds only the start wait")
    slug = support.sanitize(args.name)
    if not slug:
        raise RuntimeError("empty run name after sanitizing")
    prefix = configured_command()
    cwd = os.path.abspath(os.path.expanduser(args.cwd))
    if not os.path.isdir(cwd):
        raise RuntimeError(f"not a working directory: {cwd}")
    with open(args.prompt, encoding="utf-8") as handle:
        prompt = handle.read()
    if not prompt.strip():
        raise RuntimeError("empty prompt")
    schema = args.schema and os.path.abspath(os.path.expanduser(args.schema))
    if schema and not isinstance(support.read_json(schema), dict):
        raise RuntimeError(f"--schema {schema} is not a readable JSON object")
    # The dispatcher's resolved selection (a flag or run-plan field) wins over the
    # adapter's own default; HOA_ORCA_AGENT serves direct adapter use.
    agent = setting("GDD_AGENT") or setting("HOA_ORCA_AGENT") or "omp"
    environment = setting("HOA_ORCA_ENVIRONMENT", "local")
    item, run = setting("HOA_ORCA_ITEM") or "", setting("HOA_ORCA_RUN") or ""
    keep_open = (setting("HOA_ORCA_KEEP_OPEN") or "").lower() in ("1", "true", "yes", "on")
    root = support.run_root()
    run_dir = str(Path(root) / datetime.now().strftime("%Y-%m-%d") / slug)
    support.warn_wsl(prefix[0], run_dir)
    for arg in prefix[1:]:
        if Path(arg).suffix.lower() == ".exe":
            support.warn_wsl(arg, run_dir=None)
    argv = ["orchestration", "worker-start", "--environment", environment,
            "--spec-file", os.path.join(run_dir, "prompt.md"), "--worktree", f"path:{cwd}",
            "--agent", agent]
    argv += support.flags(("--model", args.model))
    if args.thinking and args.model:
        # Orca refuses --effort without --model instead of using its default.
        argv += ["--effort", args.thinking]
    elif args.thinking:
        print("orca-run: warning: --thinking ignored without --model "
              "(Orca needs a model to accept --effort)", file=sys.stderr)
    argv += ["--task-title", slug]
    if item:
        argv += ["--item", item]
    if run:
        argv += ["--run", run]
    if keep_open:
        argv.append("--keep-open")
    argv.append("--json")
    # Refuse unsafe shim input before creating a run dir that would reserve the worktree.
    resolved_argv = command_argv(prefix, argv)
    mode, launcher = support.select_detach(support.detach_config())
    with support.slug_start_lock(root, slug):
        result = start_locked(args, slug, prefix, cwd, prompt, schema, run_dir, mode, launcher, agent,
                              environment, item, run, keep_open, argv, resolved_argv)
    support.spawn_auto_gc(root)
    return result


def start_locked(args, slug, prefix, cwd, prompt, schema, run_dir, mode, launcher, agent,
                 environment, item, run, keep_open, argv, resolved_argv):
    try:
        support.make_run_directory(run_dir)
    except FileExistsError:
        raise RuntimeError(f"run already recorded: {slug}; choose a fresh stage name") from None
    with claim(os.path.join(run_dir, "refresh")):
        state = {"name": slug, "state": "unknown", "exit": None, "cwd": cwd, "cwd_verified": False,
                 "started": support.now_iso(), "ended": None, "duration_s": None,
                 "execution_owner": "external", "backend": "orca", "launcher": ADAPTER, "agent": agent,
                 "orca_argv": prefix, "environment": environment, "item": item or None, "run": run or None,
                 "keep_open": keep_open, "run_dir": run_dir, "pid": None, "dispatch_id": None,
                 "task_id": None, "run_id": None, "terminal": None, "session_id": "",
                 "model": args.model, "thinking": args.thinking, "result_schema": schema}
        for file, text in (("prompt.md", prompt), ("stderr.log", ""), ("events.ndjson", "")):
            text_file(run_dir, file, text)
        publish(state)
        support.write_json(os.path.join(run_dir, "run.json"),
                           {"argv": resolved_argv, "cwd": cwd, "backend": "orca", "launcher": ADAPTER})
        try:
            code, stdout, stderr, started = invoke(state, argv)
            payload = receipt(stdout)
            refusal = (isinstance(payload, dict) and payload.get("ok") is False
                       and isinstance(payload.get("error"), dict))
            result = payload.get("result") if isinstance(payload, dict) else None
            if not isinstance(result, dict):
                message = f"worker-start: exit {code}: {reason(payload, stderr)}"
                if refusal or not started:
                    # A refusal or a spawn failure provably created no worker.
                    state.update(state="failed", exit=1, error=message)
                    finalize(state)
                else:
                    # A timeout or empty output cannot rule out a live worker.
                    state.update(state="unknown", error=message)
                    publish(state)
                raise RuntimeError(message)
            dispatch_id = result.get("dispatchId")
            if not isinstance(dispatch_id, str) or not dispatch_id.strip():
                message = f"worker-start returned no dispatchId: exit {code}: {reason(payload, stderr)}"
                if refusal:
                    # A refused request has no handle to poll or stop.
                    state.update(state="failed", exit=1, error=message)
                    finalize(state)
                else:
                    state.update(state="unknown", error=f"{message}; do not retry blindly")
                    publish(state)
                raise RuntimeError(message)
            state.update(dispatch_id=dispatch_id, task_id=result.get("taskId"),
                         run_id=result.get("runId"), terminal=result.get("terminal"),
                         orca_state=result.get("state"))
            if state["orca_state"] == "failed":
                state.update(state="failed", exit=1,
                             error=f"{result.get('failedStage') or 'start'}: "
                                   f"{result.get('lastError') or 'worker start failed'}")
                finalize(state)
                raise RuntimeError(state["error"])
            state["reported_cwd"] = reported_cwd(result.get("workspace"))
            if state["reported_cwd"] is not None and not cwd_matches(state["reported_cwd"], cwd):
                state.update(state="unknown", error=(
                    "worker-start returned a different cwd; dispatch provenance is unknown "
                    "(dispatch identity preserved; inspect before retrying)"))
                state["cwd_error"] = state["error"]
                publish(state)
                raise RuntimeError(state["error"])
            state["cwd_verified"] = state["reported_cwd"] is not None
            if STATES.get(result.get("state"), "unknown") != "running" or code:
                # Orca typed the task in but cannot prove the turn started: it may be live.
                state.update(state="unknown", error=(
                    "start outcome unconfirmed; do not resend the dispatch"))
            else:
                state.update(state="running", exit=None)
                state.pop("error", None)
            publish(state)
            runner = [support.runner_interpreter(), "-B", ADAPTER, "_watch", "--run-dir", run_dir]
            pid, flags = support.spawn_detached(runner, run_dir, run_dir, dict(os.environ),
                                               state, mode, launcher)
            state["spawn"] = {"creationflags": flags, "platform": sys.platform}
            state.update(pid=pid, pid_identity=support.identity(pid))
            publish(state)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            if not os.path.exists(os.path.join(run_dir, "finalized")):
                state.update(state="unknown", error=state.get("error") or str(exc))
                publish(state)
            raise
    print(f"started: {slug}\n  backend   : orca\n  run dir   : {run_dir}\n"
          f"  dispatch  : {state['dispatch_id']}\n  task      : {state.get('task_id') or '-'}")
    return 0


def watch(args):
    if not support.enter_detached(args):
        return 1
    run_dir, pid, recorded = args.run_dir, os.getpid(), False
    while True:
        try:
            if not recorded:
                with claim(os.path.join(run_dir, "refresh")):
                    state = support.read_state(run_dir)
                    if state.get("pid") != pid:
                        state.update(pid=pid, pid_identity=support.identity(pid))
                        publish(state)
                recorded = True
            state = refresh(run_dir)
        except ClaimTimeout:
            # Contention is not a lifecycle update.
            state = support.read_state(run_dir)
        if state.get("state") in EXITS or os.path.exists(os.path.join(run_dir, "finalized")):
            return 0
        time.sleep(1)


def kill(run_dir):
    with claim(os.path.join(run_dir, "refresh")):
        state = refresh_locked(run_dir)
        if os.path.exists(os.path.join(run_dir, "finalized")) or state.get("state") in EXITS:
            return state
        if not state.get("dispatch_id"):
            raise RuntimeError("kill: no recorded dispatch identity")
        try:
            code, stdout, stderr, _ = invoke(
                state, ["orchestration", "worker-stop",
                        "--environment", state.get("environment") or "local",
                        "--dispatch", state["dispatch_id"], "--json"])
            payload = receipt(stdout)
            result = payload.get("result") if isinstance(payload, dict) else None
            if not isinstance(result, dict):
                raise RuntimeError(f"worker-stop: exit {code}: {reason(payload, stderr)}")
            state.update(stop_state=result.get("state"), stop_process_action=result.get("processAction"))
            if reason_text := result.get("lastError"):
                state["stop_error"] = str(reason_text)
            native = result.get("state")
            if native not in TERMINAL_NATIVE:
                message = (result.get("lastError") or
                           f"stop of {state['dispatch_id']} is unconfirmed")
                state.update(state="unknown", exit=None, error=str(message))
                publish(state)
                raise RuntimeError(str(message))
            if native in ("succeeded", "failed"):
                # The worker settled before the stop arrived; its outcome stands.
                refreshed = refresh_locked(run_dir)
                if not os.path.exists(os.path.join(run_dir, "finalized")):
                    raise RuntimeError(f"worker settled as {native} but status refresh failed: "
                                       f"{refreshed.get('error') or 'no recorded state'}")
                return refreshed
            if not state.get("answer_available"):
                # Orca keeps output readable after a stop, so this capture is final.
                fetch_answer(state)
            state.update(termination_verb="worker-stop", terminated_at=support.now_iso(),
                         state="killed", exit=143)
            state.pop("error", None)
            finalize(state)
            return state
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            if state.get("state") not in EXITS:
                state.update(state="unknown", exit=None,
                             error=state.get("error") or "worker-stop failed")
                publish(state)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    launch = commands.add_parser("start")
    for flag in ("--name", "--prompt"):
        launch.add_argument(flag, required=True)
    launch.add_argument("--cwd", default=os.getcwd())
    for key in ("model", "thinking"):
        launch.add_argument(f"--{key}", default=os.environ.get(f"GDD_{key.upper()}") or None)
    launch.add_argument("--max-time")
    launch.add_argument("--schema", help="stage-result schema; the answer's ```json block is checked against it")
    monitor = commands.add_parser("_watch", help=argparse.SUPPRESS)
    monitor.add_argument("--run-dir", required=True)
    support.add_detach_arguments(monitor)
    for name in ("status", "result", "answer", "kill", "tail"):
        sub = commands.add_parser(name)
        sub.add_argument("name")
        if name == "tail":
            sub.add_argument("lines", nargs="?", type=int, default=20)
    commands.add_parser("list")
    args = parser.parse_args(support.normalize_argv(sys.argv[1:] if argv is None else argv))
    if args.command == "start":
        return start(args)
    if args.command == "_watch":
        return watch(args)
    if args.command == "list":
        found = False
        for path in sorted(glob.glob(os.path.join(support.run_root(), "*", "*")), reverse=True):
            if support.read_state(path).get("backend") == "orca":
                state = refresh(path)
                print(f"{state['name']}  {state['state']}  dispatch={state.get('dispatch_id') or '-'}")
                found = True
        if not found:
            print("(no orca runs recorded)")
        return 0
    run_dir = find_run(args.name)
    state = kill(run_dir) if args.command == "kill" else refresh(run_dir)
    if args.command == "kill" and (problem := support.cleanup_supervisor(run_dir, state)):
        raise RuntimeError(problem)
    if args.command == "tail":
        with open(os.path.join(run_dir, "events.ndjson"), encoding="utf-8") as handle:
            sys.stdout.write("".join(handle.readlines()[-max(1, args.lines):]))
        return 0
    if args.command == "answer":
        answer = Path(run_dir, "answer.md")
        cached = os.path.isfile(answer)
        if state.get("state") in EXITS and not cached:
            with claim(os.path.join(run_dir, "refresh")):
                state = support.read_state(run_dir)
                fetch_answer(state)
                text = ""
                with suppress(OSError):
                    text = answer.read_text(encoding="utf-8")
                if state.get("result_schema") and text:
                    state.pop("result_error", None)
                    state.update(stage_result.record(run_dir, text, None, state["result_schema"]))
                publish(state)
            cached = os.path.isfile(answer)
        if state.get("state") not in EXITS or not cached:
            fallback = state.get("answer_argv") or [*(state.get("orca_argv") or ["orca"]), *read_argv(state)]
            raise RuntimeError(f"final assistant text unavailable ({state['state']}); "
                               f"worker-read argv: {json.dumps(fallback)}")
        sys.stdout.write(answer.read_text(encoding="utf-8"))
    else:
        print(json.dumps(state, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"orca-run: {error}", file=sys.stderr)
        sys.exit(1)
