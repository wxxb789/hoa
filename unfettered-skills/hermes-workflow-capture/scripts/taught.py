#!/usr/bin/env python3
"""Draft -> confirm -> publish -> track, for skills the owner teaches at runtime.

The live skill tree is `$HERMES_HOME/skills/`; a draft lives outside it in
`$HERMES_HOME/skills_draft/` so nothing loads or harvests an unconfirmed draft.
`approve` is the only step that moves a draft into the live tree, and it is run
only after the owner's explicit confirmation.

State: $HERMES_HOME/state/taught-skills.json
Usage: taught.py {new,list,show,approve,discard,use} ...

Text checks use a character scanner, not `re` (owner rule).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import sys
import time

SLUG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def home() -> pathlib.Path:
    env = os.environ.get("HERMES_HOME")
    return pathlib.Path(env) if env else pathlib.Path.home() / ".hermes"


HERMES = home()
DRAFT_DIR = HERMES / "skills_draft"
SKILLS_DIR = HERMES / "skills"
LEDGER = HERMES / "state" / "taught-skills.json"


class Fail(Exception):
    """Refuse rather than half-write."""


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def valid_slug(slug: str) -> bool:
    if not slug or len(slug) > 40:
        return False
    if slug[0] == "-" or slug[-1] == "-" or "--" in slug:
        return False
    return all(c in SLUG_CHARS for c in slug)


def load_ledger() -> dict:
    if not LEDGER.exists():
        return {"version": 1, "skills": {}}
    try:
        data = json.loads(LEDGER.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Fail(f"ledger unreadable ({exc}); refusing to write") from exc
    data.setdefault("skills", {})
    return data


def save_ledger(ledger: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, LEDGER)


def draft_path(slug: str) -> pathlib.Path:
    return DRAFT_DIR / slug


def read_meta(slug: str) -> dict:
    path = draft_path(slug) / "draft.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def cmd_new(args: argparse.Namespace) -> int:
    if not valid_slug(args.slug):
        raise Fail(f"bad slug {args.slug!r}: lowercase letters, digits, single hyphens, <=40")
    target = draft_path(args.slug)
    if target.exists():
        raise Fail(f"draft {args.slug} already exists at {target}")
    steps = sys.stdin.read().strip() if args.steps == "-" else (args.steps or "").strip()
    if not steps:
        raise Fail("empty body: pass steps with --steps - (stdin) or --steps TEXT")
    body = steps if steps.startswith("#") else f"# {args.slug}\n\n## Steps\n\n{steps}\n"
    skill = (
        "---\n"
        f"name: {args.slug}\n"
        f"description: {args.description.strip()}\n"
        "metadata:\n"
        "  provenance: user-provided\n"
        "---\n\n"
        f"{body}\n\n## Trigger\n\n{args.trigger.strip()}\n"
    )
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text(skill, encoding="utf-8")
    meta = {
        "slug": args.slug, "description": args.description.strip(),
        "trigger": args.trigger.strip(), "category": args.category,
        "provenance": "user-provided", "status": "draft", "created": now(),
    }
    (target / "draft.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"draft {args.slug} -> {target}")
    print(f"SKILL.md ({len(skill)} bytes); approve with: taught.py approve {args.slug}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    ledger = load_ledger()["skills"]
    rows = sorted(LEDGER.parent.parent.joinpath("skills_draft").iterdir()) if DRAFT_DIR.is_dir() else []
    drafts = [p.name for p in rows if p.is_dir()]
    if drafts:
        print("drafts:")
        for slug in drafts:
            meta = read_meta(slug)
            print(f"  {slug}  cat={meta.get('category', '?')}  {meta.get('description', '')}")
    if ledger:
        print("ledger:")
        for slug, e in sorted(ledger.items()):
            print(f"  {slug}  status={e.get('status')}  uses={e.get('uses', 0)}  path={e.get('path', '-')}")
    if not drafts and not ledger:
        print("no drafts, no ledger entries")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    path = draft_path(args.slug) / "SKILL.md"
    if not path.is_file():
        raise Fail(f"no draft {args.slug}")
    sys.stdout.write(path.read_text(encoding="utf-8"))
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    src = draft_path(args.slug)
    if not src.is_dir():
        raise Fail(f"no draft {args.slug}")
    meta = read_meta(args.slug)
    if not valid_slug(args.slug):
        raise Fail(f"bad slug {args.slug!r}")
    category = args.category or meta.get("category") or "productivity"
    # category is one path segment: reject traversal or nesting
    if not category or "/" in category or category in (".", ".."):
        raise Fail(f"bad category {category!r}")
    dest = SKILLS_DIR / category / args.slug
    if dest.exists():
        raise Fail(f"destination exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    ledger = load_ledger()
    ledger["skills"][args.slug] = {
        "status": "published", "uses": 0, "category": category,
        "path": str(dest), "provenance": meta.get("provenance", "user-provided"),
        "published": now(),
    }
    save_ledger(ledger)
    print(f"published {args.slug} -> {dest}")
    print("harvest tick (skill-harvest-unfettered.py) lands it in the skills repo; hoa-sync publishes it.")
    return 0


def cmd_discard(args: argparse.Namespace) -> int:
    src = draft_path(args.slug)
    if not src.is_dir():
        raise Fail(f"no draft {args.slug}")
    shutil.rmtree(src)
    print(f"discarded draft {args.slug}")
    return 0


def cmd_use(args: argparse.Namespace) -> int:
    ledger = load_ledger()
    entry = ledger["skills"].get(args.slug)
    if not entry:
        raise Fail(f"{args.slug} is not in the ledger (was it approved?)")
    entry["uses"] = int(entry.get("uses", 0)) + 1
    entry.setdefault("use_log", []).append({"ts": now(), "evidence": args.evidence or ""})
    if entry["uses"] >= 3 and entry.get("status") == "published":
        entry["status"] = "verified"
    save_ledger(ledger)
    print(f"{args.slug}: uses={entry['uses']} status={entry['status']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Taught-skill draft/approve/use manager.")
    sub = p.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("new")
    n.add_argument("slug")
    n.add_argument("--description", required=True)
    n.add_argument("--trigger", required=True)
    n.add_argument("--category", default=None)
    n.add_argument("--steps", default="-")
    n.set_defaults(fn=cmd_new)

    sub.add_parser("list").set_defaults(fn=cmd_list)

    s = sub.add_parser("show")
    s.add_argument("slug")
    s.set_defaults(fn=cmd_show)

    a = sub.add_parser("approve")
    a.add_argument("slug")
    a.add_argument("--category", default=None)
    a.set_defaults(fn=cmd_approve)

    d = sub.add_parser("discard")
    d.add_argument("slug")
    d.set_defaults(fn=cmd_discard)

    u = sub.add_parser("use")
    u.add_argument("slug")
    u.add_argument("--evidence", default="")
    u.set_defaults(fn=cmd_use)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except Fail as exc:
        print(f"taught.py: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
