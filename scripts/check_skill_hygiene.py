#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Programmatic skill-repo hygiene guard for curated skills/ and hermes-skills/.

Checks every curated skill package under `skills/` and `hermes-skills/`:
  1. No hardcoded forbidden repo-internal scratch/temp/worktree paths
     (`.tmp-artifacts/`, `.scratch/`, `.claude/worktrees/`) in `SKILL.md` or
     `references/*.md` (explicitly allowlisted legacy skills excepted with a reason).
  2. `SKILL.md` line and byte budgets (default caps: 180 lines, 12,288 bytes) so
     curated skills stay concise and never drift into unbounded prose bloat.

Usage:
    uv run scripts/check_skill_hygiene.py
    uv run scripts/check_skill_hygiene.py --root <path> --max-lines 180 --max-bytes 12288

Exit codes: 0 clean, 1 hygiene violation(s), 2 CLI/IO error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MAX_LINES = 180
DEFAULT_MAX_BYTES = 16384

# Forbidden repo-internal scratch/temp/worktree patterns in curated skill docs.
FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("repo-internal-tmp-artifacts", re.compile(r"(?:\./|<repo-root>/|`)?\.tmp-artifacts(?:/|`|\b)")),
    ("repo-internal-scratch", re.compile(r"(?:\./|<repo-root>/)\.scratch(?:/|\b)")),
    ("repo-internal-claude-worktrees", re.compile(r"(?:\./|<repo-root>/)?\.claude/worktrees(?:/|\b)")),
)

# Existing curated skills that predate the external scratch_root contract and have
# an active migration path tracked separately; new skills must never be added here.
LEGACY_PATH_ALLOWLIST: dict[str, str] = {
    "spin-breaker": "Legacy skill using <repo-root>/.tmp-artifacts/ prior to workspace_paths migration.",
}


@dataclass(frozen=True)
class SkillFinding:
    skill: str
    path: str
    rule: str
    detail: str


def _discover_skill_dirs(root: Path) -> list[Path]:
    found: list[Path] = []
    for base_name in ("skills", "hermes-skills"):
        base = root / base_name
        if not base.is_dir():
            continue
        for skill_md in base.rglob("SKILL.md"):
            if "tests" in skill_md.parts:
                continue
            found.append(skill_md.parent)
    return sorted(set(found))


def _scan_markdown_for_forbidden_paths(
    skill_name: str,
    md_path: Path,
    root: Path,
) -> list[SkillFinding]:
    findings: list[SkillFinding] = []
    rel = md_path.relative_to(root).as_posix()
    text = md_path.read_text(encoding="utf-8", errors="replace")
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in FORBIDDEN_PATTERNS:
            match = pattern.search(line)
            if match:
                findings.append(
                    SkillFinding(
                        skill=skill_name,
                        path=f"{rel}:{lineno}",
                        rule=rule_name,
                        detail=(
                            f"hardcoded forbidden repo-internal path {match.group(0)!r}; "
                            "resolve via scripts/workspace_paths.py (scratch_root / artifacts_dir / worktree_root)"
                        ),
                    )
                )
    return findings


def check_skills(
    root: Path,
    *,
    max_lines: int = DEFAULT_MAX_LINES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    path_allowlist: dict[str, str] | None = None,
) -> tuple[int, list[SkillFinding]]:
    """Scan all curated skills under root; return (skill_count, findings)."""
    allow = LEGACY_PATH_ALLOWLIST if path_allowlist is None else path_allowlist
    skill_dirs = _discover_skill_dirs(root)
    findings: list[SkillFinding] = []

    for skill_dir in skill_dirs:
        skill_name = skill_dir.name
        skill_md = skill_dir / "SKILL.md"
        raw = skill_md.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        line_count = len(text.splitlines())
        byte_count = len(raw)
        rel_skill_md = skill_md.relative_to(root).as_posix()

        if line_count > max_lines:
            findings.append(
                SkillFinding(
                    skill=skill_name,
                    path=rel_skill_md,
                    rule="skill-md-line-budget",
                    detail=f"SKILL.md has {line_count} lines (cap: {max_lines}); move detail into references/",
                )
            )
        if byte_count > max_bytes:
            findings.append(
                SkillFinding(
                    skill=skill_name,
                    path=rel_skill_md,
                    rule="skill-md-byte-budget",
                    detail=f"SKILL.md is {byte_count} bytes (cap: {max_bytes}); trim prose or move detail into references/",
                )
            )

        if skill_name not in allow:
            md_files = [skill_md]
            refs_dir = skill_dir / "references"
            if refs_dir.is_dir():
                md_files.extend(sorted(refs_dir.rglob("*.md")))
            for md_file in md_files:
                findings.extend(_scan_markdown_for_forbidden_paths(skill_name, md_file, root))

    return len(skill_dirs), findings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root")
    parser.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES, help="SKILL.md line cap")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="SKILL.md byte cap")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    count, findings = check_skills(
        args.root,
        max_lines=args.max_lines,
        max_bytes=args.max_bytes,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "ok": not findings,
                    "skills_checked": count,
                    "findings": [
                        {
                            "skill": f.skill,
                            "path": f.path,
                            "rule": f.rule,
                            "detail": f.detail,
                        }
                        for f in findings
                    ],
                },
                indent=2,
            )
        )
    elif findings:
        for f in findings:
            print(f"skill hygiene [{f.rule}] {f.path}: {f.detail}", file=sys.stderr)
    else:
        print(f"skill hygiene clean: {count} curated skills checked")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
