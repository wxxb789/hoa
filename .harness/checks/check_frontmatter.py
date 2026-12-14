"""Check every custom skill's SKILL.md frontmatter.

One implementation of the rule CI used to inline: the file starts with YAML
frontmatter, `name` is a non-empty string equal to the skill directory, and
`description` is a non-empty string. Catalog fields (areas, targets, version,
optional summaries) go through the shared parser, so this command and the
index generator agree on what a valid skill is.

Layout: every curated skill lives at `skills/<category>/<name>/SKILL.md`; the
category allowlist is exact, category and package directories must be real
directories, every package candidate needs a regular `SKILL.md`, names must be
unique across categories, and a misplaced `SKILL.md` (root, flat, or deeper)
is an error even when valid packages exist.

Visibility: `disable-model-invocation` (kebab-case only) must be a YAML boolean,
and it must agree with `agents/openai.yaml` `policy.allow_implicit_invocation`:
a hidden skill ships that key as `false`, and a `false` key needs the flag.
A model-visible description over 350 characters is an error: every host lists visible
descriptions in one shared, size-limited catalog. A hidden skill is not listed, so only
the 1024-character agentskills spec cap applies to it.

Usage:
    uv run python .harness/checks/check_frontmatter.py

Exit codes: 0 every skill is valid, 1 at least one finding.
"""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

import yaml

# Keep the check read-only, including helper import caches.
sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import generate_index as gi
import skill_paths
from lib.result import CheckContext, CheckResult, ParsedFrontmatter

ROOT = HARNESS_DIR.parent
SKILLS = ROOT / "skills"
CATEGORIES = ("engineering", "productivity", "research-writing", "skill-authoring")
HIDDEN = "disable-model-invocation"
DESCRIPTION_MAX = 1024
VISIBLE_DESCRIPTION_MAX = 350


def _frontmatter(text: str) -> str:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise ValueError("missing frontmatter opening ---")
    end = 0
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip("\r\n") == "---":
            end = index
            break
    if not end:
        raise ValueError("missing frontmatter closing ---")
    return "".join(lines[1:end])


def _visibility(skill_md: Path, data: dict) -> list[str]:
    findings = []
    for key in data:
        if (isinstance(key, str) and key != HIDDEN
                and re.sub(r"[-_]", "", key).lower() == HIDDEN.replace("-", "")):
            findings.append(f"{skill_md}: {key!r} is misspelled; hosts read only "
                            f"{HIDDEN!r} (DSH drops the skill)")
    hidden = data.get(HIDDEN)
    if HIDDEN in data and not isinstance(hidden, bool):
        findings.append(f"{skill_md}: {HIDDEN} must be a YAML boolean, got {hidden!r}")
    path = skill_md.parent / "agents" / "openai.yaml"
    implicit = None
    if path.is_file():
        try:
            openai = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            return findings + [f"{path}: invalid YAML ({error})"]
        policy = openai.get("policy") if isinstance(openai, dict) else None
        implicit = policy.get("allow_implicit_invocation") if isinstance(policy, dict) else None
        if implicit is not None and not isinstance(implicit, bool):
            return findings + [f"{path}: policy.allow_implicit_invocation must be a boolean, "
                               f"got {implicit!r}"]
    if hidden is True and implicit is not False:
        findings.append(f"{skill_md}: {HIDDEN}: true needs agents/openai.yaml with "
                        f"policy.allow_implicit_invocation: false (Codex ignores the flag)")
    elif implicit is False and hidden is not True:
        findings.append(f"{skill_md}: agents/openai.yaml sets "
                        f"policy.allow_implicit_invocation: false; add {HIDDEN}: true")
    return findings


def check_skill(
    skill_md: Path, *, parsed: ParsedFrontmatter | None = None
) -> list[str]:
    name = skill_md.parent.name
    if parsed is not None:
        if parsed.frontmatter_error is not None:
            return [f"{skill_md}: {parsed.frontmatter_error}"]
        if parsed.yaml_error is not None:
            return [f"{skill_md}: invalid YAML frontmatter ({parsed.yaml_error})"]
        data = parsed.data
    else:
        try:
            text = skill_md.read_text(encoding="utf-8")
        except OSError as error:
            return [f"{skill_md}: cannot read ({error})"]
        try:
            frontmatter = _frontmatter(text)
        except ValueError as error:
            return [f"{skill_md}: {error}"]
        try:
            data = yaml.safe_load(frontmatter)
        except yaml.YAMLError as error:
            return [f"{skill_md}: invalid YAML frontmatter ({error})"]
    if not isinstance(data, dict):
        return [f"{skill_md}: frontmatter must be a YAML mapping"]
    findings = []
    for key in ("name", "description"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            findings.append(f"{skill_md}: {key} must be a non-empty string")
    if isinstance(data.get("name"), str) and data["name"].strip() != name:
        findings.append(f"{skill_md}: name {data['name']!r} does not match directory {name!r}")
    description = data.get("description")
    cap = DESCRIPTION_MAX if data.get(HIDDEN) is True else VISIBLE_DESCRIPTION_MAX
    if isinstance(description, str) and len(description) > cap:
        kind = "hidden" if cap == DESCRIPTION_MAX else "model-visible"
        findings.append(f"{skill_md}: description is {len(description)} characters; "
                        f"cap for a {kind} skill is {cap}")
    findings.extend(_visibility(skill_md, data))
    try:
        gi.parse_skill_metadata(
            skill_md,
            text=parsed.text if parsed is not None else None,
        )
    except ValueError as error:
        findings.append(str(error))
    return findings


def _alias(path: Path) -> bool:
    """A symlink or NTFS junction that a discovery client may follow."""
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction is not None and is_junction())


