#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Poll one PR's structured GitHub check rollup without retrying failed jobs.

Exit 0 on green and MERGEABLE CLEAN, 1 for failed checks, 2 for pending,
moved head or unreadable evidence, and 3 for usage or environment errors.
WATCH_POLL_SECONDS controls poll spacing (default 30); GH_BIN selects gh.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import FrameType
from typing import Literal

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
sys.dont_write_bytecode = True
import agent_run
import gdd_process

PR_FIELDS = "headRefOid,mergeable,mergeStateStatus,statusCheckRollup,url"
PASS_CONCLUSIONS = {"SUCCESS", "SKIPPED", "NEUTRAL"}


def env_seconds(key: str, default: float) -> float:
    raw = (os.environ.get(key) or "").strip()
    try:
        value = float(raw)
    except ValueError:
        return float(default)
    return value if value > 0 else float(default)


def run(argv: list[str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a helper, capturing everything; never inherits the caller's console state."""
    return gdd_process.run(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


# (bucket, raw status or conclusion, check name, details URL)
type CheckState = tuple[Literal["pass", "fail", "pending"], str, object, object]


def check_state(row: object) -> CheckState:
    if not isinstance(row, dict):
        raise ValueError("expected a check object in statusCheckRollup")
    kind = row.get("__typename")
    if kind == "CheckRun":
        status = row.get("status")
        if not isinstance(status, str) or not status:
            raise ValueError("CheckRun is missing status")
        if status != "COMPLETED":
            return "pending", status, row.get("name"), row.get("detailsUrl")
        conclusion = row.get("conclusion")
        if not isinstance(conclusion, str) or not conclusion:
            raise ValueError("completed CheckRun is missing conclusion")
        return (
            "pass" if conclusion in PASS_CONCLUSIONS else "fail",
            conclusion,
            row.get("name"),
            row.get("detailsUrl"),
        )
    if kind == "StatusContext":
        state = row.get("state")
        if state == "SUCCESS":
            bucket = "pass"
        elif state in ("PENDING", "EXPECTED"):
            bucket = "pending"
        elif state in ("FAILURE", "ERROR"):
            bucket = "fail"
        else:
            raise ValueError("StatusContext is missing a recognized state")
        return bucket, state, row.get("context"), row.get("targetUrl")
    raise ValueError(f"unrecognized statusCheckRollup type: {kind!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", metavar="PR")
    parser.add_argument("--max-polls", type=int, default=40)
    parser.add_argument("--logfile", help="default: ci-watch-<head7>.log at the repository root")
    try:
        args = parser.parse_args(argv)
        if args.max_polls < 1:
            parser.error("--max-polls must be positive")
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    poll_seconds = env_seconds("WATCH_POLL_SECONDS", 30)
    gh = shutil.which(os.environ.get("GH_BIN") or "gh")
    if not gh:
        print("watch-pr-checks: gh not found on PATH (set GH_BIN)", file=sys.stderr)
        return 3
    if problem := agent_run.shim_hazard(gh, [args.pr]):
        print(f"watch-pr-checks: {problem}; point GH_BIN at the real executable", file=sys.stderr)
        return 3

    top = run(["git", "rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        print("watch-pr-checks: not inside a git repository", file=sys.stderr)
        return 3
    repo_root = top.stdout.strip()
    revision = run(["git", "-C", repo_root, "rev-parse", "--verify", "HEAD"])
    if revision.returncode != 0:
        print("watch-pr-checks: cannot resolve HEAD", file=sys.stderr)
        return 3
    head = revision.stdout.strip()
    log_path = args.logfile or os.path.join(repo_root, f"ci-watch-{head[:7]}.log")

    def log(message: str) -> None:
        line = f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] {message}"
        print(line, flush=True)
        try:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError as exc:
            print(f"watch-pr-checks: cannot write {log_path}: {exc}", file=sys.stderr)

    log(f"watching PR {args.pr} at head {head} (log: {log_path})")
    child_env = dict(os.environ, GH_NO_SPINNER="1")
    command = [*agent_run.command_prefix(gh), "pr", "view", "--json", PR_FIELDS, "--", args.pr]
    for poll in range(1, args.max_polls + 1):
        snapshot = gdd_process.run(
            command, cwd=repo_root, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, env=child_env,
        )
        log(f"poll {poll}")
        if snapshot.returncode != 0:
            log(f"  gh pr view exited {snapshot.returncode}: {snapshot.stderr.strip()}")
            return 2
        try:
            pr = json.loads(snapshot.stdout)
            if not isinstance(pr, dict) or not isinstance(pr.get("headRefOid"), str):
                raise ValueError("missing PR headRefOid")
            if pr["headRefOid"] != head:
                log(f"  head moved: watched {head}, observed {pr['headRefOid']}")
                return 2
            rows = pr.get("statusCheckRollup")
            if not isinstance(rows, list):
                raise ValueError("missing statusCheckRollup array")
            if not all(isinstance(pr.get(field), str) and pr[field]
                       for field in ("mergeable", "mergeStateStatus")):
                raise ValueError("missing PR mergeable or mergeStateStatus")
            checks = [check_state(row) for row in rows]
        except ValueError as exc:
            log(f"  unreadable PR evidence: {exc}")
            return 2

        failed = pending = False
        for bucket, state, name, link in checks:
            if bucket == "fail":
                failed = True
                url = link or pr.get("url") or "(no link)"
                log(f"  {name or '(unnamed)'}: {state} - {url}; cause not established")
            elif bucket == "pending":
                pending = True
        if failed:
            return 1
        if not checks:
            log("  no checks registered yet")
        elif pending:
            log("  checks pending")
        elif pr["mergeable"] == "MERGEABLE" and pr["mergeStateStatus"] == "CLEAN":
            log("CI green")
            return 0
        else:
            log(f"  checks passed; PR mergeable={pr['mergeable']} state={pr['mergeStateStatus']}")
        if poll < args.max_polls:
            time.sleep(poll_seconds)

    log(f"still pending after {args.max_polls} polls")
    return 2


def _interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    try:
        signal.signal(signal.SIGINT, _interrupt)
    except (ValueError, OSError):
        pass
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("watch-pr-checks: interrupted", file=sys.stderr)
        sys.exit(130)
