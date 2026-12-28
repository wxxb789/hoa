"""Check every custom skill's SKILL.md frontmatter.

One implementation of the rule CI used to inline: the file starts with YAML
frontmatter, `name` is a non-empty string equal to the skill directory, and
`description` is a non-empty string. Catalog fields (areas, targets, revision,
optional summaries) go through the shared parser, so this command and the
index generator agree on what a valid skill is.

Layout: every curated skill lives at `skills/<category>/<name>/SKILL.md`; the
category allowlist is exact, category and package directories must be real
directories, every package candidate needs a regular `SKILL.md`, names must be
unique across categories, and a misplaced `SKILL.md` (root, flat, or deeper)
is an error even when valid packages exist.

Visibility: `disable-model-invocation` (kebab-case only) must be a YAML boolean,
and it must agree with `agents/openai.yaml` `policy.allow_implicit_invocation`:
a hidden skill ships that key as `false`, and a `false` key needs the flag. The
flag is the only extension to the Agent Skills top-level frontmatter key set.
A model-visible description over 350 characters is an error: every host lists visible
descriptions in one shared, size-limited catalog. A hidden skill is not listed, so only
the 1024-character agentskills spec cap applies to it.

Usage:
    uv run python .harness/checks/check_frontmatter.py [--root <repo>]

Exit codes: 0 every skill is valid, 1 at least one finding.
"""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

import yaml

# Keep the check read-only, including helper import caches.
sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
from lib import skill_metadata as sm, skill_paths
from lib.result import CheckContext, CheckResult

ROOT = HARNESS_DIR.parent


def check_skill(
    skill_md: Path, *, parsed: sm.ParsedSkill | None = None
) -> list[str]:
    return (parsed if parsed is not None else sm.read_skill(skill_md)).findings()


def layout_findings(
    root: Path, *, packages: list[Path] | None = None
) -> tuple[list[str], list[Path]]:
    """Curated-layout diagnostics plus the package directories to inspect."""
    findings: list[str] = []
    if not root.is_dir():
        return [f"{root}: missing skills directory"], []
    if skill_paths.is_alias(root):
        return [f"{root}: skills directory must be a real directory, not a symlink"], []
    for entry in sorted(root.iterdir()):
        if skill_paths.is_alias(entry):
            if entry.name in sm.CATEGORIES:
                findings.append(f"{entry}: category directory must be a real directory, "
                                f"not a symlink")
            else:
                findings.append(f"{entry}: unknown skill category; "
                                f"expected one of {', '.join(sm.CATEGORIES)}")
            continue
        if not entry.is_dir():
            continue
        if entry.name not in sm.CATEGORIES:
            findings.append(f"{entry}: unknown skill category; "
                            f"expected one of {', '.join(sm.CATEGORIES)}")
            continue
        for package in sorted(entry.iterdir()):
            if skill_paths.is_alias(package):
                findings.append(f"{package}: skill package must be a real directory, "
                                f"not a symlink")
    if packages is None:
        packages = skill_paths.skill_dirs(root)
    if not packages:
        findings.append(f"{root}: no skill packages found")
    names: dict[str, list[Path]] = {}
    for package in packages:
        names.setdefault(package.name, []).append(package)
    for name in sorted(names):
        if len(names[name]) > 1:
            paths = ", ".join(path.as_posix() for path in names[name])
            findings.append(f"duplicate skill directory name {name!r}: {paths}")
    for skill_md in sorted(root.rglob("SKILL.md")):
        parts = skill_md.relative_to(root).parts
        if len(parts) == 3 and parts[0] in sm.CATEGORIES:
            continue
        findings.append(f"{skill_md}: misplaced SKILL.md; a skill lives at "
                        f"skills/<category>/<name>/SKILL.md")
    return findings, packages


