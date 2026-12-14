"""Programmatic skill-repo hygiene guard for curated skills/ and hermes-skills/.

Checks every curated skill package under `skills/` and `hermes-skills/`:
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
from typing import Any

import yaml

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.result import CheckContext, CheckResult, ParsedFrontmatter  # noqa: E402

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


def _parse_frontmatter_mapping(text: str) -> dict[str, Any]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return {}
    end = 0
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip("\r\n") == "---":
            end = index
            break
    if not end:
        return {}
    try:
        parsed = yaml.safe_load("".join(lines[1:end]))
    except yaml.YAMLError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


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
                            "resolve via .harness/shared/workspace_paths.py (scratch_root / artifacts_dir / worktree_root)"
                        ),
                    )
                )
    return findings


def measure_visible_frontmatter(
    root: Path,
    *,
    skill_dirs: list[Path] | None = None,
    parsed_cache: dict[Path, ParsedFrontmatter] | None = None,
) -> tuple[int, int]:
    """Return ``(visible_skill_count, total_name_and_description_utf8_bytes)`` across ``skills/``."""
    discovered = _discover_skill_dirs(root) if skill_dirs is None else skill_dirs
    visible_count = 0
    total_bytes = 0
    for skill_dir in discovered:
        try:
            rel_parts = skill_dir.relative_to(root).parts
        except ValueError:
            continue
        if not rel_parts or rel_parts[0] != "skills":
            continue
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        cached = parsed_cache.get(skill_md) if parsed_cache is not None else None
        if cached is not None and isinstance(cached.data, dict):
            fm = cached.data
        else:
            raw_text = (
                cached.text
                if cached is not None
                else skill_md.read_text(encoding="utf-8", errors="replace")
            )
            fm = _parse_frontmatter_mapping(raw_text)
        if fm.get("disable-model-invocation") is True:
            continue
        visible_count += 1
        name_val = str(fm.get("name") or "")
        desc_val = str(fm.get("description") or "")
        total_bytes += len(name_val.encode("utf-8")) + len(desc_val.encode("utf-8"))
    return visible_count, total_bytes


def check_skills(
    root: Path,
    *,
    max_lines: int = DEFAULT_MAX_LINES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_visible_frontmatter_bytes: int = DEFAULT_MAX_VISIBLE_FRONTMATTER_BYTES,
    skill_dirs: list[Path] | None = None,
    parsed_cache: dict[Path, ParsedFrontmatter] | None = None,
) -> tuple[int, list[SkillFinding]]:
    """Scan all curated skills under root; return (skill_count, findings)."""
    discovered = _discover_skill_dirs(root) if skill_dirs is None else skill_dirs
    findings: list[SkillFinding] = []

    for skill_dir in discovered:
        skill_name = skill_dir.name
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            continue
        cached = parsed_cache.get(skill_md) if parsed_cache is not None else None
        if cached is not None:
            raw = cached.raw_bytes
            text = cached.text
        else:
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

        md_files = [skill_md]
        refs_dir = skill_dir / "references"
        if refs_dir.is_dir():
            md_files.extend(sorted(refs_dir.rglob("*.md")))
        for md_file in md_files:
            findings.extend(
                _scan_markdown_for_forbidden_paths(skill_name, md_file, root)
            )

    visible_count, visible_bytes = measure_visible_frontmatter(
        root, skill_dirs=discovered, parsed_cache=parsed_cache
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

    return len(discovered), findings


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
    discovered = _discover_skill_dirs(args.root)
    count, findings = check_skills(
        args.root,
        max_lines=args.max_lines,
        max_bytes=args.max_bytes,
        max_visible_frontmatter_bytes=args.max_visible_frontmatter_bytes,
        skill_dirs=discovered,
    )
    visible_count, visible_bytes = measure_visible_frontmatter(
        args.root, skill_dirs=discovered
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
    curated = [d for d in ctx.skill_dirs() if (d / "SKILL.md").is_file()]
    parsed = ctx.parsed_frontmatter()
    count, findings = check_skills(
        ctx.root,
        skill_dirs=curated,
        parsed_cache=parsed,
    )
    visible_count, visible_bytes = measure_visible_frontmatter(
        ctx.root, skill_dirs=curated, parsed_cache=parsed
    )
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
