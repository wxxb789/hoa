"""Per-skill revision and project version gate.

Usage:
    uv run python .harness/version.py check-revisions   # PR gate: revisions and project.version

One run makes both checks below and reports their findings in one list.

Skill revisions. Each skill's `SKILL.md` carries `metadata.revision`, an integer
string counting that skill's own iterations: a pull request bumps it only for the
skill packages it changes. A new skill starts at "1"; a deleted skill is ignored.
A file moved between skills counts as a change to both. A pure package move
between categories (`skills/<name>/` to `skills/<category>/<name>/`, or between
categories) is not a change and keeps the skill's old revision; the move is
recognized only when the package's files are byte-identical to the base tree and
nothing is unstaged or untracked under the destination.

Project version. An installed plugin refreshes only when its version changes, so a pull request
that changes anything shipped to plugin users must raise `project.version` in `pyproject.toml`.
Shipped means `skills/`, the generated plugin manifest folders and the root `package.json`; a pure
category move counts, because it changes the pack and the skill's namespace. When such a path
differs from the merge base or is untracked, the working tree's `project.version` must be above
the one at origin/main's tip, compared as PEP 440 versions. The tip, not the merge base: two pull
requests that make the same bump merge without a textual conflict. A missing or unparsable
`project.version` on either side fails.

Both checks read origin/main from the local repository; fetch it first.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from pathlib import Path

from packaging.version import InvalidVersion, Version

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
from lib import skill_metadata as sm, skill_paths
from lib.proc import NO_WINDOW

ROOT = HARNESS_DIR.parent
# What plugin users receive: a change under any of these paths needs a higher project.version.
SHIPPED_PATHS = (
    "skills/",
    ".claude-plugin/",
    ".cursor-plugin/",
    ".codex-plugin/",
    ".agents/plugins/",
    "package.json",
)


def _git(*arguments: str) -> str:
    result = subprocess.run(["git", "-C", str(ROOT), *arguments], text=True,
                            encoding="utf-8", capture_output=True, creationflags=NO_WINDOW)
    if result.returncode:
        detail = result.stderr.strip() or f"git exited {result.returncode}"
        raise ValueError(f"git {' '.join(arguments)} failed ({detail}); "
                         "fetch origin main and retry")
    return result.stdout


def _nul(output: str) -> list[str]:
    """Split a `-z` Git list into its non-empty records."""
    return [item for item in output.split("\0") if item]


def _changed_paths(base: str, *paths: str) -> tuple[list[str], list[str]]:
    """Under `paths`: what differs between `base` and the worktree, and what is untracked."""
    diff = _git("diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none", base, "--",
                *paths)
    untracked = _git("ls-files", "--others", "--exclude-standard", "-z", "--", *paths)
    return _nul(diff), _nul(untracked)


def _matches(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _base_manifests(base: str) -> dict[str, tuple[str, str]]:
    """Base tree `skills/` manifests: name → (package prefix, blob object ID)."""
    manifests: dict[str, tuple[str, str]] = {}
    output = _git("ls-tree", "-r", "-z", base, "--", "skills/")
    for record in _nul(output):
        meta, path = record.split("\t", 1)
        _mode, _kind, object_id = meta.split(" ")
        parts = path.split("/")
        if parts[-1] != "SKILL.md":
            continue
        if not (parts[0] == "skills" and len(parts) in (3, 4)):
            continue
        prefix = "/".join(parts[:-1])
        name = parts[-2]
        previous = manifests.setdefault(name, (prefix, object_id))
        if previous[0] != prefix:
            raise ValueError(f"git ls-tree {base}: ambiguous skill name {name!r}: "
                             f"{previous[0]} and {prefix}")
    return manifests


def _base_revision(base: str, manifest_object: str) -> int:
    """A skill's revision at base; a base that predates metadata.revision is 0."""
    text = _git("cat-file", "blob", manifest_object)
    return sm.historical_revision(text, Path(f"{base[:12]}:SKILL.md"))


def _current_packages() -> dict[str, str]:
    """Worktree packages: leaf skill name → staged-path prefix."""
    packages: dict[str, str] = {}
    skills = ROOT / "skills"
    for skill_md in skill_paths.skill_manifests(skill_paths.skill_dirs(skills)):
        path = skill_md.parent
        prefix = path.relative_to(ROOT).as_posix()
        previous = packages.setdefault(path.name, prefix)
        if previous != prefix:
            raise ValueError(f"{skills}: ambiguous skill name {path.name!r}: "
                             f"{previous} and {prefix}")
    return packages


def _changed_names(paths: list[str], *packages: dict[str, str]) -> set[str]:
    """Skill names owning any of the changed paths, on either side of the diff."""
    names = set()
    for path in paths:
        for mapping in packages:
            names.update(name for name, prefix in mapping.items() if _matches(path, prefix))
    return names


