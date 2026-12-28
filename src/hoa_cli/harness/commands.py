"""CLI registration for reusable repository harnesses."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..io import emit_json
from .loc_scan import DEFAULT_THRESHOLD, scan_repo_loc
from .lockfiles import scan_repo_lockfiles


class _HarnessCommandParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, challenge: bool = False, **kwargs: Any) -> None:  # noqa: ANN401  forwards ArgumentParser's own signature
        super().__init__(*args, **kwargs)
        self._load_challenge = challenge

    # Add the challenge arguments only when this subcommand is parsed, so other commands never
    # import the engine. One signature stands in for ArgumentParser's overloads.
    def parse_known_args(  # ty: ignore[incompatible-method-override]
        self,
        args: Sequence[str] | None = None,
        namespace: argparse.Namespace | None = None,
    ) -> tuple[argparse.Namespace, list[str]]:
        if self._load_challenge:
            from ._challenge_engine import add_arguments, run_cli

            add_arguments(self)
            self.set_defaults(func=run_cli)
            self._load_challenge = False
        return super().parse_known_args(args, namespace)  # ty: ignore[invalid-explicit-return]


def _run_loc_scan(args: argparse.Namespace) -> int:
    report = scan_repo_loc(Path(args.repo), threshold=args.threshold)
    if args.json:
        emit_json(report.to_dict())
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
        emit_json(report.to_dict())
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
        help="Reusable repository scanners and mechanical test challenges",
    )
    harness_sub = harness.add_subparsers(
        dest="command", required=True, parser_class=_HarnessCommandParser
    )
    harness_sub.add_parser(
        "challenge",
        challenge=True,
        help="Prove test changes preserve fault detection on the same implementation",
    )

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
        help=(
            "Allow a registry hostname (repeatable or comma-separated). "
            "URL host allowlisting applies only to declared source URLs. "
            "It does not suppress feed tokens in free-form metadata; otherwise "
            "an allowlisted proxy could hide a feed token in its URL path."
        ),
    )
    lock_cmd.add_argument("--json", action="store_true", help="Emit JSON output")
    lock_cmd.set_defaults(func=_run_scan_lockfiles)
