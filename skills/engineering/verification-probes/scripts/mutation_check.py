#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Cross-platform mutation check with guaranteed restore and SHA-256 verification.

Applies one exact, unique text replacement to a file, runs a verification command,
unconditionally restores the original bytes in a finally block, and reports whether
the mutation was detected.

Usage:
    uv run scripts/mutation_check.py \\
        --file path/to/file.py \\
        --anchor "exact unique snippet" \\
        --replacement "broken snippet" \\
        -- pytest path/to/test_file.py

Exit codes:
    0 = mutation detected (verification command exited non-zero) and restore verified
    1 = mutation NOT detected (verification command exited 0) or baseline failed
    2 = CLI/setup error, non-unique anchor, or restore mismatch
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def apply_unique_mutation(text: str, anchor: str, replacement: str) -> str:
    if not anchor:
        raise ValueError("anchor must be non-empty")
    count = text.count(anchor)
    if count != 1:
        raise ValueError(f"anchor occurs {count} times; must occur exactly once")
    mutated = text.replace(anchor, replacement, 1)
    if mutated == text:
        raise ValueError("replacement produced identical text; mutation is a no-op")
    return mutated


def run_check(
    target: Path,
    anchor: str,
    replacement: str,
    command: list[str],
    *,
    skip_baseline: bool = False,
    cwd: Path | None = None,
    timeout: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run baseline -> mutate -> command -> restore; return (exit_code, report)."""
    if target.is_symlink():
        return 2, {"error": f"refusing to mutate symlink: {target}"}
    if not target.is_file():
        return 2, {"error": f"target file not found: {target}"}
    if not command:
        return 2, {"error": "verification command is required after --"}

    original_bytes = target.read_bytes()
    before_sha = sha256_bytes(original_bytes)
    try:
        original_text = original_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return 2, {"error": f"target file is not valid UTF-8: {exc}"}

    try:
        mutated_text = apply_unique_mutation(original_text, anchor, replacement)
    except ValueError as exc:
        return 2, {"error": str(exc)}

    mutated_bytes = mutated_text.encode("utf-8")
    mutated_sha = sha256_bytes(mutated_bytes)

    report: dict[str, Any] = {
        "file": str(target),
        "sha256_before": before_sha,
        "sha256_mutated": mutated_sha,
    }

    if not skip_baseline:
        try:
            base_proc = subprocess.run(
                command,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            report["error"] = f"failed to execute baseline command: {exc}"
            return 2, report
        report["baseline_exit"] = base_proc.returncode
        if base_proc.returncode != 0:
            report["error"] = "baseline command failed before mutation"
            report["baseline_tail"] = (
                base_proc.stdout + base_proc.stderr
            ).splitlines()[-8:]
            return 1, report

    test_proc: subprocess.CompletedProcess[str] | None = None
    exec_error: str | None = None
    try:
        target.write_bytes(mutated_bytes)
        try:
            test_proc = subprocess.run(
                command,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            exec_error = f"failed to execute command: {exc}"
    finally:
        target.write_bytes(original_bytes)

    after_sha = sha256_bytes(target.read_bytes())
    report["sha256_restored"] = after_sha
    report["restore_ok"] = after_sha == before_sha

    if after_sha != before_sha:
        report["error"] = "restore SHA-256 mismatch"
        return 2, report

    if exec_error is not None:
        report["error"] = exec_error
        return 2, report

    assert test_proc is not None
    report["mutated_exit"] = test_proc.returncode
    report["mutated_tail"] = (test_proc.stdout + test_proc.stderr).splitlines()[-8:]
    detected = test_proc.returncode != 0
    report["detected"] = detected
    return (0 if detected else 1), report


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--file", required=True, type=Path, help="File under test to mutate"
    )
    ap.add_argument("--anchor", required=True, help="Exact unique string to replace")
    ap.add_argument("--replacement", required=True, help="Mutated replacement string")
    ap.add_argument(
        "--skip-baseline",
        action="store_true",
        help="Skip pre-mutation baseline check (not recommended unless already verified)",
    )
    ap.add_argument(
        "--cwd", type=Path, default=None, help="Working directory for test command"
    )
    ap.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Optional timeout in seconds per command invocation",
    )
    ap.add_argument(
        "command", nargs=argparse.REMAINDER, help="Verification command after --"
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.timeout is not None and args.timeout <= 0:
        print(f"ERROR: --timeout must be > 0, got {args.timeout}", file=sys.stderr)
        return 2
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    code, report = run_check(
        args.file,
        args.anchor,
        args.replacement,
        cmd,
        skip_baseline=args.skip_baseline,
        cwd=args.cwd,
        timeout=args.timeout,
    )
    if "error" in report:
        print(f"ERROR: {report['error']}", file=sys.stderr)
        for line in report.get("baseline_tail", []):
            print(f"  {line}", file=sys.stderr)
        return code
    print(f"sha256 before   : {report['sha256_before']}")
    print(f"sha256 mutated  : {report['sha256_mutated']}")
    print(
        f"sha256 restored : {report['sha256_restored']} ({'OK' if report['restore_ok'] else 'MISMATCH'})"
    )
    print(f"mutated exit    : {report['mutated_exit']}")
    for line in report.get("mutated_tail", []):
        print(f"  {line}")
    if report["detected"]:
        print("VERDICT: mutation detected -- the verification command pins the rule")
    else:
        print(
            "VERDICT: NOT DETECTED -- the pin is vacuous or the mutation missed the rule"
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
