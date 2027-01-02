#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Serial PR landing queue (stdlib only, cross-platform).

Lands queued PRs strictly one at a time through the exact-head merge gate
(`pr-merge-check.py`), preventing parallel merges from racing `origin/<base>`
and invalidating each other's CI.

Subcommands:
  enqueue  Add a PR entry to the queue after validating its preconditions.
  status   Show pending, blocked, and terminal entries in the queue.
  drain    Process the queue (one pass with --once, or loop until empty/stopped).

Design invariants (learned from production landing daemons):
  - Preconditions are checked at enqueue AND before landing: a missing report
    file, missing verdict, or invalid entry fails immediately instead of looping.
  - Review evidence is strictly bound to `reviewed_head` and the explicit
    `findings` and `blocking_findings` booleans; if HEAD moves (including via
    catch-up), landing stops with `manual` for a fresh review rather than
    restamping an old report.
  - Local gates run on the final HEAD (via `--gate` / `GDD_GATES`) or require
    pre-verified `--gates-rc` bound to that exact `verified_head`; `--gates-rc 0`
    is never fabricated.
  - Auto-merged PRs (`queued_auto`) poll live PR state to confirm `MERGED` and
    run the post-land command instead of re-entering the open-PR merge gate.
  - A confirmed merge runs one post-land command: the operator's hook (`--post-land`
    / `GDD_POST_LAND`), else `gdd.py close` of the gdd package installed beside this
    one, else nothing. It gets `--repo WORKTREE --goal GOAL --pr N --head SHA`; a
    failing one stays `close_pending` and is retried without re-merging.
  - `--dry-run` skips remote/worktree mutations (`catchup_worktree`, marker comments,
    merge, queue writes) while still executing local read-only gate/merge checks.
  - Queue file updates are lock-serialized and reconciled against the latest
    on-disk queue after each landing attempt so concurrent enqueues are never lost.
"""
from __future__ import annotations

# Python 3.15 defers these until first use (PEP 810); older interpreters import eagerly.
__lazy_modules__ = ["gdd_process", "hashlib", "operator_commands", "shlex", "skill_config", "tempfile"]
import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
sys.dont_write_bytecode = True

import gdd_process
import skill_config
from operator_commands import configured_list, split_command

RAW_UNICODE_ESCAPE = re.compile(r"\\u[0-9a-fA-F]{4}")
FULL_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
TERMINAL_STATES = {"landed", "manual", "blocked", "failed"}
VALID_OK_VERDICTS = {"MERGE-OK", "MERGE-QUEUED"}
RETRYABLE_REASONS = {"checks pending", "no checks", "base behind"}
DEFAULT_RETRY_INTERVAL_S = 300.0
DEFAULT_POLL_INTERVAL_S = 30.0
DEFAULT_STARVE_THRESHOLD = 3
DEFAULT_MAX_BLOCKED_ATTEMPTS = 3
DEFAULT_NO_PROGRESS_DEADLINE_S = 1800.0
LOCK_STALE_SECONDS = 300.0
LOCK_WAIT_SECONDS = 15.0
MERGE_CONFIRM_DELAYS_S = (0.0, 1.0, 2.0, 4.0)


class QueueError(RuntimeError):
    pass


@dataclass
class QueueEntry:
    pr: int
    worktree: str
    goal: str
    report: str | None = None
    reviewed_head: str | None = None
    findings: bool | None = None
    blocking_findings: bool | None = None
    model: str | None = None
    provider: str | None = None
    gates: list[str] = field(default_factory=list)
    verified_head: str | None = None
    gates_rc: int | None = None
    gate_receipt_head: str | None = None
    gate_receipt_config_hash: str | None = None
    gate_receipt_context: str | None = None
    base_branch: str = "main"
    remote: str = "origin"
    allow_no_machine_review: bool = False
    post_land: str | None = None
    state: str = "queued"
    queued_head: str | None = None
    marker_posted_head: str | None = None
    last_evaluated_head: str | None = None
    no_checks_grace_head: str | None = None
    pending_attempts: int = 0
    pending_since: float = 0.0
    blocked_attempts: int = 0
    last_attempt_at: float = 0.0
    last_reason: str = ""
    merge_commit: str | None = None
    merged_head: str | None = None
    close_attempts: int = 0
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
        default=os.path.join(state_home, "hoa", "gdd", "land-queue.json"),
        allow_repo=False,
    )
    return Path(os.path.abspath(os.path.expanduser(resolved)))


@contextlib.contextmanager
def queue_lock(path: Path, timeout: float = LOCK_WAIT_SECONDS) -> Generator[None]:
    """Cross-platform exclusive lock file for queue read-modify-write operations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    deadline = time.monotonic() + timeout
    fd = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            os.close(fd)
            fd = None
            break
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
                if age > LOCK_STALE_SECONDS:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise QueueError(f"timed out waiting for queue lock: {lock_path}")
            time.sleep(0.05)
    try:
        yield
    finally:
        lock_path.unlink(missing_ok=True)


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
        Path(tmp).unlink(missing_ok=True)
        raise


