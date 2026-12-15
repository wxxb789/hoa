"""CLI registration for `hoa triage unfettered`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..config import SUPPORTED_APIS, resolve_endpoint
from ..io import atomic_write_bytes
from .unfettered import render_markdown, triage_unfettered


def _assert_out_outside_unfettered(out_path: Path, repo_root: Path) -> None:
    landing = (repo_root / "unfettered-skills").resolve()
    target_path = out_path.parent.resolve() / out_path.name
    if target_path == landing or target_path.is_relative_to(landing):
        raise ValueError(
            f"--out path {out_path} must not write inside unfettered-skills/ (triage is strictly read-only)"
        )


def _run_unfettered(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    if not repo_root.is_dir():
        raise ValueError(f"--repo directory does not exist: {args.repo}")
    if args.out is not None:
        _assert_out_outside_unfettered(args.out, repo_root)

    endpoint = None
    if args.use_decision_model:
        endpoint = resolve_endpoint(
            "triage",
            args.base_url,
            args.model,
            args.api,
            args.effort,
            args.workers,
            flag_provider=args.provider,
            flag_max_rps=args.max_rps,
        )

    report = triage_unfettered(
        repo_root,
        top_matches_limit=args.top_matches,
        endpoint=endpoint,
    )
    rendered = (
        json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        if args.format == "json"
        else render_markdown(report)
    )
    if args.out is not None:
        atomic_write_bytes(args.out, rendered.encode("utf-8"))
    print(rendered, end="")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    triage = subparsers.add_parser("triage", help="read-only triage commands for candidate skills")
    commands = triage.add_subparsers(dest="command", required=True)

    unfettered = commands.add_parser(
        "unfettered",
        help="classify unfettered-skills/ candidates without modifying any landing-zone files",
    )
    unfettered.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="repository root containing unfettered-skills/, skills/, hermes-skills/, and catalog/",
    )
    unfettered.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="output format (default: markdown)",
    )
    unfettered.add_argument(
        "--out",
        type=Path,
        default=None,
        help="optional output file path (must be outside unfettered-skills/)",
    )
    unfettered.add_argument(
        "--top-matches",
        type=int,
        default=3,
        help="number of top overlapping reference skills to retain per candidate (default: 3)",
    )
    unfettered.add_argument(
        "--use-decision-model",
        action="store_true",
        help="delegate final bucket classification to hoa_cli.decisions using configured endpoint",
    )
    unfettered.add_argument("--provider", help="provider shortcut: openai, gemini, or typesafe")
    unfettered.add_argument("--base-url", help="decision endpoint base URL")
    unfettered.add_argument("--model", help="endpoint model identifier")
    unfettered.add_argument("--api", choices=SUPPORTED_APIS, help="wire API (default: decisions)")
    unfettered.add_argument("--effort", help="chat-completions reasoning effort (default: low)")
    unfettered.add_argument("--workers", type=int, help="configured endpoint worker count (default: 6)")
    unfettered.add_argument("--max-rps", type=float, help="max requests per second across workers (default: 4; 0 disables)")
    unfettered.set_defaults(func=_run_unfettered)
