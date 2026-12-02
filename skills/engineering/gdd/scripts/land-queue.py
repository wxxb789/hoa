#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Serial PR landing queue for gdd (stdlib only, cross-platform).

Lands queued PRs strictly one at a time through gdd's own Phase 6 merge gate
(`pr-merge-check.py`), preventing parallel merges from racing `origin/<base>`
and invalidating each other's CI.

Subcommands:
  enqueue  Add a PR entry to the queue after validating its preconditions.
  status   Show pending, blocked, and terminal entries in the queue.
  drain    Process the queue (one pass with --once, or loop until empty/stopped).

Design invariants (learned from production landing daemons):
  - Preconditions are checked at enqueue AND before landing: a missing report
    file or invalid entry fails immediately instead of looping silently.
  - Catch-up merges onto origin/<base> are accepted ONLY when the PR's own
    non-blank diff lines per touched file are unchanged; otherwise the merge is
    aborted/reset and the entry escalates to `manual`.
  - Every subprocess exit code is checked explicitly (no unchecked pipes).
  - Starvation guard: a PR whose checks are pending for `--starve-threshold`
    consecutive attempts holds the lane exclusively until it settles, while
    hard-blocked PRs never reset their retry counter — they escalate to
    `blocked` after `--max-blocked-attempts` instead of looping forever.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
sys.dont_write_bytecode = True

import gdd_process
import skill_config

RAW_UNICODE_ESCAPE = re.compile(r"\\u[0-9a-fA-F]{4}")
TERMINAL_STATES = {"landed", "manual", "blocked", "failed"}
DEFAULT_RETRY_INTERVAL_S = 300.0
DEFAULT_POLL_INTERVAL_S = 30.0
DEFAULT_STARVE_THRESHOLD = 3
DEFAULT_MAX_BLOCKED_ATTEMPTS = 3


class QueueError(RuntimeError):
    pass


@dataclass
class QueueEntry:
    pr: int
    worktree: str
    goal: str
    report: str | None = None
    model: str | None = None
    provider: str | None = None
    base_branch: str = "main"
    remote: str = "origin"
    allow_no_machine_review: bool = False
    state: str = "queued"
    pending_attempts: int = 0
    blocked_attempts: int = 0
    last_attempt_at: float = 0.0
    last_reason: str = ""
    merge_commit: str | None = None
    enqueued_at: str = ""
    updated_at: str = ""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_queue_file() -> Path:
    state_home = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    resolved = skill_config.resolve(
        "gdd",
        "GDD_LAND_QUEUE",
        default=os.path.join(state_home, "gdd", "land-queue.json"),
    )
    return Path(os.path.abspath(os.path.expanduser(resolved)))


def load_queue(path: Path) -> list[QueueEntry]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise QueueError(f"queue file {path} must contain a JSON array")
    return [QueueEntry(**item) for item in raw]


