"""Programmatic skill-repo hygiene guard for curated skills/.

Checks every curated skill package under `skills/`:
  1. No hardcoded forbidden repo-internal scratch/temp/worktree paths
     (`.tmp-artifacts/`, `.scratch/`, `.claude/worktrees/`) in `SKILL.md` or
     `references/*.md`.
  2. `SKILL.md` line and byte budgets (default caps: 180 lines, 16,384 bytes) so
     curated skills stay concise and never drift into unbounded prose bloat.
  3. Total visible `skills/` Turn-1 frontmatter (`name` + `description`) byte
     budget (default cap: 12,000 UTF-8 bytes) so ambient prompt overhead stays
     bounded.

Usage:
    uv run python .harness/checks/check_skill_hygiene.py
    uv run python .harness/checks/check_skill_hygiene.py --root <path> --max-lines 180 --max-bytes 16384

Exit codes: 0 clean, 1 hygiene violation(s), 2 CLI/IO error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib import skill_paths  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
DEFAULT_MAX_LINES = 180
DEFAULT_MAX_BYTES = 16384
DEFAULT_MAX_VISIBLE_FRONTMATTER_BYTES = 12000

# Forbidden repo-internal scratch/temp/worktree patterns in curated skill docs.
FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "repo-internal-tmp-artifacts",
        re.compile(r"(?:\./|<repo-root>/|`)?\.tmp-artifacts(?:/|`|\b)"),
    ),
    ("repo-internal-scratch", re.compile(r"(?:\./|<repo-root>/)\.scratch(?:/|\b)")),
    (
        "repo-internal-claude-worktrees",
        re.compile(r"(?:\./|<repo-root>/)?\.claude/worktrees(?:/|\b)"),
    ),
)


@dataclass(frozen=True)
class SkillFinding:
    skill: str
    path: str
    rule: str
    detail: str


def _scan_markdown_for_forbidden_paths(
    skill_name: str,
    rel: str,
    lines: list[str],
) -> list[SkillFinding]:
    findings: list[SkillFinding] = []
    for lineno, line in enumerate(lines, start=1):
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
                            "resolve via .harness/shared/workspace_paths.py (scratch_root / artifacts_dir / worktree_root)"
                        ),
                    )
                )
    return findings


def _inspect(
    ctx: CheckContext,
    *,
    max_lines: int = DEFAULT_MAX_LINES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_visible_frontmatter_bytes: int = DEFAULT_MAX_VISIBLE_FRONTMATTER_BYTES,
) -> tuple[int, int, int, list[SkillFinding]]:
    findings: list[SkillFinding] = []
    count = visible_count = visible_bytes = 0

    for skill_md in skill_paths.skill_manifests(ctx.skill_dirs()):
        count += 1
        skill_dir = skill_md.parent
        skill_name = skill_dir.name
        parsed = ctx.get_frontmatter(skill_md)
        lines = parsed.text.splitlines()
        line_count = len(lines)
        byte_count = len(parsed.raw_bytes)
        rel_skill_md = skill_md.relative_to(ctx.root).as_posix()
        if parsed.error is not None:
            findings.append(
                SkillFinding(
                    skill_name, rel_skill_md, "skill-md-frontmatter", parsed.error
                )
            )
        elif not parsed.hidden:
            visible_count += 1
            for key in ("name", "description"):
                value = parsed.data.get(key)
                if isinstance(value, str):
                    visible_bytes += len(value.encode("utf-8"))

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

        findings.extend(
            _scan_markdown_for_forbidden_paths(skill_name, rel_skill_md, lines)
        )
        refs_dir = skill_dir / "references"
        for md_file in sorted(refs_dir.rglob("*.md")):
            findings.extend(
                _scan_markdown_for_forbidden_paths(
                    skill_name,
                    md_file.relative_to(ctx.root).as_posix(),
                    md_file.read_text(encoding="utf-8", errors="replace").splitlines(),
                )
            )

    if visible_bytes > max_visible_frontmatter_bytes:
        findings.append(
            SkillFinding(
                skill="<catalog>",
                path="skills/",
                rule="visible-skills-frontmatter-budget",
                detail=(
                    f"visible skills ({visible_count}) frontmatter name+description is "
                    f"{visible_bytes} bytes (cap: {max_visible_frontmatter_bytes}); "
                    "hide low-frequency skills or trim descriptions"
                ),
            )
        )

    return count, visible_count, visible_bytes, findings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root")
    parser.add_argument(
        "--max-lines", type=int, default=DEFAULT_MAX_LINES, help="SKILL.md line cap"
    )
    parser.add_argument(
        "--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="SKILL.md byte cap"
    )
    parser.add_argument(
        "--max-visible-frontmatter-bytes",
        type=int,
        default=DEFAULT_MAX_VISIBLE_FRONTMATTER_BYTES,
        help="Total visible skills/ frontmatter name+description UTF-8 byte cap",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    count, visible_count, visible_bytes, findings = _inspect(
        CheckContext(args.root),
        max_lines=args.max_lines,
        max_bytes=args.max_bytes,
        max_visible_frontmatter_bytes=args.max_visible_frontmatter_bytes,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "ok": not findings,
                    "skills_checked": count,
                    "visible_skills_count": visible_count,
                    "visible_frontmatter_bytes": visible_bytes,
                    "max_visible_frontmatter_bytes": args.max_visible_frontmatter_bytes,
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
        print(
            f"skill hygiene clean: {count} curated skills checked "
            f"(visible frontmatter: {visible_bytes}/{args.max_visible_frontmatter_bytes} bytes "
            f"across {visible_count} visible skills)"
        )
    return 1 if findings else 0


def run(ctx: CheckContext) -> CheckResult:
    count, visible_count, visible_bytes, findings = _inspect(ctx)
    if findings:
        lines = tuple(
            f"skill hygiene [{f.rule}] {f.path}: {f.detail}" for f in findings
        )
        return CheckResult(
            "FAIL",
            f"skill hygiene: {len(findings)} violation(s) "
            f"(visible frontmatter: {visible_bytes}/{DEFAULT_MAX_VISIBLE_FRONTMATTER_BYTES} bytes)",
            lines,
        )
    return CheckResult(
        "PASS",
        f"skill hygiene clean: {count} curated skills checked "
        f"(visible frontmatter: {visible_bytes}/{DEFAULT_MAX_VISIBLE_FRONTMATTER_BYTES} bytes "
        f"across {visible_count} visible skills)",
    )


if __name__ == "__main__":
    sys.exit(main())
