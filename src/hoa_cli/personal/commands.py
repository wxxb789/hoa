"""CLI registration for `hoa personal init|discover|update|rollback|propose|validate|apply|check|route`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..io import format_exception_with_notes
from . import HOSTS


def _emit(payload: dict, args: argparse.Namespace, human: str) -> None:
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(human)
        _emit_cleanup_warnings(payload)


def _emit_cleanup_warnings(payload: dict) -> None:
    if warnings := payload.get("cleanup_warnings"):
        print(payload["status"], file=sys.stderr)
        for warning in warnings:
            print(f"  {warning}", file=sys.stderr)


def emit_write_failure(
    args: argparse.Namespace, label: str, error: BaseException
) -> int | None:
    status = getattr(error, "personal_write_status", None)
    if status is None:
        return None
    if args.json:
        print(
            json.dumps(
                {"ok": False, "error": str(error), **status.fields()},
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(
            f"hoa {label}: {status.status}: {format_exception_with_notes(error)}",
            file=sys.stderr,
        )
    return 130 if isinstance(error, KeyboardInterrupt) else 2


def _flatten(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            item = part.strip()
            if item:
                result.append(item)
    return result


def _source_path(value: str) -> Path:
    if not value.strip():
        raise argparse.ArgumentTypeError("--source requires a non-empty path")
    return Path(value)


def _run_init(args: argparse.Namespace) -> int:
    from .compose import init_skill

    capabilities = _flatten(args.capability + args.capabilities)
    result = init_skill(
        name=args.name,
        dest=args.dest,
        capabilities=capabilities or None,
        triggers=args.trigger,
        preferences=args.preference,
        source=args.source,
    )
    if result.get("unchanged"):
        human = f"unchanged {result['skill_dir']}"
    else:
        human = f"created {result['skill_dir']}"
    _emit(result, args, human)
    return 0


def _run_discover(args: argparse.Namespace) -> int:
    from .compose import discover_skills

    result = discover_skills(
        dest=args.dest,
        source=args.source,
        enable=_flatten(args.enable),
        hosts=args.host,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"source: {result['source']}")
        footprint = result["source_footprint"]
        print(
            f"source visible: {footprint['visible_skills']}/{footprint['skills']} "
            f"({footprint['visible_description_chars']} description chars, "
            f"~{footprint['estimated_visible_tokens']} tokens)"
        )
        if result["dest"] is not None:
            dest = result["dest"]
            dfoot = dest["footprint"]
            print(f"dest: {dest['path']}")
            print(
                f"dest visible: {dfoot['visible_skills']}/{dfoot['skills']} "
                f"({dfoot['visible_description_chars']} description chars, "
                f"~{dfoot['estimated_visible_tokens']} tokens)"
            )
            for host, info in dest["hosts"].items():
                print(f"  {host}: {', '.join(info['visible']) or '(none)'}")
        if result["enabled"]:
            print(f"enabled: {', '.join(result['enabled'])}")
        _emit_cleanup_warnings(result)
    return 0


def _run_update(args: argparse.Namespace) -> int:
    from .compose import update_skill

    result = update_skill(
        name=args.name,
        dest=args.dest,
        apply=args.apply,
        preview=args.preview,
        add_capabilities=_flatten(args.add_capability),
        remove_capabilities=_flatten(args.remove_capability),
        adopt=args.adopt,
        source=args.source,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    if not result.get("changed"):
        _emit(result, args, f"unchanged {args.name}")
        return 0
    if result.get("diff"):
        print(result["diff"], end="")
    if result["applied"]:
        snapshot = result.get("snapshot", {}).get("id")
        print(f"applied update to {args.name} (snapshot {snapshot})")
    else:
        print(f"preview for {args.name}; re-run with --apply to write")
    _emit_cleanup_warnings(result)
    return 0


def _run_rollback(args: argparse.Namespace) -> int:
    from .compose import rollback_skill

    result = rollback_skill(
        name=args.name,
        dest=args.dest,
        snapshot_id=args.snapshot,
    )
    human = (
        f"rolled back {args.name} to snapshot {result['snapshot_id']} "
        f"(restored: {', '.join(result['restored']) or 'none'})"
    )
    if result["removed_siblings"]:
        human += f"; removed installed skills: {', '.join(result['removed_siblings'])}"
    _emit(result, args, human)
    return 0


def _run_propose(args: argparse.Namespace) -> int:
    from .proposal import load_proposal, plan_proposal

    record = load_proposal(args.file, proposal_id=args.proposal_id)
    plan = plan_proposal(
        record,
        dest=args.dest,
        name=args.name,
        adopt_user_blocks=args.adopt,
    )
    payload = {
        "ok": True,
        "proposal_id": record["proposal_id"],
        "target_skill": plan["name"],
        "target_section": record["target_section"],
        "changed": plan["changed"],
        "diff": plan["diff"],
        "already_adopted": plan["already_adopted"],
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(plan["diff"], end="")
    return 0


def _run_validate(args: argparse.Namespace) -> int:
    from .proposal import is_pending_proposal, load_proposal, plan_proposal

    record = load_proposal(args.file, proposal_id=args.proposal_id)
    payload = {
        "ok": True,
        "proposal_id": record["proposal_id"],
        "target_skill": record["target_skill"],
        "target_section": record["target_section"],
    }
    if args.dest is None:
        message = (
            "schema-only validation: pending suggestions are advisory"
            if is_pending_proposal(record)
            else "schema-only validation (pass --dest to run trigger & composition checks)"
        )
        payload.update(validation="schema-only", message=message)
        _emit(payload, args, f"valid proposal {record['proposal_id']}: {message}")
    else:
        plan = plan_proposal(record, dest=args.dest, name=args.name)
        payload.update(validation="full", target_skill=plan["name"])
        _emit(payload, args, f"valid proposal {record['proposal_id']}")
    return 0


def _run_apply(args: argparse.Namespace) -> int:
    from .proposal import apply_proposal, load_proposal, plan_proposal
    from .skillfile import PersonalError

    record = load_proposal(args.file, proposal_id=args.proposal_id)
    if not args.apply:
        plan = plan_proposal(
            record,
            dest=args.dest,
            name=args.name,
            adopt_user_blocks=args.adopt,
        )
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "proposal_id": record["proposal_id"],
                        "target_skill": plan["name"],
                        "target_section": record["target_section"],
                        "changed": plan["changed"],
                        "diff": plan["diff"],
                        "applied": False,
                        "already_adopted": plan["already_adopted"],
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            print(plan["diff"], end="")
        raise PersonalError(
            "explicit --apply is required to adopt this proposal; no files were written"
        )
    result = apply_proposal(
        record,
        dest=args.dest,
        name=args.name,
        adopt_user_blocks=args.adopt,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif result["already_adopted"]:
        print(
            f"proposal {result['proposal_id']} already adopted on {result['target_skill']}"
        )
    else:
        if result["diff"]:
            print(result["diff"], end="")
        print(
            f"applied proposal {result['proposal_id']} to {result['target_skill']} "
            f"(snapshot {result['snapshot']['id']})"
        )
    if not args.json:
        _emit_cleanup_warnings(result)
    return 0


def _run_check(args: argparse.Namespace) -> int:
    from .graph import inspect_root

    inspection = inspect_root(args.dest)
    if args.json:
        print(json.dumps(inspection, indent=2, ensure_ascii=False))
    else:
        if inspection["findings"]:
            print(f"FAIL {args.dest} ({len(inspection['findings'])} finding(s))")
            for finding in inspection["findings"]:
                print(f"  {finding}")
        else:
            print(f"PASS {args.dest} ({len(inspection['skills'])} skill(s))")
    return 1 if inspection["findings"] else 0


def _run_route(args: argparse.Namespace) -> int:
    from .compose import route_skills

    result = route_skills(
        dest=args.dest,
        prompt=args.prompt,
        host=args.host,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        matched = [item["skill"] for item in result["matched"]]
        print(f"matched: {', '.join(matched) or '(none)'}")
        print(f"visible: {', '.join(result['visible'])}")
    return 0


def _proposal_input(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--file", required=True, type=Path, help="hoa.proposal.v1 JSON or JSONL file"
    )
    parser.add_argument(
        "--proposal-id", help="select a proposal by ID (required for multiple records)"
    )


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    from . import evolve_commands, learn_commands
    from .rules import PREFERENCE_HELP, TRIGGER_HELP

    personal = subparsers.add_parser(
        "personal",
        help="compose, discover, validate, and evolve user-owned personal entry skills",
    )
    commands = personal.add_subparsers(dest="command", required=True)
    learn_commands.register(commands)
    evolve_commands.register(commands)

    init = commands.add_parser(
        "init",
        help="create a fresh user-owned entry skill composed by reference from selected capabilities",
    )
    init.add_argument(
        "--name", required=True, help="kebab-case name of the user entry skill"
    )
    init.add_argument("--dest", required=True, type=Path, help="host skills root")
    init.add_argument(
        "--capability",
        action="append",
        default=[],
        help="capability skill to compose by reference (repeatable or comma-separated)",
    )
    init.add_argument(
        "--capabilities",
        action="append",
        default=[],
        help="comma-separated capability names (alias of --capability)",
    )
    init.add_argument("--trigger", action="append", default=[], help=TRIGGER_HELP)
    init.add_argument("--preference", action="append", default=[], help=PREFERENCE_HELP)
    init.add_argument(
        "--source",
        type=_source_path,
        help="HOA skills source root (default: HOA_PERSONAL_SOURCE, ./skills, repo skills/, "
        "then the packaged six-skill starter catalog)",
    )
    init.add_argument("--json", action="store_true", help="emit JSON output")
    init.set_defaults(func=_run_init)

    discover = commands.add_parser(
        "discover",
        help="inspect discovery footprint and opt in expanded discovery for selected skills",
    )
    discover.add_argument(
        "--dest", type=Path, help="host skills root to inspect or expand"
    )
    discover.add_argument("--source", type=_source_path, help="HOA skills source root")
    discover.add_argument(
        "--enable",
        action="append",
        default=[],
        help="copy a skill into --dest and make it model-visible in that host root (repeatable)",
    )
    discover.add_argument(
        "--host",
        action="append",
        default=[],
        choices=HOSTS,
        help="project host visibility rules (repeatable; default: all hosts)",
    )
    discover.add_argument("--json", action="store_true", help="emit JSON output")
    discover.set_defaults(func=_run_discover)

    update = commands.add_parser(
        "update",
        help="preview or apply an idempotent update preserving user-edited blocks",
    )
    update.add_argument("--name", required=True, help="personal skill name")
    update.add_argument("--dest", required=True, type=Path, help="host skills root")
    update_mode = update.add_mutually_exclusive_group()
    update_mode.add_argument(
        "--preview",
        action="store_true",
        help="show a unified diff without writing (default when --apply is absent)",
    )
    update_mode.add_argument(
        "--apply",
        action="store_true",
        help="write the update and keep a reversible snapshot",
    )
    update.add_argument(
        "--add-capability",
        action="append",
        default=[],
        help="capability to add to base_refs (repeatable)",
    )
    update.add_argument(
        "--remove-capability",
        action="append",
        default=[],
        help="capability to remove from base_refs (repeatable)",
    )
    update.add_argument(
        "--adopt",
        action="store_true",
        help="explicitly allow overwriting a user-modified managed block",
    )
    update.add_argument(
        "--source",
        type=_source_path,
        help="HOA skills source root for added capabilities",
    )
    update.add_argument("--json", action="store_true", help="emit JSON output")
    update.set_defaults(func=_run_update)

    rollback = commands.add_parser(
        "rollback",
        help="restore the previous snapshot byte-identically",
    )
    rollback.add_argument("--name", required=True, help="personal skill name")
    rollback.add_argument("--dest", required=True, type=Path, help="host skills root")
    rollback.add_argument("--snapshot", help="snapshot id (default: latest)")
    rollback.add_argument("--json", action="store_true", help="emit JSON output")
    rollback.set_defaults(func=_run_rollback)

    propose = commands.add_parser(
        "propose",
        help="validate a hoa.proposal.v1 record and preview its unified diff without writing",
    )
    _proposal_input(propose)
    propose.add_argument("--dest", required=True, type=Path, help="host skills root")
    propose.add_argument("--name", help="target personal skill name")
    propose.add_argument(
        "--adopt",
        action="store_true",
        help="preview replacing user-modified blocks explicitly",
    )
    propose.add_argument("--json", action="store_true", help="emit JSON output")
    propose.set_defaults(func=_run_propose)

    validate = commands.add_parser(
        "validate",
        help="validate a hoa.proposal.v1 record (schema only unless --dest is given)",
    )
    _proposal_input(validate)
    validate.add_argument(
        "--dest", type=Path, help="host skills root for full validation"
    )
    validate.add_argument("--name", help="target personal skill name")
    validate.add_argument("--json", action="store_true", help="emit JSON output")
    validate.set_defaults(func=_run_validate)

    apply = commands.add_parser(
        "apply",
        help="preview a proposal; write only with explicit --apply and a rollback snapshot",
    )
    _proposal_input(apply)
    apply.add_argument("--dest", required=True, type=Path, help="host skills root")
    apply.add_argument("--name", help="target personal skill name")
    apply.add_argument(
        "--apply",
        action="store_true",
        help="explicitly adopt the proposal (required to write)",
    )
    apply.add_argument(
        "--adopt",
        action="store_true",
        help="explicitly allow replacing a user-modified block",
    )
    apply.add_argument("--json", action="store_true", help="emit JSON output")
    apply.set_defaults(func=_run_apply)

    check = commands.add_parser(
        "check",
        help="run frontmatter, visibility, composition, and flat-sibling closure checks",
    )
    check.add_argument("--dest", required=True, type=Path, help="host skills root")
    check.add_argument("--json", action="store_true", help="emit JSON output")
    check.set_defaults(func=_run_check)

    route = commands.add_parser(
        "route",
        help="show visible skills and composed capability load paths matching a prompt",
    )
    route.add_argument("--dest", required=True, type=Path, help="host skills root")
    route.add_argument("--prompt", required=True, help="user request text")
    route.add_argument(
        "--host",
        default="claude",
        choices=HOSTS,
        help="host discovery policy (default: claude)",
    )
    route.add_argument("--json", action="store_true", help="emit JSON output")
    route.set_defaults(func=_run_route)