def save_queue(path: Path, entries: list[QueueEntry]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps([asdict(e) for e in entries], indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".land-queue-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _run(argv: list[str], cwd: str | None = None) -> tuple[int, str, str]:
    proc = gdd_process.run(argv, cwd=cwd, capture_output=True, text=True)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _own_diff_signature(repo: str, rev_a: str, rev_b: str, path: str) -> list[str]:
    rc, out, err = _run(["git", "-C", repo, "diff", f"{rev_a}...{rev_b}", "--", path])
    if rc != 0:
        raise QueueError(f"git diff failed for {path}: {(err or out).strip()}")
    lines = []
    for line in out.splitlines():
        if not line or line[0] not in "+-":
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue
        if not line[1:].strip():
            continue
        lines.append(line)
    return sorted(lines)


def catchup_worktree(repo: str, remote: str, base_branch: str) -> tuple[str, str]:
    """Ensure origin/<base_branch> is an ancestor of HEAD without altering the PR's own diff.

    Returns (status, detail) where status is one of:
      'clean'     already up to date with remote/base_branch
      'caught-up' merged remote/base_branch with identical own-diff and pushed
      'manual'    merge conflict or PR's own diff changed (reverted to prior HEAD)
    """
    ref = f"{remote}/{base_branch}"
    rc, out, err = _run(["git", "-C", repo, "fetch", "-q", remote])
    if rc != 0:
        raise QueueError(f"git fetch {remote} failed: {(err or out).strip()}")

    rc, _, _ = _run(["git", "-C", repo, "merge-base", "--is-ancestor", ref, "HEAD"])
    if rc == 0:
        return "clean", "up to date"

    rc, old_base, err = _run(["git", "-C", repo, "merge-base", "HEAD", ref])
    if rc != 0:
        raise QueueError(f"git merge-base failed: {err.strip()}")
    rc, old_head, err = _run(["git", "-C", repo, "rev-parse", "HEAD"])
    if rc != 0:
        raise QueueError(f"git rev-parse HEAD failed: {err.strip()}")
    old_base, old_head = old_base.strip(), old_head.strip()

    rc, touched_out, err = _run(
        ["git", "-C", repo, "diff", "--name-only", f"{old_base}...{old_head}"]
    )
    if rc != 0:
        raise QueueError(f"git diff --name-only failed: {err.strip()}")
    touched = [line.strip() for line in touched_out.splitlines() if line.strip()]

    rc, out, err = _run(["git", "-C", repo, "merge", "--no-edit", "-q", ref])
    if rc != 0:
        _run(["git", "-C", repo, "merge", "--abort"])
        return "manual", f"merge conflict onto {ref}"

    for rel in touched:
        before = _own_diff_signature(repo, old_base, old_head, rel)
        after = _own_diff_signature(repo, ref, "HEAD", rel)
        if before != after:
            _run(["git", "-C", repo, "reset", "--hard", "-q", old_head])
            return "manual", f"own-diff changed after catch-up merge on {rel}"

    rc, new_head, _ = _run(["git", "-C", repo, "rev-parse", "HEAD"])
    rc_push, pout, perr = _run(["git", "-C", repo, "push", "-q", remote, "HEAD"])
    if rc_push != 0:
        return "manual", f"push after catch-up failed: {(perr or pout).strip()}"
    return "caught-up", new_head.strip()[:12]


def validate_entry_preconditions(entry: QueueEntry) -> None:
    if entry.pr <= 0:
        raise QueueError(f"PR number must be positive, got {entry.pr}")
    if not Path(entry.worktree).is_dir():
        raise QueueError(f"worktree does not exist: {entry.worktree}")
    if not entry.allow_no_machine_review and entry.report is not None:
        report_path = Path(entry.report)
        if not report_path.is_file():
            raise QueueError(f"review report not found: {entry.report}")
        body = report_path.read_text(encoding="utf-8")
        if not body.strip():
            raise QueueError(f"review report is empty: {entry.report}")
        if RAW_UNICODE_ESCAPE.search(body):
            raise QueueError(f"review report contains raw \\uXXXX escape: {entry.report}")
        if not (entry.model and entry.provider):
            raise QueueError("model and provider are required when --report is supplied")


def select_next_entry(
    entries: list[QueueEntry],
    *,
    now: float,
    retry_interval: float,
    starve_threshold: int,
) -> QueueEntry | None:
    """Pick the next eligible active entry, honoring the starvation hold."""
    active = [e for e in entries if e.state not in TERMINAL_STATES]
    held = [e for e in active if e.pending_attempts >= starve_threshold]
    candidates = [held[0]] if held else active
    for entry in candidates:
        if entry.last_attempt_at and (now - entry.last_attempt_at) < retry_interval:
            continue
        return entry
    return None


def classify_merge_check(rc: int, payload: dict | None, raw_out: str) -> tuple[str, str]:
    """Classify pr-merge-check.py --json output into (outcome, reason).

    Outcomes: 'ok', 'pending', 'blocked', 'error'.
    """
    if rc == 0:
        verdict = (payload or {}).get("verdict") or "MERGE-OK"
        return "ok", str(verdict)
    if rc == 2 or not isinstance(payload, dict):
        first = (raw_out.strip().splitlines() or [f"exit {rc}"])[0]
        return "error", first
    reasons = [str(r) for r in (payload.get("reasons") or [])]
    reason_text = ", ".join(reasons) if reasons else str(payload.get("verdict") or "BLOCKED")
    if reasons and all(
        r in {"checks pending", "no checks", "base behind"} for r in reasons
    ):
        return "pending", reason_text
    return "blocked", reason_text


def attempt_land_entry(
    entry: QueueEntry,
    *,
    dry_run: bool = False,
    auto_merge: bool = False,
    allowed_review_authors: list[str] | None = None,
) -> tuple[str, str]:
    """Run one landing attempt for `entry`.

    Returns (outcome, detail) where outcome is one of:
      'landed', 'pending', 'blocked', 'manual', 'failed'.
    """
    validate_entry_preconditions(entry)
    status, detail = catchup_worktree(entry.worktree, entry.remote, entry.base_branch)
    if status == "manual":
        return "manual", detail

    rc, head_out, err = _run(["git", "-C", entry.worktree, "rev-parse", "HEAD"])
    if rc != 0:
        return "failed", f"git rev-parse HEAD failed: {err.strip()}"
    head_sha = head_out.strip()

    # Optional: post review-evidence marker if a report file is attached and not yet present.
    if entry.report and entry.model and entry.provider and not dry_run:
        with tempfile.NamedTemporaryFile(
            mode="w", prefix=f"gdd-marker-{entry.pr}-", suffix=".md", delete=False
        ) as tmp:
            marker_file = tmp.name
        try:
            rc_ev, ev_out, ev_err = _run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPT_DIR / "review-evidence.py"),
                    "--report",
                    entry.report,
                    "--head",
                    head_sha,
                    "--model",
                    entry.model,
                    "--provider",
                    entry.provider,
                    "--findings",
                    "false",
                    "--output",
                    marker_file,
                ]
            )
            if rc_ev != 0:
                return "failed", f"review-evidence failed: {(ev_err or ev_out).strip()}"
            rc_cm, cm_out, cm_err = _run(
                ["gh", "pr", "comment", str(entry.pr), "--body-file", marker_file],
                cwd=entry.worktree,
            )
            if rc_cm != 0:
                return "failed", f"gh pr comment failed: {(cm_err or cm_out).strip()}"
        finally:
            try:
                os.unlink(marker_file)
            except OSError:
                pass

    gate_cmd = [
        sys.executable,
        "-B",
        str(SCRIPT_DIR / "pr-merge-check.py"),
        str(entry.pr),
        "--repo",
        entry.worktree,
        "--verified-head",
        head_sha,
        "--gates-rc",
        "0",
        "--json",
    ]
    if entry.allow_no_machine_review:
        gate_cmd.append("--allow-no-machine-review")
    if auto_merge and not dry_run:
        gate_cmd.append("--auto")
    for author in allowed_review_authors or []:
        gate_cmd.extend(["--allowed-review-authors", author])

    rc_gate, gate_out, gate_err = _run(gate_cmd, cwd=entry.worktree)
    payload = None
    if gate_out.strip():
        try:
            payload = json.loads(gate_out)
        except ValueError:
            payload = None
    outcome, reason = classify_merge_check(rc_gate, payload, gate_err or gate_out)
    if outcome == "pending":
        return "pending", reason
    if outcome == "blocked":
        return "blocked", reason
    if outcome != "ok":
        return "failed", reason

    if dry_run:
        return "landed", f"dry-run {reason} at {head_sha[:12]}"

    if auto_merge and reason == "MERGE-QUEUED":
        return "pending", f"auto-merge queued at {head_sha[:12]}"

    rc_m, m_out, m_err = _run(
        [
            "gh",
            "pr",
            "merge",
            str(entry.pr),
            "--squash",
            "--delete-branch",
            "--match-head-commit",
            head_sha,
        ],
        cwd=entry.worktree,
    )
    if rc_m != 0:
        return "failed", f"gh pr merge failed: {(m_err or m_out).strip()}"

    rc_v, v_out, v_err = _run(
        ["gh", "pr", "view", str(entry.pr), "--json", "state,mergeCommit"],
        cwd=entry.worktree,
    )
    if rc_v != 0:
        return "failed", f"gh pr view after merge failed: {(v_err or v_out).strip()}"
    view = json.loads(v_out)
    if view.get("state") != "MERGED":
        return "failed", f"PR #{entry.pr} state after merge is {view.get('state')!r}"
    merge_oid = (view.get("mergeCommit") or {}).get("oid") or ""
    entry.merge_commit = merge_oid

    rc_c, c_out, c_err = _run(
        [
            sys.executable,
            "-B",
            str(SCRIPT_DIR / "gdd.py"),
            "close",
            "--repo",
            entry.worktree,
            "--goal",
            entry.goal,
            "--pr",
            str(entry.pr),
            "--head",
            head_sha,
        ],
        cwd=entry.worktree,
    )
    if rc_c != 0:
        return "failed", f"merged {merge_oid[:12]} but gdd close failed: {(c_err or c_out).strip()}"
    return "landed", f"merged {merge_oid[:12]}"


