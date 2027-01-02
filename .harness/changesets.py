"""Changeset fragments: the pull request gate and the release that consumes them.

Usage:
    uv run python .harness/changesets.py check     # PR gate
    uv run python .harness/changesets.py release   # release workflow, on main

A fragment is `changes/<slug>.md`. Its first line is `<patch|minor|major>: <skill>, <skill>`
(the list may be empty); the rest is the changelog text.

`check` fails when a path shipped to plugin users differs from the merge base with origin/main and
the branch adds no fragment, or when a changed skill is named by none of the added fragments. New
skills start at `metadata.revision: "1"` and are not named; a pure package move changes no skill.

`release` raises `project.version` (pyproject.toml and uv.lock) by the largest level, raises
`metadata.revision` of every named skill by one, adds a CHANGELOG.md section and deletes the
fragments. Without fragments it changes nothing. It prints only the new version to stdout; the generators then
have to run.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
from lib import skill_metadata as sm, skill_paths
from lib.proc import NO_WINDOW

ROOT = HARNESS_DIR.parent
FRAGMENT_DIR = "changes"
LEVELS = ("patch", "minor", "major")
# What plugin users receive.
SHIPPED_PATHS = (
    "skills/",
    ".claude-plugin/",
    ".cursor-plugin/",
    ".codex-plugin/",
    ".agents/plugins/",
    "package.json",
)


@dataclass(frozen=True)
class Fragment:
    path: Path
    level: int  # index into LEVELS
    skills: tuple[str, ...]
    text: str


def read_fragment(path: Path) -> Fragment:
    header, _, body = path.read_text(encoding="utf-8").strip().partition("\n")
    level, colon, names = header.partition(":")
    if not colon or level.strip() not in LEVELS or not body.strip():
        raise ValueError(f"{FRAGMENT_DIR}/{path.name}: expected a first line "
                         f"\"<{'|'.join(LEVELS)}>: <skill>, ...\" and then the changelog text")
    skills = tuple(name.strip() for name in names.split(",") if name.strip())
    return Fragment(path, LEVELS.index(level.strip()), skills, body.strip())


def _packages() -> dict[str, Path]:
    """Worktree packages by skill name."""
    manifests = skill_paths.skill_manifests(skill_paths.skill_dirs(ROOT / "skills"))
    return {manifest.parent.name: manifest for manifest in manifests}


def _git(*arguments: str) -> list[str]:
    """Run git and split its `-z` output."""
    result = subprocess.run(["git", "-C", str(ROOT), *arguments], text=True,
                            encoding="utf-8", capture_output=True, creationflags=NO_WINDOW)
    if result.returncode:
        detail = result.stderr.strip() or f"git exited {result.returncode}"
        raise ValueError(f"git {' '.join(arguments)} failed ({detail}); "
                         "fetch origin main and retry")
    return [item for item in result.stdout.split("\0") if item]


def _member(path: str) -> tuple[str, str]:
    """A `skills/` path as (skill name, path inside the package)."""
    parts = path.split("/")[1:]
    if parts[0] in sm.CATEGORIES:
        parts = parts[1:]
    return (parts[0] if parts else ""), "/".join(parts[1:])


def check() -> str:
    """Require fragments for shipped changes; return what the success line says."""
    base = _git("merge-base", "HEAD", "origin/main")[0].strip()
    untracked = _git("ls-files", "--others", "--exclude-standard", "-z")
    entries = iter(_git("diff", "--name-status", "-z", "--find-renames", base))
    changed: list[str] = []
    added = list(untracked)
    skills: set[str] = set()
    for status in entries:
        paths = [next(entries) for _ in range(2 if status[0] in "RC" else 1)]
        changed += paths
        if status[0] in "ARC":
            added.append(paths[-1])
        # A file that only changed category stays the same member of the same skill.
        if not (status == "R100" and _member(paths[0]) == _member(paths[1])):
            skills.update(_member(p)[0] for p in paths if p.startswith("skills/"))
    skills.update(_member(p)[0] for p in untracked if p.startswith("skills/"))

    shipped = sorted(p for p in {*changed, *untracked} if p.startswith(SHIPPED_PATHS))
    fragments = [read_fragment(ROOT / p) for p in added
                 if p.startswith(f"{FRAGMENT_DIR}/") and p.endswith(".md")]
    base_skills = {_member(p)[0]
                   for p in _git("ls-tree", "-r", "-z", "--name-only", base, "--", "skills/")
                   if p.endswith("/SKILL.md")}
    packages = _packages()
    named = {name for fragment in fragments for name in fragment.skills}
    findings = [f"{FRAGMENT_DIR}/: {name!r} is not a skill this branch changes an earlier "
                "revision of" for name in sorted(named - (packages.keys() & base_skills))]
    if shipped and not fragments:
        findings.append(f"{FRAGMENT_DIR}/: shipped paths changed ({shipped[0]}) but the branch adds "
                        f"no changeset; add {FRAGMENT_DIR}/<slug>.md")
    for name in sorted(skills & packages.keys()):
        if name not in base_skills:
            revision = sm.read_skill(packages[name]).require_catalog()["revision"]
            if revision != "1":
                findings.append(f"{name}: new skill must start at metadata.revision \"1\", "
                                f"got \"{revision}\"")
        elif name not in named:
            findings.append(f"{FRAGMENT_DIR}/: skill {name!r} changed but no added changeset "
                            "names it")
    if findings:
        raise ValueError("\n".join(findings))
    return f"{len(fragments)} changeset(s) for {len(shipped)} shipped path(s)"


def _replace_once(path: Path, pattern: str, value: str) -> None:
    """Replace what follows group 1 of `pattern`, up to the closing quote."""
    text = path.read_bytes().decode("utf-8")
    text, count = re.subn(pattern, lambda m: m[1] + value + m[2], text, count=1, flags=re.M)
    if not count:
        raise ValueError(f"{path.name}: nothing matches {pattern!r}")
    path.write_bytes(text.encode("utf-8"))


def release(today: str) -> str | None:
    """Consume every fragment; return the new version, or None without fragments."""
    fragments = [read_fragment(p) for p in sorted((ROOT / FRAGMENT_DIR).glob("*.md"))]
    if not fragments:
        return None
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    parts = [int(part) for part in project["version"].split(".")]
    index = 2 - max(fragment.level for fragment in fragments)
    parts[index:] = [parts[index] + 1] + [0] * (2 - index)
    version = ".".join(map(str, parts))
    old = re.escape(project["version"])
    _replace_once(ROOT / "pyproject.toml", rf'^(version = "){old}(")', version)
    _replace_once(ROOT / "uv.lock",
                  rf'^(name = "{re.escape(project["name"])}"\r?\nversion = "){old}(")', version)
    packages = _packages()
    # A name without a package was removed or renamed after its fragment landed.
    for name in sorted({n for f in fragments for n in f.skills} & packages.keys()):
        revision = int(sm.read_skill(packages[name]).require_catalog()["revision"])
        _replace_once(packages[name], r'^(  revision: ")\d+(")', str(revision + 1))
    entries = "".join("- " + f.text.replace("\n", "\n  ") + "\n" for f in fragments)
    changelog = ROOT / "CHANGELOG.md"
    head, mark, rest = changelog.read_bytes().decode("utf-8").partition("\n## ")
    changelog.write_bytes(
        f"{head}\n## {version} - {today}\n\n{entries}{mark}{rest}".encode("utf-8"))
    for fragment in fragments:
        fragment.path.unlink()
    return version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "release"))
    command = parser.parse_args(argv).command
    try:
        if command == "check":
            print(f"changesets: {check()} OK")
        elif version := release(datetime.now(UTC).date().isoformat()):
            print(version)
        else:
            print("changesets: nothing to release", file=sys.stderr)
    except (OSError, ValueError) as error:
        print(f"changesets: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