def _dead_skill_sets(repo_root: Path, active_curated: set[str]) -> tuple[set[str], set[str], dict[str, str]]:
    """Return (dead_exact, dead_hyphenated, retired_replacements) from repo registries."""
    retired_path = repo_root / ".harness" / "retired_skills.toml"
    retired_names: set[str] = set()
    retired_replacements: dict[str, str] = {}
    if retired_path.is_file():
        data = tomllib.loads(retired_path.read_text(encoding="utf-8")).get("retired", {})
        if isinstance(data, dict):
            for name, entry in data.items():
                retired_names.add(str(name))
                if isinstance(entry, dict) and isinstance(entry.get("replacement"), str):
                    retired_replacements[str(name)] = entry["replacement"].strip()

    ext_path = repo_root / "catalog" / "external-skills.yaml"
    included: set[str] = set()
    excluded: set[str] = set()
    if ext_path.is_file():
        ext_data = yaml.safe_load(ext_path.read_text(encoding="utf-8")) or {}
        sources = ext_data.get("sources") if isinstance(ext_data, dict) else {}
        if isinstance(sources, dict):
            for spec in sources.values():
                if not isinstance(spec, dict):
                    continue
                included.update(Path(k).name for k in (spec.get("include") or {}))
                excluded.update(Path(k).name for k in (spec.get("exclude") or {}))

    active = active_curated | included
    dead_exact = (retired_names | excluded) - active
    dead_hyphenated = {name for name in dead_exact if "-" in name}
    return dead_exact, dead_hyphenated, retired_replacements


def _dead_references(ctx: CheckContext, packages: list[Path]) -> list[str]:
    """Reject retired or excluded skill names in curated descriptions and retired_skills.toml."""
    active_curated = {pkg.name for pkg in packages}
    dead_exact, dead_hyphenated, retired_replacements = _dead_skill_sets(
        ctx.root, active_curated
    )
    findings: list[str] = []
    if dead_hyphenated:
        pattern = re.compile(
            r"(?<![A-Za-z0-9_-])("
            + "|".join(re.escape(name) for name in sorted(dead_hyphenated, key=len, reverse=True))
            + r")(?![A-Za-z0-9_-])"
        )
        for skill_md in skill_paths.skill_manifests(packages):
            if skill_paths.is_alias(skill_md):
                continue
            desc = ctx.get_frontmatter(skill_md).data.get("description")
            if not isinstance(desc, str) or not desc:
                continue
            hits = sorted(set(pattern.findall(desc)))
            for hit in hits:
                findings.append(
                    f"{skill_md}: description references retired or excluded skill {hit!r}"
                )
    retired_path = ctx.root / ".harness" / "retired_skills.toml"
    for rname, replacement in sorted(retired_replacements.items()):
        if replacement in dead_exact:
            findings.append(
                f"{retired_path}: [retired.{rname}] replacement {replacement!r} "
                f"points to a retired or excluded skill"
            )
    return findings


def run(ctx: CheckContext) -> CheckResult:
    skills_root = ctx.skills_root
    if not skills_root.is_dir():
        return CheckResult("FAIL", f"check_frontmatter: no skills directory at {skills_root}")
    findings, packages = layout_findings(skills_root, packages=list(ctx.skill_dirs()))
    skills = 0
    for package in packages:
        skill_md = package / "SKILL.md"
        if skill_paths.is_alias(skill_md):
            findings.append(f"{skill_md}: must be a regular file")
            continue
        if not skill_md.is_file():
            findings.append(f"{skill_md}: missing")
            continue
        skills += 1
        findings.extend(ctx.get_frontmatter(skill_md).findings())
    findings.extend(_dead_references(ctx, packages))
    if findings:
        return CheckResult(
            "FAIL",
            f"check_frontmatter: {len(findings)} finding(s)",
            tuple(findings),
        )
    return CheckResult("PASS", f"check_frontmatter: {skills} skills OK")

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT,
                        help="repository root (defaults to parent of .harness/)")
    result = run(CheckContext(parser.parse_args(argv).root))
    for finding in result.lines:
        print(finding)
    if result.status == "FAIL":
        print(result.detail, file=sys.stderr)
        return 1
    print(result.detail)
    return 0


if __name__ == "__main__":
    sys.exit(main())