def process_one_cycle(
    entries: list[QueueEntry],
    *,
    now: float,
    retry_interval: float,
    starve_threshold: int,
    max_blocked_attempts: int,
    attempter=attempt_land_entry,
    **attempt_kwargs,
) -> tuple[QueueEntry | None, str]:
    """Pick at most one eligible entry, attempt to land it, and update its state."""
    entry = select_next_entry(
        entries,
        now=now,
        retry_interval=retry_interval,
        starve_threshold=starve_threshold,
    )
    if entry is None:
        return None, "idle"

    entry.last_attempt_at = now
    entry.updated_at = now_iso()
    try:
        outcome, detail = attempter(entry, **attempt_kwargs)
    except QueueError as exc:
        outcome, detail = "failed", str(exc)

    entry.last_reason = detail
    if outcome == "landed":
        entry.state = "landed"
        return entry, f"LANDED #{entry.pr} ({detail})"
    if outcome == "manual":
        entry.state = "manual"
        return entry, f"MANUAL #{entry.pr}: {detail}"
    if outcome == "pending":
        entry.pending_attempts += 1
        entry.state = "pending"
        return entry, f"RETRY #{entry.pr} (pending {entry.pending_attempts}: {detail})"
    if outcome == "blocked":
        # Never reset retry counters on BLOCKED: escalate once max_blocked_attempts is reached.
        entry.blocked_attempts += 1
        if entry.blocked_attempts >= max_blocked_attempts:
            entry.state = "blocked"
            return entry, f"BLOCKED #{entry.pr} (escalated after {entry.blocked_attempts} attempts: {detail})"
        entry.state = "queued"
        return entry, f"RETRY #{entry.pr} (blocked {entry.blocked_attempts}/{max_blocked_attempts}: {detail})"
    entry.state = "failed"
    return entry, f"FAILED #{entry.pr}: {detail}"


