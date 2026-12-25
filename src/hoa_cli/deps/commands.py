"""CLI registration for `hoa deps list|install|status`."""

from __future__ import annotations

import argparse
from pathlib import Path

from ..io import emit_json
from .manager import (
    compute_status,
    filter_sources,
    load_sources,
    resolve_skills_dir,
    run_install,
)


def _scope_global(args: argparse.Namespace) -> bool:
    return not bool(getattr(args, "project", False))


def _run_list(args: argparse.Namespace) -> int:
    sources = filter_sources(
        load_sources(manifest=args.manifest),
        selected=args.source or None,
        include_empty=True,
    )
    if args.json:
        payload = [
            {
                "source": src.name,
                "group": src.group,
                "repo": src.repo,
                "install_source": src.install_source,
                "role": src.role,
                "used_by": list(src.used_by),
                "included_count": len(src.included),
                "excluded_count": src.excluded_count,
                "skills": [
                    {
                        "name": skill.name,
                        "path": skill.rel_path,
                        "reason": skill.reason,
                    }
                    for skill in src.included
                ],
            }
            for src in sources
        ]
        emit_json(payload, ascii_only=True)
        return 0

    for idx, src in enumerate(sources):
        if idx > 0:
            print()
        modes = ", ".join(src.used_by) if src.used_by else "Reference-only (excluded)"
        print(f"== {src.group} [{src.name}] ==")
        print(f"  Repo:    {src.repo} (install: {src.install_source})")
        print(f"  Modes:   {modes}")
        if src.role:
            print(f"  Role:    {src.role}")
        print(
            f"  Skills:  {len(src.included)} included / {src.excluded_count} excluded"
        )
        for skill in src.included:
            print(f"    - {skill.name}: {skill.reason}")
    return 0


def _run_status(args: argparse.Namespace) -> int:
    sources = filter_sources(
        load_sources(manifest=args.manifest),
        selected=args.source or None,
        include_empty=False,
    )
    skills_dir = resolve_skills_dir(
        agent=args.agent,
        global_install=_scope_global(args),
        skills_dir=args.skills_dir,
    )
    rows = compute_status(sources, skills_dir)
    total_installed = sum(len(row["installed"]) for row in rows)
    total_missing = sum(len(row["missing"]) for row in rows)
    total_all = sum(row["total"] for row in rows)

    if args.json:
        payload = {
            "skills_dir": str(skills_dir),
            "installed": total_installed,
            "missing": total_missing,
            "total": total_all,
            "sources": rows,
        }
        emit_json(payload, ascii_only=True)
        return 0

    print(f"Skills directory: {skills_dir}")
    print(f"Summary: {total_installed}/{total_all} installed, {total_missing} missing")
    for row in rows:
        modes = ", ".join(row["used_by"]) if row["used_by"] else "n/a"
        print(
            f"\n[{row['source']}] {row['group']} ({len(row['installed'])}/{row['total']} installed; modes: {modes})"
        )
        if row["installed"]:
            print(
                f"  installed ({len(row['installed'])}): {', '.join(row['installed'])}"
            )
        if row["missing"]:
            print(f"  missing   ({len(row['missing'])}): {', '.join(row['missing'])}")
    if total_missing:
        print(
            "\nRun `hoa deps install` (add `--dry-run` to preview commands) to install missing skills."
        )
    return 0


def _run_install(args: argparse.Namespace) -> int:
    sources = filter_sources(
        load_sources(manifest=args.manifest),
        selected=args.source or None,
        include_empty=False,
    )
    rc, results = run_install(
        sources,
        agent=args.agent,
        global_install=_scope_global(args),
        yes=args.yes,
        dry_run=args.dry_run,
        json_output=args.json,
    )
    if args.json:
        emit_json({"ok": rc == 0, "results": results}, ascii_only=True)
        return rc

    if not results:
        print("No installable external skills matched the selected source(s).")
        return 0

    for item in results:
        if args.dry_run:
            print(f"# {item['group']} ({item['skills']} skills)")
            print(item["command"])
        else:
            status = item["status"]
            print(f"[{status}] {item['source']} ({item['skills']} skills)")
    return rc


def _add_scope_flags(parser: argparse.ArgumentParser) -> None:
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--global",
        dest="project",
        action="store_false",
        default=argparse.SUPPRESS,
        help="use global skills scope (default)",
    )
    scope.add_argument(
        "--project",
        dest="project",
        action="store_true",
        default=argparse.SUPPRESS,
        help="use current project skills scope (omit -g)",
    )
    parser.set_defaults(project=False)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    deps = subparsers.add_parser(
        "deps",
        help="inspect and install HOA's curated external skill dependencies",
    )
    commands = deps.add_subparsers(dest="command", required=True)

    list_cmd = commands.add_parser(
        "list",
        help="list curated external skill packs grouped by upstream source",
    )
    list_cmd.add_argument(
        "--source",
        action="append",
        default=[],
        help="filter to one or more source names (repeatable)",
    )
    list_cmd.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="optional path to external-skills.yaml",
    )
    list_cmd.add_argument("--json", action="store_true", help="emit JSON output")
    list_cmd.set_defaults(func=_run_list)

    install_cmd = commands.add_parser(
        "install",
        help="install curated external skill dependencies via `npx skills add`",
    )
    install_cmd.add_argument(
        "--source",
        action="append",
        default=[],
        help="install only specified source name(s) (repeatable)",
    )
    install_cmd.add_argument(
        "--agent",
        default=None,
        help="target agent runtime passed to `npx skills add -a <agent>`",
    )
    _add_scope_flags(install_cmd)
    install_cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="print exact `npx skills add` commands without executing them",
    )
    install_cmd.add_argument(
        "--yes",
        "-y",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="pass -y to `npx skills add` for non-interactive install (default: enabled)",
    )
    install_cmd.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="optional path to external-skills.yaml",
    )
    install_cmd.add_argument("--json", action="store_true", help="emit JSON output")
    install_cmd.set_defaults(func=_run_install)

    status_cmd = commands.add_parser(
        "status",
        help="show which curated external skills are installed vs missing",
    )
    status_cmd.add_argument(
        "--source",
        action="append",
        default=[],
        help="filter status check to specified source name(s) (repeatable)",
    )
    status_cmd.add_argument(
        "--agent",
        default=None,
        help="agent runtime whose skills directory to inspect (default: ~/.agents/skills)",
    )
    _add_scope_flags(status_cmd)
    status_cmd.add_argument(
        "--skills-dir",
        type=Path,
        default=None,
        help="explicit skills directory override",
    )
    status_cmd.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="optional path to external-skills.yaml",
    )
    status_cmd.add_argument("--json", action="store_true", help="emit JSON output")
    status_cmd.set_defaults(func=_run_status)
