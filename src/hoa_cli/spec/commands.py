"""CLI registration for `hoa spec list|compose`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .compose import (
    STACK_ALIASES,
    SpecComposeError,
    available_prompt_modules,
    available_stack_overlays,
    compose_spec,
    load_profiles,
)


def _run_list(args: argparse.Namespace) -> int:
    module_dirs = [Path(p) for p in (args.module_dir or ())]
    extra_stack_dirs = [Path(p) for p in (args.extra_stack_dir or ())]
    profile_file = Path(args.profile_file) if args.profile_file else None
    profiles = load_profiles(profile_file=profile_file)
    modules = available_prompt_modules(module_dirs)
    stacks = available_stack_overlays(extra_stack_dirs=extra_stack_dirs)

    if args.json:
        payload = {
            "profiles": {name: list(mods) for name, mods in sorted(profiles.items())},
            "modules": modules,
            "stacks": stacks,
            "stack_aliases": dict(sorted(STACK_ALIASES.items())),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print("Stacks:")
    for name in stacks:
        aliases = [a for a, target in sorted(STACK_ALIASES.items()) if target == name]
        suffix = f" (aliases: {', '.join(aliases)})" if aliases else ""
        print(f"  - {name}{suffix}")
    if modules:
        print("Modules:")
        for name in modules:
            print(f"  - {name}")
    if profiles:
        print("Profiles:")
        for name, mods in sorted(profiles.items()):
            print(f"  - {name}: {', '.join(mods)}")
    return 0


def _run_compose(args: argparse.Namespace) -> int:
    if args.spec_file and args.task is not None:
        raise SpecComposeError("Pass either --spec-file or --task, not both.")

    task_text = ""
    if args.spec_file:
        spec_path = Path(args.spec_file)
        if not spec_path.is_file():
            raise SpecComposeError(f"Spec task file does not exist: {spec_path}")
        task_text = spec_path.read_text(encoding="utf-8-sig")
    elif args.task is not None:
        task_text = args.task

    module_dirs = [Path(p) for p in (args.module_dir or ())]
    extra_stack_dirs = [Path(p) for p in (args.extra_stack_dir or ())]
    profile_file = Path(args.profile_file) if args.profile_file else None
    profiles = (
        load_profiles(profile_file=profile_file)
        if (args.profile is not None or profile_file is not None)
        else {}
    )
    auto_stack_dir = Path(args.auto_stack) if args.auto_stack else None

    rendered = compose_spec(
        module_dirs=module_dirs,
        profile=args.profile,
        profiles=profiles,
        modules=args.module or (),
        exclude=args.exclude or (),
        stacks=args.stack or (),
        auto_stack_dir=auto_stack_dir,
        extra_stack_dirs=extra_stack_dirs,
        task_text=task_text,
    )

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(rendered.encode("utf-8"))
        return 0

    sys.stdout.write(rendered)
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    spec = subparsers.add_parser(
        "spec",
        help="List and compose prompt-cache-ordered worker specs with portable stack overlays",
    )
    spec_sub = spec.add_subparsers(dest="command", required=True)

    list_cmd = spec_sub.add_parser(
        "list", help="List available stacks, modules, and profiles"
    )
    list_cmd.add_argument(
        "--module-dir",
        action="append",
        help="Directory containing prompt module Markdown files (repeatable)",
    )
    list_cmd.add_argument(
        "--profile-file",
        help="TOML/JSON/YAML file defining named module profiles",
    )
    list_cmd.add_argument(
        "--extra-stack-dir",
        action="append",
        help="Directory containing extra or `<id>.local.md` stack overlays (repeatable)",
    )
    list_cmd.add_argument("--json", action="store_true", help="Emit JSON output")
    list_cmd.set_defaults(func=_run_list)

    compose_cmd = spec_sub.add_parser(
        "compose",
        help="Compose a worker spec with stable prefix before variable task text",
    )
    compose_cmd.add_argument(
        "--module-dir",
        action="append",
        help="Directory containing prompt module Markdown files (repeatable)",
    )
    compose_cmd.add_argument(
        "--profile",
        help="Operator-defined profile name from --profile-file or [spec.profiles] in skills.toml",
    )
    compose_cmd.add_argument(
        "--profile-file",
        help="TOML/JSON/YAML file defining named module profiles",
    )
    compose_cmd.add_argument(
        "--module",
        action="append",
        help="Include a prompt module stem (repeatable)",
    )
    compose_cmd.add_argument(
        "--exclude",
        action="append",
        help="Exclude a prompt module stem (repeatable)",
    )
    compose_cmd.add_argument(
        "--stack",
        action="append",
        help="Include a stack overlay stem (e.g. python, typescript, ts; repeatable)",
    )
    compose_cmd.add_argument(
        "--auto-stack",
        help="Auto-detect stacks in the given repository directory (depth <= 2 + .harness/)",
    )
    compose_cmd.add_argument(
        "--extra-stack-dir",
        action="append",
        help="Append `<id>.md` / `<id>.local.md` overrides from this directory (repeatable)",
    )
    compose_cmd.add_argument(
        "--spec-file",
        help="Path to variable task text appended after the stable prefix",
    )
    compose_cmd.add_argument(
        "--task",
        help="Inline variable task text appended after the stable prefix",
    )
    compose_cmd.add_argument(
        "--output",
        "-o",
        help="Write composed spec with LF endings to this path instead of stdout",
    )
    compose_cmd.set_defaults(func=_run_compose)
