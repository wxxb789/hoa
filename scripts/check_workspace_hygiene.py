#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Audit a repository (and optionally its parent directory) for workspace hygiene violations.

Checks:
  1. Forbidden repo-internal scratch/temp/worktree directories (default:
     `.tmp`, `tmp`, `temp`, `.scratch`, `scratch`, `.context`, `.tmp-artifacts`,
     `.claude/worktrees`), honoring an optional `.hoa-hygiene-allow` file (one
     relative path per line, `#` comments ignored) or `--allow` flags.
  2. With `--check-parent`: ad-hoc sibling directories in `{repo_parent}` matching
     `wt-*`, `scratch-*`, or `tmp-*`.

Every violation names BOTH the offending path AND the exact legal replacement
resolved by `workspace_paths.py`.

Usage:
    uv run scripts/check_workspace_hygiene.py --repo .
    uv run scripts/check_workspace_hygiene.py --repo . --check-parent --slug my-task
    uv run scripts/check_workspace_hygiene.py --repo . --json

Exit codes: 0 clean, 1 hygiene violations found, 2 CLI/config error.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import skill_config
import workspace_paths

ALLOWLIST_FILE = ".hoa-hygiene-allow"
PARENT_CLUTTER_PATTERNS = ("wt-*", "scratch-*", "tmp-*")


@dataclass(frozen=True)
class HygieneViolation:
    """One workspace hygiene violation with an exact legal replacement path."""

    kind: str
    offending_path: str
    replacement_category: str
    replacement_path: str
    message: str


def load_allowlist(repo: Path, extra_allow: list[str] | None = None) -> set[str]:
    """Read `.hoa-hygiene-allow` (if present) plus any CLI `--allow` entries."""
    allowed: set[str] = set()
    allow_file = repo / ALLOWLIST_FILE
    if allow_file.is_file():
        for raw_line in allow_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.split("#", 1)[0].strip().strip("/\\")
            if line:
                allowed.add(Path(line).as_posix())
    for item in extra_allow or ():
        cleaned = item.strip().strip("/\\")
        if cleaned:
            allowed.add(Path(cleaned).as_posix())
    return allowed


def _replacement_for_repo_path(rel_posix: str, resolved: dict[str, workspace_paths.PathResolution]) -> tuple[str, str]:
    lower = rel_posix.lower()
    if "worktree" in lower:
        return "worktree", resolved["worktree"].value
    if "artifact" in lower:
        return "artifacts", resolved["artifacts"].value
    if "scratch" in lower or "context" in lower:
        return "scratch", resolved["scratch"].value
    return "temp", resolved["temp"].value


def _replacement_for_parent_entry(name: str, resolved: dict[str, workspace_paths.PathResolution]) -> tuple[str, str]:
    lower = name.lower()
    if lower.startswith("wt-"):
        return "worktree", resolved["worktree"].value
    if lower.startswith("scratch-"):
        return "scratch", resolved["scratch"].value
    return "temp", resolved["temp"].value


def check_repo_hygiene(
    repo: Path | str,
    *,
    slug: str = "default",
    check_parent: bool = False,
    allow: list[str] | None = None,
    forbidden_override: str | None = None,
    env: Mapping[str, str] | None = None,
    config_root: Path | str | None = None,
) -> list[HygieneViolation]:
    """Scan repo (and optionally its parent) and return all hygiene violations."""
    repo_path = Path(repo).expanduser().resolve()
    if not repo_path.is_dir():
        raise FileNotFoundError(f"repository path is not a directory: {repo_path}")

    env_map = os.environ if env is None else env
    resolved = workspace_paths.resolve_all(
        repo=repo_path,
        slug=slug,
        env=env_map,
        config_root=config_root,
    )
    forbidden, _, _ = workspace_paths.resolve_forbidden_paths(
        flag=forbidden_override,
        env=env_map,
        config_root=config_root,
    )
    allowed = load_allowlist(repo_path, allow)
    violations: list[HygieneViolation] = []

    for rel in forbidden:
        rel_posix = Path(rel).as_posix()
        if rel_posix in allowed:
            continue
        candidate = repo_path / rel_posix
        if candidate.exists():
            category, replacement = _replacement_for_repo_path(rel_posix, resolved)
            violations.append(
                HygieneViolation(
                    kind="repo-internal-forbidden",
                    offending_path=str(candidate),
                    replacement_category=category,
                    replacement_path=replacement,
                    message=(
                        f"forbidden repo-internal path '{rel_posix}' found at {candidate}; "
                        f"move to legal {category} path: {replacement}"
                    ),
                )
            )

    if check_parent:
        parent = repo_path.parent
        if parent.is_dir():
            # Configured external destinations (and their ancestors inside parent) are legal,
            # even if their basename matches a sibling-clutter pattern like `wt-*`.
            legal_destinations = {
                Path(res.value).expanduser().resolve()
                for res in resolved.values()
            }
            for entry in sorted(parent.iterdir(), key=lambda p: p.name):
                if entry == repo_path or not entry.is_dir():
                    continue
                entry_resolved = entry.resolve()
                if any(
                    dest == entry_resolved or entry_resolved in dest.parents
                    for dest in legal_destinations
                ):
                    continue
                if any(fnmatch.fnmatch(entry.name, pat) for pat in PARENT_CLUTTER_PATTERNS):
                    category, replacement = _replacement_for_parent_entry(entry.name, resolved)
                    violations.append(
                        HygieneViolation(
                            kind="parent-sibling-clutter",
                            offending_path=str(entry),
                            replacement_category=category,
                            replacement_path=replacement,
                            message=(
                                f"ad-hoc sibling directory '{entry.name}' found in {parent}; "
                                f"use legal {category} path: {replacement}"
                            ),
                        )
                    )

    return violations


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Target repository directory (default: .)")
    parser.add_argument("--slug", default="default", help="Task or PR slug used when rendering legal replacement paths")
    parser.add_argument("--check-parent", action="store_true", help="Also scan repo parent for wt-*/scratch-*/tmp-* clutter")
    parser.add_argument("--allow", action="append", default=[], help="Allowlist one repo-relative path (repeatable)")
    parser.add_argument("--forbidden", default=None, help="Override comma-separated repo_internal_forbidden list")
    parser.add_argument("--config-root", default=None, help="Override XDG_CONFIG_HOME for testing/isolation")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        violations = check_repo_hygiene(
            args.repo,
            slug=args.slug,
            check_parent=args.check_parent,
            allow=args.allow,
            forbidden_override=args.forbidden,
            config_root=args.config_root,
        )
    except (OSError, ValueError, skill_config.ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        payload = {
            "ok": not violations,
            "repo": str(Path(args.repo).expanduser().resolve()),
            "violations": [
                {
                    "kind": v.kind,
                    "offending_path": v.offending_path,
                    "replacement_category": v.replacement_category,
                    "replacement_path": v.replacement_path,
                    "message": v.message,
                }
                for v in violations
            ],
        }
        print(json.dumps(payload, indent=2))
    elif violations:
        for v in violations:
            print(f"hygiene violation [{v.kind}]: {v.message}", file=sys.stderr)
    else:
        print(f"workspace hygiene clean: {Path(args.repo).expanduser().resolve()}")

    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
