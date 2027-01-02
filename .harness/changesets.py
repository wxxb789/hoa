"""Changeset fragments: the pull request gate and the release that consumes them.

Usage:
    uv run python .harness/changesets.py check     # PR gate
    uv run python .harness/changesets.py release   # release workflow, for a release branch

A fragment is `changes/<slug>.md`, directly in that folder. Its first line is `<patch|minor|major>: <skill>, <skill>`
(the list may be empty); the rest is the changelog text.

`check` fails when a path shipped to plugin users differs from the merge base with origin/main and
the branch adds no fragment, or when a changed skill is named by none of the added fragments. New
skills start at `metadata.revision: "1"` and are not named; a pure package move changes no skill.
It also fails when the branch edits or deletes a pending fragment, adds one whose name origin/main
has already released, or changes `project.version` or an existing skill's revision. A diff that
only releases passes: every pending fragment deleted, CHANGELOG.md, and version numbers
(`project.version` among them).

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
BASE_REF = "origin/main"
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


def _is_fragment(path: str) -> bool:
    """Whether `release` would consume this repository path."""
    folder, _, name = path.rpartition("/")
    return folder == FRAGMENT_DIR and name.endswith(".md")


def _versions(pyproject: str, lock: str) -> dict[str, str | None]:
    """The project version by the place that records it."""
    project = tomllib.loads(pyproject)["project"]
    locked = next((package.get("version") for package in tomllib.loads(lock).get("package", [])
                   if package["name"] == project["name"]), None)
    return {"pyproject.toml: project.version": project["version"],
            f"uv.lock: the {project['name']} version": locked}


def _blob(revision: str, path: str) -> str:
    return "".join(_git("show", f"{revision}:{path}"))


def _version_findings(base: str) -> list[str]:
    """Findings for a project version that differs from the base."""
    old = _versions(_blob(base, "pyproject.toml"), _blob(base, "uv.lock"))
    new = _versions((ROOT / "pyproject.toml").read_text(encoding="utf-8"),
                    (ROOT / "uv.lock").read_text(encoding="utf-8"))
    return [f"{place} changed from {before} to {new.get(place)}; only a release changes it"
            for place, before in old.items() if new.get(place) != before]


def _mask_versions(text: str) -> str:
    return re.sub(r"""^(\s*"?(?:version|revision|__version__)"?\s*[:=]\s*["']?)[\d.]+""",
                  r"\1N", text, flags=re.M)


def _is_release(base: str, changes: list[tuple[str, list[str]]], pending: set[str]) -> bool:
    """Whether the diff is what `release` and the generators write, and nothing else."""
    deleted = {paths[0] for status, paths in changes if status == "D"}
    modified = {paths[0] for status, paths in changes if status == "M"}
    if not (pending and pending <= deleted and {"CHANGELOG.md", "pyproject.toml"} <= modified):
        return False
    return all(
        (status == "D" and paths[0] in pending)
        or (status == "M" and (paths[0] == "CHANGELOG.md" or _mask_versions(_blob(base, paths[0]))
            == _mask_versions((ROOT / paths[0]).read_text(encoding="utf-8"))))
        for status, paths in changes)


def check() -> str:
    """Require fragments for shipped changes; return what the success line says."""
    base = _git("merge-base", "HEAD", BASE_REF)[0].strip()
    untracked = _git("ls-files", "--others", "--exclude-standard", "-z")
    entries = iter(_git("diff", "--name-status", "-z", "--find-renames", base))
    changed: list[str] = []
    changes: list[tuple[str, list[str]]] = []
    added = list(untracked)
    skills: set[str] = set()
    for status in entries:
        paths = [next(entries) for _ in range(2 if status[0] in "RC" else 1)]
        changed += paths
        changes.append((status, paths))
        if status[0] in "ARC":
            added.append(paths[-1])
        # A file that only changed category stays the same member of the same skill.
        if not (status == "R100" and all(p.startswith("skills/") for p in paths)
                and _member(paths[0]) == _member(paths[1])):
            skills.update(_member(p)[0] for p in paths if p.startswith("skills/"))
    skills.update(_member(p)[0] for p in untracked if p.startswith("skills/"))
    pending = set(filter(_is_fragment, _git("ls-tree", "-r", "-z", "--name-only", base, "--",
                                            f"{FRAGMENT_DIR}/")))
    if not untracked and _is_release(base, changes, pending):
        return f"release of {len(pending)} changeset(s)"

    shipped = sorted(p for p in {*changed, *untracked} if p.startswith(SHIPPED_PATHS))
    fragments = [read_fragment(ROOT / p) for p in added if _is_fragment(p)]
    base_skills = {_member(p)[0]: p
                   for p in _git("ls-tree", "-r", "-z", "--name-only", base, "--", "skills/")
                   if p.endswith("/SKILL.md")}
    packages = _packages()
    named = {name for fragment in fragments for name in fragment.skills}
    findings = [f"{FRAGMENT_DIR}/: {name!r} is not a skill this branch changes an earlier "
                "revision of" for name in sorted(named - (packages.keys() & base_skills.keys()))]
    findings += _version_findings(base)
    findings += [f"{p}: fragments must sit directly in {FRAGMENT_DIR}/"
                 for p in added if p.startswith(f"{FRAGMENT_DIR}/") and p.count("/") > 1]
    findings += [f"{p}: this pending changeset belongs to an earlier change; restore it and add "
                 "your own" for p in sorted(pending & set(changed))]
    findings += [f"{p}: already released ({BASE_REF} deleted it); drop it, or use a new name for "
                 "a new change" for p in added if _is_fragment(p)
                 and _git("log", BASE_REF, "--diff-filter=D", "--format=%H", "--", p)]
    if shipped and not fragments:
        findings.append(f"{FRAGMENT_DIR}/: shipped paths changed ({shipped[0]}) but the branch adds "
                        f"no changeset; add {FRAGMENT_DIR}/<slug>.md")
    for name in sorted(skills & packages.keys()):
        revision = sm.read_skill(packages[name]).require_catalog()["revision"]
        if name not in base_skills:
            if revision != "1":
                findings.append(f"{name}: new skill must start at metadata.revision \"1\", "
                                f"got \"{revision}\"")
            continue
        path = base_skills[name]
        before = sm.historical_revision(_blob(base, path), Path(path))
        if int(revision) != before:
            findings.append(f"{name}: metadata.revision changed from {before} to {revision}; "
                            "only a release changes it")
        if name not in named:
            findings.append(f"{FRAGMENT_DIR}/: skill {name!r} changed but no added changeset "
                            "names it")
    if findings:
        raise ValueError("\n".join(findings))
    return f"{len(fragments)} changeset(s) for {len(shipped)} shipped path(s)"


def _replace_once(path: Path, pattern: str, value: str) -> None:
    """Replace what follows group 1 of `pattern`, up to its lookahead."""
    text = path.read_bytes().decode("utf-8")
    text, count = re.subn(pattern, lambda m: m[1] + value, text, count=1, flags=re.M)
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
    _replace_once(ROOT / "pyproject.toml", rf'^(version = "){old}(?=")', version)
    _replace_once(ROOT / "uv.lock",
                  rf'^(name = "{re.escape(project["name"])}"\r?\nversion = "){old}(?=")', version)
    packages = _packages()
    # A name without a package was removed or renamed after its fragment landed.
    for name in sorted({n for f in fragments for n in f.skills} & packages.keys()):
        revision = int(sm.read_skill(packages[name]).require_catalog()["revision"])
        _replace_once(packages[name], r"""^(  revision: (["']?))\d+(?=\2)""", str(revision + 1))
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
