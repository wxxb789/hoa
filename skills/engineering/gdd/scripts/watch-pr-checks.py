#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""watch-pr-checks.py — bounded CI poller for one PR, with infra-only auto-rerun.

Cross-platform, no bash. Why it exists at all: a job that dies in under a minute on a download step
(curl 5xx while installing a pinned binary) is infra, not your diff. Rerunning it
by hand costs a round trip per occurrence; rerunning it unbounded turns a broken
job green-adjacent by attrition. This bounds both.

Usage:
    watch-pr-checks.py <PR> [max_reruns] [max_polls] [logfile]
    defaults: max_reruns=2  max_polls=40  logfile=<repo>/ci-watch-<head7>.log

Exit: 0 all checks passed and the PR is MERGEABLE CLEAN · 1 a check failed for
real · 2 still pending, or the PR head moved while watching · 3 usage or
environment error.

Configuration (the `.sh` hard-codes these; they are knob-tunable here so a test can
drive the whole state machine in a second, and an operator can widen the window on
a slow runner):

    WATCH_POLL_SECONDS         wait between polls (default 30)
    WATCH_FAST_FAIL_SECONDS    a failing job shorter than this is infra (default 60)
    WATCH_RERUN_WAIT_SECONDS   wait after a rerun before polling again (default 20)
    GH_BIN                     the GitHub CLI (default: gh, resolved through PATH)

The log records every poll and its raw output, plus what was decided and why — the
`gh run rerun <id> --failed` line names the job and its duration, so a reader can
disagree with the infra call instead of trusting it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

import agent_run
import gdd_process

NO_CHECKS_RE = re.compile(r"no checks reported|no check runs found", re.IGNORECASE)
RUN_ID_RE = re.compile(r"runs/(\d+)")
CHECKS_JSON_FIELDS = "name,state,bucket,startedAt,completedAt,link"
PASS_BUCKETS = {"pass", "skipping", "neutral"}
FAIL_BUCKETS = {"fail", "cancel"}
PENDING_BUCKETS = {"pending"}


def env_seconds(key, default):
    raw = (os.environ.get(key) or "").strip()
    try:
        value = float(raw)
    except ValueError:
        return float(default)
    return value if value > 0 else float(default)


