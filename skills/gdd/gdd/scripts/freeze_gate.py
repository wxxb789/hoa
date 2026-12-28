#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Mechanical FROZEN Bind pre-gate and immutable out-of-branch receipt helper for GDD.

Verifies that a candidate branch is eligible for expensive acceptance/Bind execution
before any acceptance runner starts:
  1. 0 open P0/P1 findings (requires explicit --findings-file or --open-findings <n>; never defaults
     to 0). Open P2/P3 findings are non-blocking; an entry without a severity counts as blocking.
  2. Clean working tree (verified both before AND after fast gates) with no active GDD writer lock.
  3. Non-empty fast gates passing (defaults to configured GDD_GATES; requires explicit --no-fast-gates to skip).
  4. HEAD up to date with base (remote/<base> is an ancestor of HEAD).

Also emits status-free, immutable out-of-branch JSON receipts under
${XDG_STATE_HOME:-~/.local/state}/hoa/gdd/receipts/ (never inside the git working tree),
so evidence records never couple mutable status prose or hand-maintained SHA tables
into code commits.

Exit codes:
  0  FROZEN eligible (or receipt written)
  1  NOT FROZEN (one or more eligibility checks failed)
  2  usage / config / git error
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
sys.dont_write_bytecode = True

import gdd_launch
import gdd_plan
import gdd_process
import nonconvergence
import skill_config


class FreezeError(RuntimeError):
    pass


def _run(argv: list[str], cwd: str | Path | None = None) -> tuple[int, str, str]:
    proc = gdd_process.run(argv, cwd=str(cwd) if cwd is not None else None, capture_output=True, text=True)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def default_receipt_dir() -> Path:
    state_home = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    resolved = skill_config.resolve(
        "gdd",
        "GDD_RECEIPT_DIR",
        default=os.path.join(state_home, "hoa", "gdd", "receipts"),
        allow_repo=False,
    )
    return Path(os.path.abspath(os.path.expanduser(resolved)))


CLOSED_FINDING_STATUSES = {"fixed", "resolved", "dismissed"}
NONBLOCKING_FINDING_SEVERITIES = {"P2", "P3"}