def layout_findings(
    skills_root: Path | None = None, *, packages: list[Path] | None = None
) -> tuple[list[str], list[Path]]:
    """Curated-layout diagnostics plus the package directories to inspect."""
    root = SKILLS if skills_root is None else skills_root
    findings: list[str] = []
    if not root.is_dir():
        return [f"{root}: missing skills directory"], []
    if _alias(root):
        return [f"{root}: skills directory must be a real directory, not a symlink"], []
    for entry in sorted(root.iterdir()):
        if _alias(entry):
            if entry.name in CATEGORIES:
                findings.append(f"{entry}: category directory must be a real directory, "
                                f"not a symlink")
            else:
                findings.append(f"{entry}: unknown skill category; "
                                f"expected one of {', '.join(CATEGORIES)}")
            continue
        if not entry.is_dir():
            continue
        if entry.name not in CATEGORIES:
            findings.append(f"{entry}: unknown skill category; "
                            f"expected one of {', '.join(CATEGORIES)}")
            continue
        for package in sorted(entry.iterdir()):
            if _alias(package):
                findings.append(f"{package}: skill package must be a real directory, "
                                f"not a symlink")
    hermes = skill_paths.hermes_root(root)
    if hermes.exists():
        if _alias(hermes):
            findings.append(f"{hermes}: hermes-skills directory must be a real directory, not a symlink")
        elif hermes.is_dir():
            for package in sorted(hermes.iterdir()):
                if package.name.startswith("."):
                    continue
                if _alias(package):
                    findings.append(f"{package}: skill package must be a real directory, not a symlink")
            for skill_md in sorted(hermes.rglob("SKILL.md")):
                parts = skill_md.relative_to(hermes).parts
                if len(parts) == 2:
                    continue
                findings.append(f"{skill_md}: misplaced SKILL.md; a Hermes skill lives at "
                                f"hermes-skills/<name>/SKILL.md")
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
        if len(parts) == 3 and parts[0] in CATEGORIES:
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


def check_dead_references(
    repo_root: Path,
    packages: list[Path],
    *,
    descriptions: dict[Path, str] | None = None,
) -> list[str]:
    """Reject retired or excluded skill names in curated descriptions and retired_skills.toml."""
    active_curated = {pkg.name for pkg in packages}
    dead_exact, dead_hyphenated, retired_replacements = _dead_skill_sets(
        repo_root, active_curated
    )
    findings: list[str] = []
    if dead_hyphenated:
        pattern = re.compile(
            r"(?<![A-Za-z0-9_-])("
            + "|".join(re.escape(name) for name in sorted(dead_hyphenated, key=len, reverse=True))
            + r")(?![A-Za-z0-9_-])"
        )
        for package in packages:
            skill_md = package / "SKILL.md"
            if descriptions is not None and skill_md in descriptions:
                desc = descriptions[skill_md]
            else:
                if not skill_md.is_file() or _alias(skill_md):
                    continue
                try:
                    fm = _frontmatter(skill_md.read_text(encoding="utf-8"))
                    data = yaml.safe_load(fm)
                except (OSError, ValueError, yaml.YAMLError):
                    continue
                desc = data.get("description") if isinstance(data, dict) else None
            if not isinstance(desc, str) or not desc:
                continue
            hits = sorted(set(pattern.findall(desc)))
            for hit in hits:
                findings.append(
                    f"{skill_md}: description references retired or excluded skill {hit!r}"
                )
    retired_path = repo_root / ".harness" / "retired_skills.toml"
    for rname, replacement in sorted(retired_replacements.items()):
        if replacement in dead_exact:
            findings.append(
                f"{retired_path}: [retired.{rname}] replacement {replacement!r} "
                f"points to a retired or excluded skill"
            )
    return findings


def run(ctx: CheckContext) -> CheckResult:
    skills_root = ctx.root / "skills"
    if not skills_root.is_dir():
        return CheckResult("FAIL", f"check_frontmatter: no skills directory at {skills_root}")
    findings, packages = layout_findings(skills_root, packages=list(ctx.skill_dirs()))
    skills = 0
    descriptions: dict[Path, str] = {}
    for package in packages:
        skill_md = package / "SKILL.md"
        if _alias(skill_md):
            findings.append(f"{skill_md}: must be a regular file")
            continue
        if not skill_md.is_file():
            findings.append(f"{skill_md}: missing")
            continue
        skills += 1
        parsed = ctx.get_frontmatter(skill_md)
        findings.extend(check_skill(skill_md, parsed=parsed))
        if isinstance(parsed.data, dict) and isinstance(parsed.data.get("description"), str):
            descriptions[skill_md] = parsed.data["description"]
    findings.extend(check_dead_references(ctx.root, packages, descriptions=descriptions))
    if findings:
        return CheckResult(
            "FAIL",
            f"check_frontmatter: {len(findings)} finding(s)",
            tuple(findings),
        )
    return CheckResult("PASS", f"check_frontmatter: {skills} skills OK")

def main(argv=None) -> int:
    if not SKILLS.is_dir():
        print(f"check_frontmatter: no skills directory at {SKILLS}", file=sys.stderr)
        return 1
    findings, packages = layout_findings()
    skills = 0
    for package in packages:
        skill_md = package / "SKILL.md"
        if _alias(skill_md):
            findings.append(f"{skill_md}: must be a regular file")
            continue
        if not skill_md.is_file():
            findings.append(f"{skill_md}: missing")
            continue
        skills += 1
        findings.extend(check_skill(skill_md))
    findings.extend(check_dead_references(SKILLS.parent, packages))
    for finding in findings:
        print(finding)
    if findings:
        print(f"check_frontmatter: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print(f"check_frontmatter: {skills} skills OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