def run(argv, cwd=None):
    """Run a helper, capturing everything; never inherits the caller's console state."""
    return gdd_process.run(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def parse_iso_timestamp(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def check_duration_seconds(check: dict) -> tuple[float | None, str]:
    """Return (duration_seconds, label) from startedAt/completedAt ISO timestamps.

    Missing, unparseable, or negative durations return (None, '-') so callers fail
    closed and never treat an unreadable duration as an infra-sized 0s failure.
    """
    started = parse_iso_timestamp(check.get("startedAt"))
    completed = parse_iso_timestamp(check.get("completedAt"))
    if started is None or completed is None:
        return None, "-"
    elapsed = (completed - started).total_seconds()
    if elapsed < 0:
        return None, "-"
    total = int(elapsed)
    if total < 60:
        return elapsed, f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return elapsed, f"{minutes}m{secs}s"
    hours, minutes = divmod(minutes, 60)
    return elapsed, f"{hours}h{minutes}m{secs}s"


def classify_bucket(check: dict) -> str:
    """Fail-closed bucket classification matching pr-merge-check.py semantics."""
    raw = str(check.get("bucket") or "").strip().lower()
    if raw in PASS_BUCKETS:
        return "pass"
    if raw in FAIL_BUCKETS:
        return "fail"
    if raw in PENDING_BUCKETS:
        return "pending"
    return "pending"
def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or len(argv) > 4:
        print(
            "usage: watch-pr-checks.py <PR> [max_reruns] [max_polls] [logfile]",
            file=sys.stderr,
        )
        return 3
    pull_request = argv[0]
    try:
        max_reruns = int(argv[1]) if len(argv) > 1 else 2
        max_polls = int(argv[2]) if len(argv) > 2 else 40
    except ValueError:
        print(
            "watch-pr-checks: max_reruns and max_polls must be integers; "
            f"got {argv[1:3]!r}",
            file=sys.stderr,
        )
        return 3
    poll_seconds = env_seconds("WATCH_POLL_SECONDS", 30)
    fast_fail_seconds = env_seconds("WATCH_FAST_FAIL_SECONDS", 60)
    rerun_wait = env_seconds("WATCH_RERUN_WAIT_SECONDS", 20)
    gh = shutil.which(os.environ.get("GH_BIN") or "gh")
    if not gh:
        print("watch-pr-checks: gh not found on PATH (set GH_BIN)", file=sys.stderr)
        return 3
    if problem := agent_run.shim_hazard(gh, [pull_request]):
        print(f"watch-pr-checks: {problem}; point GH_BIN at the real executable", file=sys.stderr)
        return 3

    top = run(["git", "rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        print("watch-pr-checks: not inside a git repository", file=sys.stderr)
        return 3
    repo_root = top.stdout.strip()
    head = run(["git", "-C", repo_root, "rev-parse", "--short", "HEAD"]).stdout.strip()
    log_path = argv[3] if len(argv) > 3 else os.path.join(repo_root, f"ci-watch-{head}.log")

    def log(message):
        line = f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] {message}"
        print(line, flush=True)
        try:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError as exc:
            print(f"watch-pr-checks: cannot write {log_path}: {exc}", file=sys.stderr)

    def append(text):
        try:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(text if text.endswith("\n") else text + "\n")
        except OSError:
            pass

    log(f"watching PR #{pull_request} at head {head} (log: {log_path})")
    child_env = dict(os.environ)
    # Headless gh otherwise prints 'open terminal failed: not a terminal'.
    child_env["GH_NO_SPINNER"] = "1"

    def gh_run(args):
        return gdd_process.run(
            [*agent_run.command_prefix(gh), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=child_env,
        )

    reruns = 0
    poll = 0
    while poll < max_polls:
        poll += 1
        checks = gh_run(["pr", "checks", pull_request, "--json", CHECKS_JSON_FIELDS])
        stdout = checks.stdout or ""
        stderr = checks.stderr or ""
        output = stdout + stderr
        log(f"poll {poll}")
        append(output.rstrip())

        # Immediately after a push GitHub lists no checks at all and `gh pr checks`
        # exits 1 with "no checks reported": reading that as "nothing left to wait for"
        # declares a false green before the matrix has registered.
        if NO_CHECKS_RE.search(output):
            log(f"  poll {poll}: no checks registered yet")
            time.sleep(poll_seconds)
            continue
        try:
            items = json.loads(stdout)
        except ValueError:
            log(f"  poll {poll}: unreadable JSON from gh pr checks")
            time.sleep(poll_seconds)
            continue
        if not isinstance(items, list) or not items:
            log(f"  poll {poll}: no check rows registered yet")
            time.sleep(poll_seconds)
            continue
        if any(not isinstance(item, dict) for item in items):
            log(f"  poll {poll}: malformed check entry in gh pr checks JSON")
            time.sleep(poll_seconds)
            continue

        classified = [(item, classify_bucket(item)) for item in items]
        if any(bucket == "pending" for _, bucket in classified):
            time.sleep(poll_seconds)
            continue

        failed = [item for item, bucket in classified if bucket == "fail"]
        real_failure = False
        reran = False
        for item in failed:
            name = str(item.get("name") or "<unnamed>")
            raw_bucket = str(item.get("bucket") or "").strip().lower()
            seconds, label = check_duration_seconds(item)
            if seconds is None:
                log(
                    f"  unreadable duration for {name} (startedAt={item.get('startedAt')!r}, "
                    f"completedAt={item.get('completedAt')!r}); failing closed (not infra-eligible)"
                )
            if (
                raw_bucket == "fail"
                and seconds is not None
                and seconds < fast_fail_seconds
                and reruns < max_reruns
            ):
                link = str(item.get("link") or "")
                found = RUN_ID_RE.search(link)
                run_id = found.group(1) if found else ""
                log(
                    f"infra-looking fail: {name} ({label}) -> "
                    f"gh run rerun {run_id or '<no run id>'} --failed"
                )
                if run_id:
                    rerun = gh_run(["run", "rerun", run_id, "--failed"])
                    append((rerun.stdout or "") + (rerun.stderr or ""))
                reruns += 1
                reran = True
                break
            log(f"real fail: {name} ({raw_bucket}, {label})")
            real_failure = True
        if reran:
            time.sleep(rerun_wait)
            continue
        if real_failure:
            log(f"CI failed after {reruns} infra rerun(s)")
            return 1
        view = gh_run(
            [
                "pr",
                "view",
                pull_request,
                "--json",
                "mergeable,mergeStateStatus,headRefOid",
                "--jq",
                r'"\(.mergeable) \(.mergeStateStatus) \(.headRefOid)"',
            ]
        )
        state_line = (view.stdout or view.stderr or "").strip()
        append(state_line)
        observed_head = state_line.split(" ")[-1] if state_line else ""
        if observed_head and not observed_head.startswith(head):
            log(f"head moved: watching {head} but the PR is at {observed_head}")
            return 2
        if not state_line.startswith("MERGEABLE CLEAN"):
            log(f"  poll {poll}: checks done, merge state not CLEAN yet")
            time.sleep(poll_seconds)
            continue
        log("CI green")
        return 0

    log(f"still pending after {max_polls} polls")
    return 2


def _interrupt(_signum, _frame):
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
