"""CLI registration for `hoa harness loc-scan|scan-lockfiles`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .loc_scan import DEFAULT_THRESHOLD, scan_repo_loc
from .lockfiles import scan_repo_lockfiles


def _run_loc_scan(args: argparse.Namespace) -> int:
    report = scan_repo_loc(Path(args.repo), threshold=args.threshold)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        status = "PASS" if report.ok else "FAIL"
        print(
            f"{status}  loc-scan ({report.repo}: {report.scanned_files} files, "
            f"{len(report.violations)} > {report.threshold} LOC)"
        )
        for item in report.violations:
            print(f"  {item.path}: {item.loc} LOC (threshold {report.threshold})")
    return 0 if report.ok else 1


def _run_scan_lockfiles(args: argparse.Namespace) -> int:
    report = scan_repo_lockfiles(
        Path(args.repo),
        allow_hosts=args.allow_host or (),
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        status = "PASS" if report.ok else "FAIL"
        print(
            f"{status}  scan-lockfiles ({report.repo}: {report.scanned_files} files, "
            f"{len(report.findings)} finding(s))"
        )
        for item in report.findings:
            print(f"  {item.format_human()}")
    return 0 if report.ok else 1


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    harness = subparsers.add_parser(
        "harness",
        help="Reusable read-only repository harness scanners (LOC cap, lockfile hygiene)",
    )
    harness_sub = harness.add_subparsers(dest="command", required=True)

    loc_cmd = harness_sub.add_parser(
        "loc-scan",
        help="Scan tracked source/test files against a per-file LOC threshold",
    )
    loc_cmd.add_argument(
        "repo", nargs="?", default=".", help="Repository path (default: .)"
    )
    loc_cmd.add_argument(
        "--threshold",
        type=int,
        default=DEFAULT_THRESHOLD,
        help=f"Maximum allowed LOC per hand-written source file (default: {DEFAULT_THRESHOLD})",
    )
    loc_cmd.add_argument("--json", action="store_true", help="Emit JSON output")
    loc_cmd.set_defaults(func=_run_loc_scan)

    lock_cmd = harness_sub.add_parser(
        "scan-lockfiles",
        help="Scan tracked lockfiles and package manifests for non-public feeds or SHA-1 integrity",
    )
    lock_cmd.add_argument(
        "repo", nargs="?", default=".", help="Repository path (default: .)"
    )
    lock_cmd.add_argument(
        "--allow-host",
        action="append",
        help="Allowlisted registry hostname (repeatable or comma-separated)",
    )
    lock_cmd.add_argument("--json", action="store_true", help="Emit JSON output")
    lock_cmd.set_defaults(func=_run_scan_lockfiles)