def reconcile_and_save_entry(path: Path, updated: QueueEntry) -> None:
    """Reload the latest queue under lock, update only `updated`, and save atomically."""
    with queue_lock(path):
        latest = load_queue(path)
        replaced = False
        for idx, item in enumerate(latest):
            if item.pr == updated.pr and item.enqueued_at == updated.enqueued_at:
                latest[idx] = updated
                replaced = True
                break
        if not replaced:
            latest.append(updated)
        save_queue(path, latest)


def _run(argv: list[str], cwd: str | None = None) -> tuple[int, str, str]:
    proc = gdd_process.run(argv, cwd=cwd, capture_output=True, text=True)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _canonical_path(path: str | Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(str(path)))))


def validate_git_worktree(worktree: str) -> str:
    """Verify `worktree` is a registered git worktree via `git worktree list --porcelain`."""
    expanded = os.path.abspath(os.path.expanduser(worktree))
    if not Path(expanded).is_dir():
        raise QueueError(f"worktree does not exist: {worktree}")
    rc, out, err = _run(["git", "-C", expanded, "worktree", "list", "--porcelain"])
    if rc != 0:
        detail = (err or out).strip() or f"exit {rc}"
        raise QueueError(f"worktree is not a valid git worktree ({worktree}): {detail}")
    registered = [line[9:].strip() for line in out.splitlines() if line.startswith("worktree ")]
    target = _canonical_path(expanded)
    for candidate in registered:
        if _canonical_path(candidate) == target:
            return expanded
    raise QueueError(
        f"worktree path {worktree!r} is not a registered git worktree root "
        f"(registered: {', '.join(registered) or 'none'})"
    )


def _confirm_pr_merged(
    entry: QueueEntry, *, delays: tuple[float, ...] = MERGE_CONFIRM_DELAYS_S
) -> tuple[bool, dict | None, str]:
    """Re-query `gh pr view` with bounded backoff; returns (is_merged, payload, detail)."""
    last_payload: dict | None = None
    last_detail = ""
    for delay in delays:
        if delay > 0:
            time.sleep(delay)
        rc_v, v_out, v_err = _run(
            ["gh", "pr", "view", str(entry.pr), "--json", "state,mergeCommit,headRefOid"],
            cwd=entry.worktree,
        )
        if rc_v != 0:
            last_detail = f"gh pr view failed: {(v_err or v_out).strip()}"
            continue
        try:
            view = json.loads(v_out)
        except ValueError as exc:
            last_detail = f"gh pr view returned invalid JSON: {exc}"
            continue
        last_payload = view
        state = view.get("state")
        if state == "MERGED":
            return True, view, "MERGED"
        last_detail = f"state={state!r}"
    return False, last_payload, last_detail or "no response"


def _cleanup_merged_branch_and_worktree(entry: QueueEntry, merged_head: str) -> None:
    """Best-effort local/remote branch and linked-worktree cleanup after confirming MERGED.

    Only deletes when local HEAD matches `merged_head` and `git worktree remove` succeeds cleanly
    (no `--force`), preserving any uncommitted work or post-merge local commits.
    """
    wt = Path(entry.worktree)
    if not merged_head or not (wt / ".git").exists():
        return
    rc_h, head_out, _ = _run(["git", "-C", entry.worktree, "rev-parse", "HEAD"])
    if rc_h != 0 or head_out.strip() != merged_head:
        return
    rc_b, b_out, _ = _run(["git", "-C", entry.worktree, "symbolic-ref", "--short", "HEAD"])
    branch = b_out.strip() if rc_b == 0 else ""
    if branch and branch != entry.base_branch:
        # Pin remote ref deletion to merged_head so post-merge remote pushes are preserved.
        _run([
            "git", "-C", entry.worktree, "push",
            f"--force-with-lease=refs/heads/{branch}:{merged_head}",
            entry.remote, f":refs/heads/{branch}",
        ])
    # Only remove clean linked worktrees (where `.git` is a file pointing at the common gitdir),
    # never the primary checkout (where `.git` is a directory) and never with `--force` so
    # uncommitted changes or untracked files are preserved.
    if (wt / ".git").is_file():
        rc_c, common_out, _ = _run(["git", "-C", entry.worktree, "rev-parse", "--git-common-dir"])
        if rc_c == 0 and common_out.strip():
            common = Path(common_out.strip())
            if not common.is_absolute():
                common = (wt / common).resolve()
            primary = common.parent
            if primary.is_dir() and _canonical_path(primary) != _canonical_path(wt):
                rc_rm, _, _ = _run(["git", "-C", str(primary), "worktree", "remove", str(wt)])
                if rc_rm == 0 and branch and branch != entry.base_branch:
                    _run(["git", "-C", str(primary), "branch", "-D", branch])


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