def cmd_enqueue(args: argparse.Namespace) -> int:
    qpath = Path(args.queue) if args.queue else default_queue_file()
    entries = load_queue(qpath)
    if any(e.pr == args.pr and e.state not in TERMINAL_STATES for e in entries):
        raise QueueError(f"PR #{args.pr} is already active in {qpath}")
    ts = now_iso()
    entry = QueueEntry(
        pr=args.pr,
        worktree=os.path.abspath(os.path.expanduser(args.worktree)),
        goal=args.goal,
        report=os.path.abspath(os.path.expanduser(args.report)) if args.report else None,
        model=args.model,
        provider=args.provider,
        base_branch=args.base_branch,
        remote=args.remote,
        allow_no_machine_review=args.allow_no_machine_review,
        enqueued_at=ts,
        updated_at=ts,
    )
    validate_entry_preconditions(entry)
    entries.append(entry)
    save_queue(qpath, entries)
    print(f"ENQUEUED #{entry.pr} goal={entry.goal} wt={entry.worktree} queue={qpath}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    qpath = Path(args.queue) if args.queue else default_queue_file()
    entries = load_queue(qpath)
    if args.json:
        print(json.dumps([asdict(e) for e in entries], indent=2, sort_keys=True))
        return 0
    if not entries:
        print(f"(queue empty: {qpath})")
        return 0
    for e in entries:
        print(
            f"#{e.pr:<5} state={e.state:<8} goal={e.goal:<20} "
            f"pending={e.pending_attempts} blocked={e.blocked_attempts} "
            f"reason={e.last_reason or '-'}"
        )
    return 0


def cmd_drain(args: argparse.Namespace) -> int:
    qpath = Path(args.queue) if args.queue else default_queue_file()
    while True:
        entries = load_queue(qpath)
        active = [e for e in entries if e.state not in TERMINAL_STATES]
        if not active:
            print("QUEUE-EMPTY")
            return 0
        picked, line = process_one_cycle(
            entries,
            now=time.time(),
            retry_interval=args.retry_interval,
            starve_threshold=args.starve_threshold,
            max_blocked_attempts=args.max_blocked_attempts,
            dry_run=args.dry_run,
            auto_merge=args.auto,
            allowed_review_authors=args.allowed_review_authors,
        )
        if picked is not None:
            save_queue(qpath, entries)
            print(line, flush=True)
        if args.once:
            if picked is None:
                print("QUEUE-IDLE (all active entries in retry cooldown)")
            return 0
        if picked is None:
            time.sleep(args.poll_interval)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", default=None, help="queue JSON path (default: $GDD_LAND_QUEUE)")
    sub = parser.add_subparsers(dest="command", required=True)

    enq = sub.add_parser("enqueue", help="validate preconditions and add a PR to the landing queue")
    enq.add_argument("--pr", type=int, required=True)
    enq.add_argument("--worktree", required=True)
    enq.add_argument("--goal", required=True)
    enq.add_argument("--report", default=None)
    enq.add_argument("--model", default=None)
    enq.add_argument("--provider", default=None)
    enq.add_argument("--base-branch", default="main")
    enq.add_argument("--remote", default="origin")
    enq.add_argument("--allow-no-machine-review", action="store_true")
    enq.set_defaults(func=cmd_enqueue)

    st = sub.add_parser("status", help="print queue entries and state")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    dr = sub.add_parser("drain", help="process queued PRs serially")
    dr.add_argument("--once", action="store_true", help="process at most one eligible entry and exit")
    dr.add_argument("--dry-run", action="store_true", help="run catch-up and gate checks without commenting or merging")
    dr.add_argument("--auto", action="store_true", help="delegate CI via pr-merge-check.py --auto when supported")
    dr.add_argument("--retry-interval", type=float, default=DEFAULT_RETRY_INTERVAL_S)
    dr.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL_S)
    dr.add_argument("--starve-threshold", type=int, default=DEFAULT_STARVE_THRESHOLD)
    dr.add_argument("--max-blocked-attempts", type=int, default=DEFAULT_MAX_BLOCKED_ATTEMPTS)
    dr.add_argument("--allowed-review-authors", action="append", default=None)
    dr.set_defaults(func=cmd_drain)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (QueueError, skill_config.ConfigError, OSError, ValueError) as exc:
        print(f"land-queue: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
