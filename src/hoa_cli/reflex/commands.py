"""Opt-in CLI registration for Reflex, failure distillation, and Sentinel."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import DEFAULT_MAX_TOKENS


def _retrieve(args: argparse.Namespace) -> int:
    from .retrieve import retrieve

    result = retrieve(
        query=args.query,
        repo=args.repo,
        path=args.path,
        stack=args.stack,
        workflow=args.workflow,
        skills_dir=args.skills_dir,
        prefs_store=args.prefs_store,
        max_tokens=args.max_tokens,
        explicit_skill=args.explicit_skill,
        exclude_skills=args.exclude_skill or (),
    )
    print(json.dumps(result, indent=2))
    return 0


def _distill(args: argparse.Namespace) -> int:
    from .distill import distill

    result = distill(args.input)
    print(json.dumps(result, indent=2))
    return int(result["status"] == "rejected")


def _sentinel(args: argparse.Namespace) -> int:
    from .sentinel import sentinel

    result = sentinel(
        run=args.run,
        ledger=args.ledger,
        review_log=args.review_log,
        diff=args.diff,
        repo=args.repo,
        goal=args.goal,
    )
    print(json.dumps(result, indent=2))
    return 0


def _budget(value: str) -> int:
    try:
        budget = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a non-negative integer") from None
    if budget < 0:
        raise argparse.ArgumentTypeError("expected a non-negative integer")
    return budget


def register(groups: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the ``reflex`` command group to the host parser."""
    group = groups.add_parser(
        "reflex", help="retrieve context, distill failures, and triage runs offline"
    )
    _register_commands(group)


def _register_commands(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="command", required=True)

    retrieval = commands.add_parser(
        "retrieve",
        help="select action-relevant local context or abstain",
        description=(
            "Select action-relevant local context. Only standalone exclusions and clear\n"
            "named-subject prohibitions are parsed in free text. Unclear scope yields\n"
            "ambiguous_negation_scope even with --explicit-skill. Use a positive query\n"
            "and pass exclusions with --exclude-skill instead."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            '  hoa reflex retrieve --skills-dir ./skills --query "Use gdd; skip define-goal"\n'
            '  hoa reflex retrieve --skills-dir ./skills --query "Define-goal must not run"\n'
            '  hoa reflex retrieve --skills-dir ./skills --query "Use gdd" --exclude-skill define-goal'
        ),
    )
    retrieval.add_argument("--query", required=True, help="task text")
    retrieval.add_argument("--repo", help="repository scope identifier")
    retrieval.add_argument("--path", help="task path (POSIX or Windows)")
    retrieval.add_argument("--stack", help="technology stack scope identifier")
    retrieval.add_argument("--workflow", help="workflow scope identifier")
    retrieval.add_argument(
        "--skills-dir", type=Path, help="local installed or curated skills root"
    )
    retrieval.add_argument(
        "--prefs-store",
        type=Path,
        help="Learn store directory, its decisions.jsonl, or a Reflex JSON object store",
    )
    retrieval.add_argument(
        "--max-tokens",
        type=_budget,
        default=DEFAULT_MAX_TOKENS,
        help="UTF-8 byte upper bound for the snippet (default and cap: %(default)s)",
    )
    retrieval.add_argument(
        "--explicit-skill",
        help="select the named skill even if hidden, unless excluded",
    )
    retrieval.add_argument(
        "--exclude-skill",
        action="append",
        metavar="NAME",
        help="exclude an exact, case-sensitive package name (repeatable; overrides --explicit-skill)",
    )
    retrieval.set_defaults(func=_retrieve)

    distillation = commands.add_parser(
        "distill", help="prove a candidate check against buggy and fixed fixtures"
    )
    distillation.add_argument(
        "--input",
        required=True,
        type=Path,
        help="JSON packet: incidents, data_origin, minimal_repro, constraint, optional retire_prose",
    )
    distillation.set_defaults(func=_distill)

    monitoring = commands.add_parser(
        "sentinel", help="triage local artifacts; never approve or bypass a gate"
    )
    monitoring.add_argument(
        "--run", type=Path, help="run evidence and requirements (JSON)"
    )
    monitoring.add_argument("--ledger", type=Path, help="GDD stage ledger (TSV)")
    monitoring.add_argument(
        "--review-log", type=Path, help="ordered review rounds (JSON or JSONL)"
    )
    monitoring.add_argument(
        "--diff", type=Path, help="unified diff or GDD scope artifact"
    )
    monitoring.add_argument("--repo", help="filter ledger by repository")
    monitoring.add_argument("--goal", help="filter ledger by goal")
    monitoring.set_defaults(func=_sentinel)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hoa_cli.reflex", description=__doc__
    )
    _register_commands(parser)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError) as exc:
        print(f"hoa reflex {args.command}: {exc}", file=sys.stderr)
        return 2