def count_open_findings(findings_file: str | Path | None, explicit_count: int | None) -> tuple[int, str]:
    """Return (open_blocking_findings_count, source_detail); fail closed on invalid or missing evidence."""
    if explicit_count is not None:
        if explicit_count < 0:
            raise FreezeError(f"--open-findings must be >= 0, got {explicit_count}")
        return explicit_count, "flag"
    if findings_file is None:
        raise FreezeError(
            "review findings evidence is required: pass --findings-file <json> or explicit --open-findings <n>"
        )
    path = Path(findings_file)
    if not path.is_file():
        raise FreezeError(f"findings file not found: {findings_file}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise FreezeError(f"cannot parse findings JSON {findings_file}: {exc}") from exc
    if not isinstance(data, dict):
        raise FreezeError(f"findings JSON must be an object: {findings_file}")
    if "open_findings" in data and isinstance(data["open_findings"], int) and not isinstance(data["open_findings"], bool):
        if data["open_findings"] < 0:
            raise FreezeError(f"open_findings must be >= 0 in {findings_file}")
        return data["open_findings"], str(path)
    findings = data.get("findings")
    if isinstance(findings, list):
        open_items = []
        for item in findings:
            if not isinstance(item, dict):
                open_items.append(item)
                continue
            if str(item.get("status") or "").lower() in CLOSED_FINDING_STATUSES:
                continue
            severity = str(item.get("severity") or "").strip().upper()
            if severity not in NONBLOCKING_FINDING_SEVERITIES:
                open_items.append(item)
        return len(open_items), str(path)
    raise FreezeError(f"findings JSON missing 'findings' list or integer 'open_findings': {findings_file}")


def check_clean_worktree(repo: str | Path) -> tuple[bool, list[str]]:
    rc, out, err = _run(
        ["git", "--no-optional-locks", "-C", str(repo), "status", "--porcelain=v1", "-uall"],
    )
    if rc != 0:
        raise FreezeError(f"git status failed: {(err or out).strip()}")
    dirty = [line.strip() for line in out.splitlines() if line.strip()]
    return len(dirty) == 0, dirty


def check_head_up_to_date(
    repo: str | Path,
    *,
    remote: str = "origin",
    base_branch: str | None = None,
    fetch: bool = True,
) -> tuple[bool, str, str, str]:
    """Return (up_to_date, head_sha, base_ref, detail)."""
    branch = base_branch or gdd_plan.base_branch(repo=str(repo), remote=remote)
    ref = f"{remote}/{branch}" if remote else branch
    if fetch and remote:
        rc_f, f_out, f_err = _run(["git", "-C", str(repo), "fetch", "-q", remote, branch])
        if rc_f != 0:
            return False, "", ref, f"git fetch {remote} {branch} failed: {(f_err or f_out).strip()}"
    rc_h, head_out, head_err = _run(["git", "-C", str(repo), "rev-parse", "HEAD"])
    if rc_h != 0:
        raise FreezeError(f"git rev-parse HEAD failed: {(head_err or head_out).strip()}")
    head_sha = head_out.strip()
    rc_b, base_out, base_err = _run(["git", "-C", str(repo), "rev-parse", "--verify", ref])
    if rc_b != 0:
        return False, head_sha, ref, f"base ref {ref!r} not found: {(base_err or base_out).strip()}"
    base_sha = base_out.strip()
    rc_anc, _, anc_err = _run(["git", "-C", str(repo), "merge-base", "--is-ancestor", base_sha, head_sha])
    if rc_anc == 0:
        return True, head_sha, ref, f"{ref} ({base_sha[:12]}) is ancestor of HEAD ({head_sha[:12]})"
    if rc_anc == 1:
        return False, head_sha, ref, f"HEAD ({head_sha[:12]}) is behind {ref} ({base_sha[:12]})"
    raise FreezeError(f"git merge-base --is-ancestor failed: {anc_err.strip()}")


def run_fast_gates(repo: str | Path, gates: list[str], evidence: dict | None) -> tuple[bool, list[dict]]:
    """Execute each fast gate command in `repo`, returning (all_passed, command_records)."""
    records: list[dict] = []
    for cmd_text in gates:
        argv = None
        try:
            argv = shlex.split(cmd_text) or None
            if argv is None:
                raise FreezeError("empty fast gate command")
            proc = gdd_process.run(argv, cwd=repo, capture_output=True)
        except (OSError, ValueError, FreezeError):
            nonconvergence.record_operator_gate(evidence, argv)
            raise
        rc = proc.returncode
        nonconvergence.record_operator_gate(evidence, argv, proc)
        output = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        first = (output.splitlines() or ["ok" if rc == 0 else f"exit {rc}"])[0]
        records.append({"command": cmd_text, "exit_code": rc, "summary": first})
        if rc != 0:
            return False, records
    return True, records


def evaluate_freeze(
    repo: str | Path,
    *,
    goal: str = "",
    findings_file: str | Path | None = None,
    open_findings: int | None = None,
    fast_gates: list[str] | None = None,
    no_fast_gates: bool = False,
    remote: str = "origin",
    base_branch: str | None = None,
    fetch: bool = True,
) -> dict:
    """Evaluate mechanical FROZEN eligibility for Bind execution.

    Returns a structured status-free eligibility record with boolean `frozen` and
    per-check verdicts.
    """
    repo_real = os.path.realpath(str(repo))
    if not os.path.isdir(repo_real):
        raise FreezeError(f"repo is not a directory: {repo}")

    reasons: list[str] = []

    # 1. Open findings == 0
    open_count, findings_src = count_open_findings(findings_file, open_findings)
    findings_ok = open_count == 0
    if not findings_ok:
        reasons.append(f"open blocking findings: {open_count} ({findings_src})")

    # 2. Clean worktree + no active writer lock
    clean, dirty_paths = check_clean_worktree(repo_real)
    if not clean:
        reasons.append(f"dirty worktree ({len(dirty_paths)} path(s))")

    running = gdd_launch.active_runs(repo_real)
    active_names = [name for name, _ in running]
    no_active_writer = len(active_names) == 0
    if not no_active_writer:
        reasons.append(f"active writer run(s): {', '.join(active_names)}")

    # 3. Head up to date with base
    up_to_date, head_sha, base_ref_name, base_detail = check_head_up_to_date(
        repo_real, remote=remote, base_branch=base_branch, fetch=fetch
    )
    if not up_to_date:
        reasons.append(base_detail)

    # 4. Fast gates passing (require non-empty gates unless explicit --no-fast-gates)
    gate_evidence = None
    if no_fast_gates and fast_gates:
        raise FreezeError("--no-fast-gates cannot be combined with --fast-gate")
    if no_fast_gates:
        gates_list: list[str] = []
        gates_ok, gate_records = True, []
    else:
        resolved_gates = (
            list(fast_gates) if fast_gates is not None else gdd_plan.configured_gates(repo=repo_real)
        )
        gates_list = [g for g in resolved_gates if g.strip()]
        if not gates_list:
            gates_ok, gate_records = False, []
            reasons.append(
                "no fast gates configured (pass --fast-gate <cmd>, configure GDD_GATES, or pass --no-fast-gates)"
            )
        else:
            with nonconvergence.capture_operator_gates(
                repo_real, goal, "freeze", head_sha, len(gates_list), bind=no_active_writer,
            ) as gate_evidence:
                gates_ok, gate_records = run_fast_gates(repo_real, gates_list, gate_evidence)
            if not gates_ok:
                failed = [r["command"] for r in gate_records if r["exit_code"] != 0]
                reasons.append(f"fast gate failed: {', '.join(failed)}")

    # Confirm HEAD did not move and worktree remained clean while fast gates ran
    post_clean = clean
    post_dirty_paths = list(dirty_paths)
    if head_sha and gates_list:
        rc_post, post_out, _ = _run(["git", "-C", repo_real, "rev-parse", "HEAD"])
        if rc_post == 0 and post_out.strip() != head_sha:
            reasons.append(f"HEAD moved during fast gates ({head_sha[:12]} -> {post_out.strip()[:12]})")
        post_clean, post_dirty_paths = check_clean_worktree(repo_real)
        if not post_clean:
            reasons.append(f"worktree dirtied during fast gates ({len(post_dirty_paths)} path(s))")
    clean_overall = clean and post_clean

    frozen = len(reasons) == 0
    return {
        "schema": "gdd-freeze-receipt:v1",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "goal": goal or None,
        "head_sha": head_sha or None,
        **({"gate_evidence": gate_evidence} if gate_evidence else {}),
        "base_ref": base_ref_name,
        "frozen": frozen,
        "checks": {
            "open_findings": {"pass": findings_ok, "count": open_count, "source": findings_src},
            "clean_worktree": {
                "pass": clean_overall,
                "dirty_paths": post_dirty_paths if not post_clean else dirty_paths,
            },
            "no_active_writer": {"pass": no_active_writer, "active_runs": active_names},
            "up_to_date_with_base": {"pass": up_to_date, "detail": base_detail},
            "fast_gates": {"pass": gates_ok, "skipped": no_fast_gates, "commands": gate_records},
        },
        "reasons": reasons,
    }


def _path_inside(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _git_toplevel(repo: str | Path) -> Path:
    rc, out, _ = _run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"])
    if rc == 0 and out.strip():
        return Path(os.path.realpath(out.strip()))
    return Path(os.path.realpath(str(repo)))


def write_immutable_receipt(
    receipt: dict,
    *,
    repo: str | Path | None = None,
    receipt_dir: str | Path | None = None,
    name: str | None = None,
) -> Path:
    """Write a status-free, content-addressed JSON receipt OUTSIDE the git working tree.

    Refuses to write inside the git worktree root so receipts never couple into code commits or
    invalidate commit SHAs.
    """
    out_dir = Path(os.path.abspath(os.path.expanduser(str(receipt_dir)))) if receipt_dir else default_receipt_dir()
    if repo is not None:
        toplevel = _git_toplevel(repo)
        if _path_inside(out_dir, toplevel):
            raise FreezeError(
                f"receipt directory {out_dir} must be outside git working tree {toplevel} "
                "(status-free receipts are out-of-branch artifacts)"
            )
    out_dir.mkdir(parents=True, exist_ok=True)

    canonical_bytes = (json.dumps(receipt, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    digest = hashlib.sha256(canonical_bytes).hexdigest()
    head_prefix = (receipt.get("head_sha") or "nohead")[:12]
    stem = name or f"{receipt.get('goal') or 'candidate'}-{head_prefix}-{digest[:12]}"
    safe_stem = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in stem).strip("-") or "receipt"
    target = out_dir / f"{safe_stem}.json"

    if target.exists():
        existing = target.read_bytes()
        if existing == canonical_bytes:
            return target
        raise FreezeError(f"immutable receipt already exists with different content: {target}")

    fd, tmp = tempfile.mkstemp(prefix=".gdd-receipt-", suffix=".tmp", dir=str(out_dir))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical_bytes)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def add_freeze_arguments(parser: argparse.ArgumentParser) -> None:
    """Attach the shared freeze CLI flags to `parser` (used by both freeze_gate.py and gdd.py freeze)."""
    parser.add_argument("--repo", required=True, help="git repository/worktree path")
    parser.add_argument("--goal", default="", help="goal identifier")
    parser.add_argument("--findings-file", default=None, help="JSON file with open_findings or findings[]")
    parser.add_argument("--open-findings", type=int, default=None, help="explicit open P0/P1 findings count")
    parser.add_argument(
        "--fast-gate",
        action="append",
        default=None,
        help="fast gate command (repeatable; defaults to configured GDD_GATES unless --no-fast-gates)",
    )
    parser.add_argument(
        "--no-fast-gates",
        action="store_true",
        help="explicitly opt out of fast gate execution (recorded in receipt)",
    )
    parser.add_argument("--remote", default="origin", help="git remote name (default: origin)")
    parser.add_argument("--base-branch", default=None, help="base branch name (default: repo base)")
    parser.add_argument("--no-fetch", action="store_true", help="skip git fetch before ancestry check")
    parser.add_argument("--write-receipt", action="store_true", help="persist immutable JSON receipt out-of-branch")
    parser.add_argument("--receipt-dir", default=None, help="override out-of-branch receipt directory")
    parser.add_argument("--json", action="store_true", help="print JSON result")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    add_freeze_arguments(parser)
    return parser


def run_freeze_cli(args: argparse.Namespace) -> int:
    """Single shared CLI handler for both `gdd.py freeze` and standalone `freeze_gate.py`."""
    result = evaluate_freeze(
        args.repo,
        goal=args.goal,
        findings_file=args.findings_file,
        open_findings=args.open_findings,
        fast_gates=args.fast_gate,
        no_fast_gates=bool(getattr(args, "no_fast_gates", False)),
        remote=args.remote,
        base_branch=args.base_branch,
        fetch=not args.no_fetch,
    )
    receipt_path: Path | None = None
    if args.write_receipt:
        receipt_path = write_immutable_receipt(
            result, repo=args.repo, receipt_dir=args.receipt_dir
        )
        result["receipt_path"] = str(receipt_path)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        status = "FROZEN" if result["frozen"] else "NOT-FROZEN"
        print(f"{status} head={(result['head_sha'] or '-')[:12]} base={result['base_ref']}")
        for reason in result["reasons"]:
            print(f"  - {reason}")
        if receipt_path is not None:
            print(f"receipt: {receipt_path}")
    return 0 if result["frozen"] else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_freeze_cli(args)
    except (FreezeError, skill_config.ConfigError, OSError, ValueError) as exc:
        print(f"gdd-freeze: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