def resolve_configured_gates(cli_gates: list[str] | None, *, repo: str | Path | None = None) -> list[str]:
    return configured_list("GDD_GATES", cli_gates, repo=repo)


def resolve_post_land(flag: str | None, *, repo: str | Path) -> str | None:
    """The operator-only command that replaces gdd's close after a confirmed merge; None keeps it."""
    return skill_config.resolve("gdd", "GDD_POST_LAND", flag=flag, repo_root=repo, allow_repo=False)


def run_local_gates(worktree: str, gates: list[str]) -> tuple[int, str]:
    """Run each gate command in worktree; return (0, 'ok') or (rc, detail) on first failure."""
    for cmd_text in gates:
        argv = shlex.split(cmd_text)
        if not argv:
            raise QueueError("empty gate command")
        rc, out, err = _run(argv, cwd=worktree)
        if rc != 0:
            first = ((err or out).strip().splitlines() or [f"exit {rc}"])[0]
            return rc, f"gate {cmd_text!r} exited {rc}: {first}"
    return 0, "ok"


def gate_config_hash(gates: list[str]) -> str:
    """Stable SHA-256 digest of the ordered local gate command list."""
    payload = json.dumps(list(gates), separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def gate_execution_context(worktree: str) -> str:
    """Execution context identifier binding cached local gate receipts."""
    return f"wt={_canonical_path(worktree)}|py={sys.version_info.major}.{sys.version_info.minor}|os={sys.platform}"


def has_cached_gate_receipt(entry: QueueEntry, head_sha: str, cfg_hash: str, context: str) -> bool:
    """True iff a passing local gate receipt is cached for the exact (head, config, context)."""
    return (
        entry.gate_receipt_head == head_sha
        and entry.gate_receipt_config_hash == cfg_hash
        and entry.gate_receipt_context == context
    )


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
        if not entry.reviewed_head or not FULL_SHA_RE.fullmatch(entry.reviewed_head):
            raise QueueError("a full 40-hex reviewed_head is required when --report is supplied")
        if type(entry.findings) is not bool:
            raise QueueError("an explicit boolean findings verdict (--findings true|false) is required with --report")
        if type(entry.blocking_findings) is not bool:
            raise QueueError(
                "an explicit boolean blocking verdict (--blocking-findings true|false) "
                "is required with --report"
            )
        if entry.blocking_findings and not entry.findings:
            raise QueueError("blocking_findings=true requires findings=true")
    if entry.verified_head is not None and not FULL_SHA_RE.fullmatch(entry.verified_head):
        raise QueueError(f"verified_head must be a full 40-hex SHA, got {entry.verified_head!r}")
    if entry.gates_rc is not None and not entry.verified_head:
        raise QueueError("verified_head is required when gates_rc is supplied")
    if entry.post_land is not None:
        split_command(entry.post_land)


def select_next_entry(
    entries: list[QueueEntry], *, now: float, retry_interval: float,
    starve_threshold: int, no_progress_deadline: float = DEFAULT_NO_PROGRESS_DEADLINE_S,
) -> QueueEntry | None:
    """Pick the next eligible active entry, honoring close recovery and starvation hold.

    Entries in `close_pending` are always prioritized for quick finish without holding
    unrelated PRs in the merge lane. Only genuine `pending` CI entries holding within
    the no-progress deadline claim the exclusive starvation hold.
    """
    active = [e for e in entries if e.state not in TERMINAL_STATES]
    close_pending = [e for e in active if e.state == "close_pending"]
    for entry in close_pending:
        if entry.last_attempt_at and (now - entry.last_attempt_at) < retry_interval:
            continue
        return entry
    held = [
        e for e in active
        if e.state in {"pending", "queued_auto"} and e.pending_attempts >= starve_threshold
        and (no_progress_deadline <= 0 or not e.pending_since or (now - e.pending_since) < no_progress_deadline)
    ]
    candidates = [held[0]] if held else [e for e in active if e.state != "close_pending"]
    for entry in candidates:
        if entry.last_attempt_at and (now - entry.last_attempt_at) < retry_interval:
            continue
        return entry
    return None


def classify_merge_check(rc: int, payload: dict | None, raw_out: str) -> tuple[str, str]:
    """Classify pr-merge-check.py --json output into (outcome, reason).

    Outcomes: 'ok', 'pending', 'no_checks', 'base_behind', 'blocked', 'error'.
    Fail closed: rc == 0 requires a valid parsed JSON dict carrying an allowed
    verdict ('MERGE-OK' or 'MERGE-QUEUED'); missing or malformed JSON is 'error'.
    Multi-reason sets where EVERY reason is retryable ('checks pending', 'no checks',
    'base behind') stay retryable ('pending' if 'checks pending' is present, else
    'base_behind' if 'base behind' is present, else 'no_checks').
    """
    if rc == 0:
        if not isinstance(payload, dict):
            first = (raw_out.strip().splitlines() or ["missing JSON payload with exit 0"])[0]
            return "error", f"invalid merge-check JSON on exit 0: {first}"
        verdict = payload.get("verdict")
        if not isinstance(verdict, str) or verdict not in VALID_OK_VERDICTS:
            return "error", f"invalid merge-check verdict on exit 0: {verdict!r}"
        return "ok", verdict
    if rc == 2 or not isinstance(payload, dict):
        first = (raw_out.strip().splitlines() or [f"exit {rc}"])[0]
        return "error", first
    reasons = [str(r) for r in (payload.get("reasons") or [])]
    reason_text = ", ".join(reasons) if reasons else str(payload.get("verdict") or "BLOCKED")
    if reasons and all(r in RETRYABLE_REASONS for r in reasons):
        if "checks pending" in reasons:
            return "pending", reason_text
        if "base behind" in reasons:
            return "base_behind", reason_text
        return "no_checks", reason_text
    return "blocked", reason_text


def _close_merged_pr(entry: QueueEntry, head_sha: str, merge_oid: str, *, cleanup: bool = True) -> tuple[str, str]:
    entry.merge_commit = merge_oid
    entry.merged_head = head_sha
    step, note = "the post-land hook", ""
    # The merge already happened: whatever runs now, keep the entry retryable.
    try:
        hook = entry.post_land or resolve_post_land(None, repo=entry.worktree)
        # gdd is an optional flat sibling, not a declared dependency: it depends on this package.
        gdd_cli = SCRIPT_DIR.parents[1] / "gdd" / "scripts" / "gdd.py"
        command: list[str] = []
        if hook:
            command = split_command(hook)
        elif gdd_cli.is_file():
            step, command = "gdd close", [sys.executable, "-B", str(gdd_cli), "close"]
        else:
            note = " (no post-land hook; gdd not found)"
        if command:
            facts = ["--repo", entry.worktree, "--goal", entry.goal, "--pr", str(entry.pr), "--head", head_sha]
            if step == "gdd close":
                # `close` resolves its own base against `origin`; this entry may target another remote.
                ref = f"refs/remotes/{entry.remote}/{entry.base_branch}"
                rc_b, b_out, b_err = _run(["git", "-C", entry.worktree, "merge-base", ref, head_sha])
                if rc_b != 0:
                    raise QueueError(f"git merge-base {ref} failed: {(b_err or b_out).strip() or rc_b}")
                facts += ["--base", b_out.strip()]
            rc_c, c_out, c_err = _run([*command, *facts], cwd=entry.worktree)
            if rc_c != 0:
                raise QueueError((c_err or c_out).strip() or f"exit {rc_c}")
    except (OSError, ValueError, QueueError, skill_config.ConfigError) as exc:
        return "close_pending", f"merged {merge_oid[:12]} but {step} failed: {exc}"
    if cleanup:
        _cleanup_merged_branch_and_worktree(entry, head_sha)
    return "landed", f"merged {merge_oid[:12]}{note}"


def _poll_auto_merge(entry: QueueEntry, *, dry_run: bool = False) -> tuple[str, str]:
    """Confirm completion of a previously queued auto-merge without re-entering the open-PR gate."""
    rc_v, v_out, v_err = _run(
        ["gh", "pr", "view", str(entry.pr), "--json", "state,headRefOid,mergeCommit,autoMergeRequest"],
        cwd=entry.worktree,
    )
    if rc_v != 0:
        return "failed", f"gh pr view failed while polling auto-merge: {(v_err or v_out).strip()}"
    view = json.loads(v_out)
    state = view.get("state")
    head = view.get("headRefOid") or ""
    if state == "MERGED":
        if entry.queued_head and head != entry.queued_head:
            return (
                "manual",
                f"PR #{entry.pr} merged at {head[:12]}, expected queued head {entry.queued_head[:12]}",
            )
        merge_oid = (view.get("mergeCommit") or {}).get("oid") or ""
        if dry_run:
            return "dry_run", f"dry-run auto-merge completed {merge_oid[:12]}"
        return _close_merged_pr(entry, head or (entry.queued_head or ""), merge_oid)
    if state == "CLOSED":
        return "failed", f"PR #{entry.pr} closed without merging"
    if entry.queued_head and head != entry.queued_head:
        return (
            "manual",
            f"PR #{entry.pr} head moved to {head[:12]} while auto-merge was queued (expected {entry.queued_head[:12]})",
        )
    if view.get("autoMergeRequest"):
        return "queued_auto", f"auto-merge still queued at {head[:12]}"
    return "manual", f"auto-merge request cleared while PR #{entry.pr} is still open"


def _gate_and_check(
    entry: QueueEntry,
    head_sha: str,
    *,
    dry_run: bool,
    auto_merge: bool,
    allowed_review_authors: list[str] | None,
) -> tuple[str, str]:
    """Verify review head binding, run/reuse local gates, and run pr-merge-check.py."""
    if entry.report and entry.model and entry.provider:
        if entry.reviewed_head != head_sha:
            return (
                "manual",
                f"HEAD {head_sha[:12]} differs from reviewed_head {(entry.reviewed_head or '')[:12]}; rerun review",
            )
        if not dry_run and entry.marker_posted_head != head_sha:
            with tempfile.NamedTemporaryFile(
                mode="w", prefix=f"gdd-marker-{entry.pr}-", suffix=".md", delete=False
            ) as tmp:
                marker_file = tmp.name
            try:
                ev_cmd = [
                    sys.executable, "-B", str(SCRIPT_DIR / "review-evidence.py"),
                    "--report", entry.report, "--head", head_sha,
                    "--model", entry.model, "--provider", entry.provider,
                    "--findings", "true" if entry.findings else "false",
                    "--blocking-findings", "true" if entry.blocking_findings else "false",
                    "--output", marker_file,
                ]
                rc_ev, ev_out, ev_err = _run(ev_cmd)
                if rc_ev != 0:
                    return "failed", f"review-evidence failed: {(ev_err or ev_out).strip()}"
                rc_cm, cm_out, cm_err = _run(
                    ["gh", "pr", "comment", str(entry.pr), "--body-file", marker_file],
                    cwd=entry.worktree,
                )
                if rc_cm != 0:
                    return "failed", f"gh pr comment failed: {(cm_err or cm_out).strip()}"
                entry.marker_posted_head = head_sha
            finally:
                Path(marker_file).unlink(missing_ok=True)

    gates_rc: int | None
    if entry.gates:
        cfg_hash = gate_config_hash(entry.gates)
        ctx = gate_execution_context(entry.worktree)
        if has_cached_gate_receipt(entry, head_sha, cfg_hash, ctx):
            gates_rc = 0
        else:
            gates_rc, gate_detail = run_local_gates(entry.worktree, entry.gates)
            if gates_rc != 0:
                return "blocked", gate_detail
            if not dry_run:
                entry.gate_receipt_head = head_sha
                entry.gate_receipt_config_hash = cfg_hash
                entry.gate_receipt_context = ctx
    elif entry.verified_head == head_sha and entry.gates_rc is not None:
        gates_rc = entry.gates_rc
    else:
        return (
            "manual",
            f"no local gate commands or verified gate result for HEAD {head_sha[:12]}",
        )

    gate_cmd = [
        sys.executable, "-B", str(SCRIPT_DIR / "pr-merge-check.py"), str(entry.pr),
        "--repo", entry.worktree, "--verified-head", head_sha,
        "--gates-rc", str(gates_rc), "--json",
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
    return classify_merge_check(rc_gate, payload, gate_err or gate_out)


def attempt_land_entry(
    entry: QueueEntry,
    *,
    dry_run: bool = False,
    auto_merge: bool = False,
    allowed_review_authors: list[str] | None = None,
) -> tuple[str, str]:
    """Run one landing attempt for `entry`.

    Returns (outcome, detail) where outcome is one of:
      'landed', 'close_pending', 'queued_auto', 'dry_run', 'pending',
      'no_checks', 'base_behind', 'blocked', 'manual', 'failed'.
    """
    validate_entry_preconditions(entry)
    if entry.state == "queued_auto":
        return _poll_auto_merge(entry, dry_run=dry_run)
    if entry.state == "close_pending":
        merge_oid = entry.merge_commit or ""
        recorded_head = entry.merged_head or entry.queued_head or entry.reviewed_head or ""
        if dry_run:
            return "dry_run", f"dry-run close_pending retry for {merge_oid[:12]}"
        rc_h, head_out, _ = _run(["git", "-C", entry.worktree, "rev-parse", "HEAD"])
        local_head = head_out.strip() if rc_h == 0 else ""
        return _close_merged_pr(entry, recorded_head or local_head, merge_oid, cleanup=bool(recorded_head and local_head == recorded_head))

    if not dry_run:
        status, detail = catchup_worktree(entry.worktree, entry.remote, entry.base_branch)
        if status == "manual":
            merged, view, _ = _confirm_pr_merged(entry, delays=(0.0, 1.0))
            if merged and isinstance(view, dict):
                rc_h, head_out, _ = _run(["git", "-C", entry.worktree, "rev-parse", "HEAD"])
                local_head = head_out.strip() if rc_h == 0 else ""
                merged_head, merge_oid = view.get("headRefOid") or "", (view.get("mergeCommit") or {}).get("oid") or ""
                if merged_head and local_head and local_head != merged_head:
                    return "manual", f"PR #{entry.pr} merged at {merged_head[:12]}, but local worktree HEAD is {local_head[:12]}; preserving worktree and branch"
                return _close_merged_pr(entry, merged_head or local_head or (entry.reviewed_head or ""), merge_oid, cleanup=bool(merged_head and local_head == merged_head))
            return "manual", detail

    rc, head_out, err = _run(["git", "-C", entry.worktree, "rev-parse", "HEAD"])
    if rc != 0:
        return "failed", f"git rev-parse HEAD failed: {err.strip()}"
    head_sha = head_out.strip()
    if not dry_run and entry.last_evaluated_head != head_sha:
        entry.last_evaluated_head = head_sha
        entry.pending_since = 0.0
        entry.no_checks_grace_head = None

    outcome, reason = _gate_and_check(entry, head_sha, dry_run=dry_run, auto_merge=auto_merge, allowed_review_authors=allowed_review_authors)
    if outcome in {"pending", "no_checks", "base_behind", "blocked", "manual"}:
        return outcome, reason
    if outcome != "ok":
        return "failed", reason
    if dry_run:
        return "dry_run", f"dry-run {reason} at {head_sha[:12]}"

    if auto_merge and reason == "MERGE-QUEUED":
        entry.queued_head = head_sha
        return "queued_auto", f"auto-merge queued at {head_sha[:12]}"

    rc_m, m_out, m_err = _run(
        ["gh", "pr", "merge", str(entry.pr), "--squash", "--delete-branch", "--match-head-commit", head_sha],
        cwd=entry.worktree,
    )
    # GitHub can commit the squash merge yet still return an error or transiently report
    # state=OPEN on the first read; always reconcile with short bounded backoff.
    merged, view, confirm_detail = _confirm_pr_merged(entry)
    if merged and isinstance(view, dict):
        merged_head = view.get("headRefOid") or ""
        if merged_head and merged_head != head_sha:
            return (
                "manual",
                f"PR #{entry.pr} merged at {merged_head[:12]}, expected {head_sha[:12]}; "
                "preserving worktree and branch",
            )
        merge_oid = (view.get("mergeCommit") or {}).get("oid") or ""
        return _close_merged_pr(entry, head_sha, merge_oid)
    if rc_m != 0:
        return "failed", f"gh pr merge failed: {(m_err or m_out).strip()}"
    return "failed", f"PR #{entry.pr} did not reach MERGED after merge ({confirm_detail})"


def process_one_cycle(
    entries: list[QueueEntry],
    *,
    now: float,
    retry_interval: float,
    starve_threshold: int,
    max_blocked_attempts: int,
    no_progress_deadline: float = DEFAULT_NO_PROGRESS_DEADLINE_S,
    attempter: Callable[..., tuple[str, str]] = attempt_land_entry,
    **attempt_kwargs: object,
) -> tuple[QueueEntry | None, str, bool]:
    """Pick at most one eligible entry, attempt to land it, and return (entry, line, persist)."""
    entry = select_next_entry(
        entries,
        now=now,
        retry_interval=retry_interval,
        starve_threshold=starve_threshold,
        no_progress_deadline=no_progress_deadline,
    )
    if entry is None:
        return None, "idle", False

    prev_head = entry.last_evaluated_head
    try:
        outcome, detail = attempter(entry, **attempt_kwargs)
    except QueueError as exc:
        outcome, detail = "failed", str(exc)

    if outcome == "dry_run" or attempt_kwargs.get("dry_run"):
        return entry, f"DRY-RUN #{entry.pr} ({outcome}: {detail})", False

    head_changed = bool(entry.last_evaluated_head and entry.last_evaluated_head != prev_head)
    entry.last_attempt_at = now
    entry.updated_at = now_iso()
    entry.last_reason = detail
    if outcome == "landed":
        entry.state = "landed"
        return entry, f"LANDED #{entry.pr} ({detail})", True
    if outcome == "close_pending":
        entry.close_attempts += 1
        if entry.close_attempts >= max_blocked_attempts:
            entry.state = "failed"
            return (
                entry,
                f"FAILED #{entry.pr} (close_pending exhausted after {entry.close_attempts} attempts: {detail})",
                True,
            )
        entry.state = "close_pending"
        return entry, f"CLOSE-PENDING #{entry.pr} (attempt {entry.close_attempts}: {detail})", True
    if outcome == "queued_auto":
        entry.state = "queued_auto"
        if not entry.pending_since:
            entry.pending_since = now
        entry.pending_attempts += 1
        return entry, f"QUEUED-AUTO #{entry.pr} ({detail})", True
    if outcome == "manual":
        entry.state = "manual"
        return entry, f"MANUAL #{entry.pr}: {detail}", True
    if outcome == "pending":
        if not entry.pending_since:
            entry.pending_since = now
        entry.pending_attempts += 1
        entry.state = "pending"
        if no_progress_deadline > 0 and (now - entry.pending_since) >= no_progress_deadline:
            return (
                entry,
                f"RETRY #{entry.pr} (pending {entry.pending_attempts}, lane hold released after {int(no_progress_deadline)}s: {detail})",
                True,
            )
        return entry, f"RETRY #{entry.pr} (pending {entry.pending_attempts}: {detail})", True
    if outcome in {"no_checks", "base_behind", "blocked"}:
        # Grace pass for `no_checks` immediately after HEAD changed (GitHub check registration lag).
        if (
            outcome == "no_checks"
            and head_changed
            and entry.no_checks_grace_head != entry.last_evaluated_head
        ):
            entry.no_checks_grace_head = entry.last_evaluated_head
            entry.state = "queued"
            return entry, f"RETRY #{entry.pr} (no_checks grace after head change: {detail})", True
        # Non-pending retryable preconditions and hard blocks share blocked_attempts escalation
        # without ever incrementing pending_attempts or claiming the starvation hold.
        entry.blocked_attempts += 1
        if entry.blocked_attempts >= max_blocked_attempts:
            entry.state = "blocked"
            return entry, f"BLOCKED #{entry.pr} (escalated after {entry.blocked_attempts} attempts: {detail})", True
        entry.state = "queued"
        return entry, f"RETRY #{entry.pr} ({outcome} {entry.blocked_attempts}/{max_blocked_attempts}: {detail})", True
    entry.state = "failed"
    return entry, f"FAILED #{entry.pr}: {detail}", True


def cmd_enqueue(args: argparse.Namespace) -> int:
    qpath = Path(args.queue) if args.queue else default_queue_file()
    worktree = validate_git_worktree(args.worktree)
    reviewed_head = args.reviewed_head
    if args.report and not reviewed_head:
        raise QueueError(
            "--reviewed-head <40-hex-sha> is required when --report is supplied "
            "(silent HEAD inference is forbidden; pass the exact SHA the report reviewed)"
        )
    findings: bool | None = None
    blocking_findings: bool | None = None
    if args.findings is not None:
        findings = args.findings == "true"
    if args.blocking_findings is not None:
        blocking_findings = args.blocking_findings == "true"
    gates = resolve_configured_gates(args.gate, repo=worktree)
    verified_head = args.verified_head
    if args.gates_rc is not None and not verified_head:
        raise QueueError(
            "--verified-head <40-hex-sha> is required when --gates-rc is supplied "
            "(silent HEAD inference is forbidden; pass the exact SHA the gates ran on)"
        )
    if not gates and args.gates_rc is None:
        raise QueueError("supply --gate <cmd> (or GDD_GATES) or pre-verified --gates-rc <rc>")

    ts = now_iso()
    entry = QueueEntry(
        pr=args.pr,
        worktree=worktree,
        goal=args.goal,
        report=os.path.abspath(os.path.expanduser(args.report)) if args.report else None,
        reviewed_head=reviewed_head,
        findings=findings,
        blocking_findings=blocking_findings,
        model=args.model,
        provider=args.provider,
        gates=gates,
        verified_head=verified_head,
        gates_rc=args.gates_rc,
        base_branch=args.base_branch,
        remote=args.remote,
        allow_no_machine_review=args.allow_no_machine_review,
        post_land=resolve_post_land(args.post_land, repo=worktree),
        enqueued_at=ts,
        updated_at=ts,
    )
    validate_entry_preconditions(entry)
    with queue_lock(qpath):
        entries = load_queue(qpath)
        if any(e.pr == args.pr and e.state not in TERMINAL_STATES for e in entries):
            raise QueueError(f"PR #{args.pr} is already active in {qpath}")
        entries.append(entry)
        save_queue(qpath, entries)
    print(f"ENQUEUED #{entry.pr} goal={entry.goal} wt={entry.worktree} queue={qpath}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    qpath = Path(args.queue) if args.queue else default_queue_file()
    with queue_lock(qpath):
        entries = load_queue(qpath)
    if args.json:
        print(json.dumps([asdict(e) for e in entries], indent=2, sort_keys=True))
        return 0
    if not entries:
        print(f"(queue empty: {qpath})")
        return 0
    for e in entries:
        print(
            f"#{e.pr:<5} state={e.state:<11} goal={e.goal:<20} "
            f"pending={e.pending_attempts} blocked={e.blocked_attempts} "
            f"reason={e.last_reason or '-'}"
        )
    return 0


def cmd_drain(args: argparse.Namespace) -> int:
    qpath = Path(args.queue) if args.queue else default_queue_file()
    while True:
        with queue_lock(qpath):
            entries = load_queue(qpath)
        active = [e for e in entries if e.state not in TERMINAL_STATES]
        if not active:
            print("QUEUE-EMPTY")
            return 0
        picked, line, should_persist = process_one_cycle(
            entries,
            now=time.time(),
            retry_interval=args.retry_interval,
            starve_threshold=args.starve_threshold,
            max_blocked_attempts=args.max_blocked_attempts,
            no_progress_deadline=args.no_progress_deadline,
            dry_run=args.dry_run,
            auto_merge=args.auto,
            allowed_review_authors=args.allowed_review_authors,
        )
        if picked is not None:
            if should_persist:
                reconcile_and_save_entry(qpath, picked)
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
    enq.add_argument("--reviewed-head", default=None, help="full 40-hex SHA the report reviewed (required when --report is supplied)")
    enq.add_argument("--findings", choices=("true", "false"), default=None, help="explicit verdict for --report")
    enq.add_argument("--blocking-findings", choices=("true", "false"), default=None,
                     help="explicit unresolved P0/P1 verdict for --report; true blocks merge")
    enq.add_argument("--model", default=None)
    enq.add_argument("--provider", default=None)
    enq.add_argument("--gate", action="append", default=None, help="local gate command to run on the final head (repeatable)")
    enq.add_argument("--gates-rc", type=int, default=None, help="pre-verified local gate exit code bound to --verified-head")
    enq.add_argument("--verified-head", default=None, help="full 40-hex SHA for --gates-rc (required when --gates-rc is supplied)")
    enq.add_argument("--base-branch", default="main")
    enq.add_argument("--remote", default="origin")
    enq.add_argument("--allow-no-machine-review", action="store_true")
    enq.add_argument("--post-land", default=None,
                     help="command run after the merge is confirmed, with --repo/--goal/--pr/--head "
                          "appended (default: GDD_POST_LAND, else gdd's close when gdd is installed)")
    enq.set_defaults(func=cmd_enqueue)

    st = sub.add_parser("status", help="print queue entries and state")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    dr = sub.add_parser("drain", help="process queued PRs serially")
    dr.add_argument("--once", action="store_true", help="process at most one eligible entry and exit")
    dr.add_argument("--dry-run", action="store_true", help="run checks without commenting, merging, or mutating queue state")
    dr.add_argument("--auto", action="store_true", help="delegate CI via pr-merge-check.py --auto when supported")
    dr.add_argument("--retry-interval", type=float, default=DEFAULT_RETRY_INTERVAL_S)
    dr.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL_S)
    dr.add_argument("--starve-threshold", type=int, default=DEFAULT_STARVE_THRESHOLD)
    dr.add_argument("--max-blocked-attempts", type=int, default=DEFAULT_MAX_BLOCKED_ATTEMPTS)
    dr.add_argument("--no-progress-deadline", type=float, default=DEFAULT_NO_PROGRESS_DEADLINE_S)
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
