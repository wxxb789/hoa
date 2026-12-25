"""Argparse surface for explicit decisions about scoped preferences."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

from .._cli_dispatch import emit_json_error
from ..io import emit_json

if TYPE_CHECKING:
    from .learn import Context

_REASONS = {
    "adopt": "Explicitly adopt scoped preference",
    "reject": "Explicitly reject scoped preference",
    "defer": "Defer scoped preference for later review",
    "revoke": "Explicitly revoke scoped preference",
    "rollback": "Undo the last preference decision",
    "prune": "Retire expired scoped preference",
}


def _context(args: argparse.Namespace) -> Context:
    from .learn import Context

    return Context.parse(
        repo=args.repo, path=args.path, stack=args.stack, workflow=args.workflow
    )


def _report(result: dict, as_json: bool, *, reject_conflicts: bool) -> int:
    conflicts = result.get("conflicts", ())
    refused = reject_conflicts and any(
        conflict["kind"] == "contradiction" for conflict in conflicts
    )
    if as_json and refused:
        emit_json_error("scoped preferences contradict each other", **result)
    elif as_json:
        emit_json({"ok": True, **result}, ascii_only=True)
    else:
        rows = (
            ([result["preference"]] if "preference" in result else [])
            + result.get("preferences", [])
            + list(result.get("effective", {}).values())
            + result.get("expired", [])
            + result.get("pruned", [])
        )
        for row in rows:
            conditions = ", ".join(
                f"{name}={row[name]}"
                for name in ("repo", "path", "stack", "workflow")
                if row[name] is not None
            )
            scope = f"{row['scope']} ({conditions})" if conditions else row["scope"]
            print(
                f"{row['id']}: {row['key']}={row['value']} [{scope}, {row['status']}]"
            )
        for conflict in conflicts:
            left, right = conflict["preferences"]
            detail = (
                f"{conflict['winner']} takes precedence"
                if conflict["winner"] is not None
                else "reject or revoke an overlapping preference before activating"
            )
            print(
                f"{conflict['kind']}: {left['id']}={left['value']} and {right['id']}={right['value']}; {detail}"
            )
        if not rows and not conflicts:
            print("No preferences.")
    return int(refused)


def _run(args: argparse.Namespace) -> int:
    from .learn import LearnStore

    store = LearnStore(args.store)
    action = args.learn_action
    if action == "propose":
        result = store.propose(
            id=args.id,
            key=args.key,
            value=args.value,
            scope=args.scope,
            context=_context(args),
            evidence=args.evidence,
            confidence=args.confidence,
            ttl=args.ttl,
            expires_at=args.expires_at,
        )
    elif action == "list":
        result = store.list()
    elif action == "resolve":
        result = store.resolve(_context(args), args.key)
    elif action == "prune":
        result = store.prune(args.reason)
    else:
        result = store.decide(args.id, action, args.reason)
    return _report(result, args.json, reject_conflicts=action != "propose")


def _context_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", help="exact repository identifier")
    parser.add_argument(
        "--path", help="lexical path (matches whole components, case-sensitive)"
    )
    parser.add_argument("--stack", help="exact technology stack identifier")
    parser.add_argument("--workflow", help="exact workflow identifier")


def register(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    learn = commands.add_parser(
        "learn", help="review and apply scoped personal preferences"
    )
    actions = learn.add_subparsers(dest="learn_action", required=True)

    def action(name: str, help_text: str) -> argparse.ArgumentParser:
        parser = actions.add_parser(name, help=help_text)
        parser.add_argument(
            "--store",
            required=True,
            type=Path,
            help="isolated preference store directory",
        )
        parser.add_argument("--json", action="store_true", help="emit JSON output")
        parser.set_defaults(func=_run)
        return parser

    propose = action("propose", "record an inactive preference for review")
    propose.add_argument("--id", required=True, help="unique preference identifier")
    propose.add_argument("--key", required=True, help="the preference being configured")
    propose.add_argument("--value", required=True, help="proposed value")
    propose.add_argument(
        "--scope", required=True, help="global, repo, path, stack, or workflow"
    )
    propose.add_argument(
        "--evidence",
        required=True,
        action="append",
        help="evidence reference (repeatable)",
    )
    propose.add_argument("--confidence", type=float, help="confidence from 0 to 1")
    expiry = propose.add_mutually_exclusive_group()
    expiry.add_argument(
        "--ttl", help="time to live in seconds or with an s/m/h/d/w suffix"
    )
    expiry.add_argument("--expires-at", help="ISO date or datetime (UTC if no offset)")
    _context_options(propose)

    action("list", "list all preferences, including expired and pruned records")
    resolve = action("resolve", "show effective preferences for a context")
    resolve.add_argument("--key", help="resolve only this preference key")
    _context_options(resolve)

    for name, help_text in (
        ("adopt", "activate a proposed or deferred preference"),
        ("reject", "reject a preference by ID"),
        ("defer", "postpone a decision about a proposed preference"),
        ("revoke", "withdraw an active preference"),
        ("rollback", "undo the last non-rolled-back decision for a preference"),
    ):
        decision = action(name, help_text)
        decision.add_argument("--id", required=True, help="preference identifier")
        decision.add_argument(
            "--reason", default=_REASONS[name], help="reason to record in the journal"
        )

    prune = action("prune", "retire expired preferences without deleting their history")
    prune.add_argument(
        "--reason", default=_REASONS["prune"], help="reason to record in the journal"
    )