def _tree_files(base: str, prefix: str) -> dict[str, tuple[str, str]]:
    """A base package's relative file map of `(mode, object ID)`."""
    files = {}
    output = _git("ls-tree", "-r", "-z", base, "--", prefix + "/")
    for record in _nul(output):
        meta, path = record.split("\t", 1)
        mode, _kind, object_id = meta.split(" ")
        if _matches(path, prefix):
            files[path[len(prefix) + 1:]] = (mode, object_id)
    return files


def _index_files(prefix: str) -> dict[str, tuple[str, str]]:
    """A destination package's stage-0 file map; empty when unmerged or unlisted."""
    files = {}
    output = _git("ls-files", "--stage", "-z", "--", prefix + "/")
    for record in _nul(output):
        meta, path = record.split("\t", 1)
        mode, object_id, stage = meta.split(" ")
        if stage != "0" or not _matches(path, prefix):
            return {}
        files[path[len(prefix) + 1:]] = (mode, object_id)
    return files


def _pure_move(base: str, base_prefix: str, prefix: str, untracked: list[str]) -> bool:
    """True when `prefix` is an exact, clean relocation of the base package."""
    if _tree_files(base, base_prefix) != _index_files(prefix):
        return False
    if _nul(_git("diff", "--name-only", "-z", "--", prefix + "/")):
        return False
    return not any(_matches(path, prefix) for path in untracked)


def _project_version(text: str, source: str) -> tuple[str, Version]:
    """A pyproject.toml's `project.version`, as written and as a PEP 440 version."""
    try:
        project = tomllib.loads(text).get("project")
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{source}: cannot read project.version: {error}") from error
    value = project.get("version") if isinstance(project, dict) else None
    if value is None:
        raise ValueError(f"{source}: project.version is missing")
    if isinstance(value, str):
        try:
            return value, Version(value)
        except InvalidVersion:
            pass
    raise ValueError(f"{source}: project.version {value!r} is not a PEP 440 version")


def _check_project_version(base: str) -> str:
    """Require shipped changes to raise project.version above origin/main's.

    Returns what the success line says about the version.
    """
    diff_paths, untracked = _changed_paths(base, *SHIPPED_PATHS)
    changed = sorted({*diff_paths, *untracked})
    if not changed:
        return "no shipped path changed"
    try:
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError(
            f"pyproject.toml: cannot read project.version: {error}"
        ) from error
    current, current_version = _project_version(text, "pyproject.toml")
    source = "origin/main:pyproject.toml"
    try:
        main_text = _git("show", source)
    except ValueError as error:
        raise ValueError(f"{source}: cannot read project.version: {error}") from error
    released, released_version = _project_version(main_text, source)
    if current_version <= released_version:
        more = f" and {len(changed) - 1} more" if len(changed) > 1 else ""
        raise ValueError(
            f'pyproject.toml: project.version "{current}" is not above origin/main\'s '
            f'"{released}", but shipped paths changed: {changed[0]}{more}; '
            'run "uv version --bump patch", then '
            '"uv run --locked python .harness/generate_manifests.py"'
        )
    return f"project.version {current} is above origin/main's {released}"


def check_revisions() -> tuple[list[str], str]:
    """Require changed skills to raise their revision, and shipped changes the version.

    Returns the checked skill names and the note on project.version.
    """
    base = _git("merge-base", "HEAD", "origin/main").strip()
    base_manifests = _base_manifests(base)
    base_packages = {name: prefix for name, (prefix, _object) in base_manifests.items()}
    current_packages = _current_packages()
    diff_paths, untracked = _changed_paths(base, "skills/")
    changed = _changed_names([*diff_paths, *untracked], base_packages, current_packages)
    findings = []
    checked = []
    for name, prefix in sorted(current_packages.items()):
        skill_md = ROOT / prefix / "SKILL.md"
        current = int(sm.read_skill(skill_md).require_catalog()["revision"])
        if name not in base_packages:
            checked.append(name)
            if current != 1:
                findings.append(f"{prefix}/SKILL.md: new skill must start at "
                                f"metadata.revision \"1\", got \"{current}\"")
            continue
        base_prefix = base_packages[name]
        if base_prefix == prefix:
            if name not in changed:
                continue
            checked.append(name)
        else:
            if _pure_move(base, base_prefix, prefix, untracked):
                continue
            checked.append(name)
        before = _base_revision(base, base_manifests[name][1])
        if current <= before:
            findings.append(f"{prefix}/SKILL.md: changed since {base[:12]} but metadata.revision "
                            f"\"{current}\" is not above the base's \"{before}\"; "
                            f"set it to \"{before + 1}\"")
    version_note = ""
    try:
        version_note = _check_project_version(base)
    except ValueError as error:
        findings.append(str(error))
    if findings:
        raise ValueError("\n".join(findings))
    return checked, version_note


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "check-revisions",
        help="fail unless changed skills raise metadata.revision, "
        "and shipped changes raise project.version",
    )
    parser.parse_args(argv)
    try:
        names, version_note = check_revisions()
    except (OSError, ValueError) as error:
        print(f"version: {error}", file=sys.stderr)
        return 1
    print(f"check-revisions: {len(names)} changed skill(s) OK; {version_note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
