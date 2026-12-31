"""CLI contract of .harness/version.py against throwaway Git repositories.

Run: uv run pytest .harness/tests/test_version.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from operator import methodcaller as call
from pathlib import Path

import pytest

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib.skill_metadata import CATEGORIES  # noqa: E402

CATEGORY, OTHER_CATEGORY = CATEGORIES[:2]
KEPT = f"skills/{CATEGORY}/kept"  # revision 2 on origin/main
GONE = f"skills/{CATEGORY}/gone"  # revision 1 on origin/main
MOVED = f"skills/{OTHER_CATEGORY}/kept"
FRESH = f"skills/{OTHER_CATEGORY}/fresh"
FLAT = "skills/kept"  # the layout before categories
MANIFESTS = (
    ".claude-plugin/marketplace.json",
    ".cursor-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    ".agents/plugins/marketplace.json",
    "package.json",
)
GIT_ENV = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_", "GITHUB_"))}
GIT_ENV.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1",
                "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture",
                "GIT_COMMITTER_EMAIL": "fixture@example.invalid"})


def skill_text(name: str, revision: str) -> str:
    return (f"---\nname: {name}\ndescription: {name} does one thing.\nmetadata:\n"
            f'  revision: "{revision}"\n  areas: "software-development"\n'
            f'  targets: "runtime-agnostic"\n---\n\n# {name}\n')


class Repo:
    """A repository with a copy of the gate, whose origin/main is its 0.1.0 base commit."""

    def __init__(self, root: Path, kept: str = KEPT) -> None:
        self.root = root
        for relative in ("version.py", "lib/proc.py", "lib/skill_metadata.py",
                         "lib/skill_paths.py"):
            (root / ".harness" / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(HARNESS_DIR / relative, root / ".harness" / relative)
        self.set_version("0.1.0")
        self.set_revision(kept, "2")
        self.write(f"{kept}/stable.md", "stable\n")
        self.set_revision(GONE, "1")
        self.write(f"{GONE}/notes.md", "moved later\n")
        for relative in (*MANIFESTS, "docs/guide.md"):
            self.write(relative, "base\n")
        self.git("init", "--quiet", "--initial-branch=main")
        self.commit()
        self.pin_origin()

    def write(self, relative: str, text: str = "changed\n") -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))

    def set_revision(self, package: str, revision: str) -> None:
        self.write(f"{package}/SKILL.md", skill_text(Path(package).name, revision))

    def set_version(self, version: str | None) -> None:
        line = "" if version is None else f'version = "{version}"\n'
        self.write("pyproject.toml", f'[project]\nname = "fixture"\n{line}')

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.root), *args], env=GIT_ENV,
                       capture_output=True, check=True)

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "change")

    def pin_origin(self) -> None:
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def move(self, source: str, target: str) -> None:
        (self.root / target).parent.mkdir(exist_ok=True)
        self.git("mv", source, target)

    def remove(self, package: str) -> None:
        shutil.rmtree(self.root / package)

    def release(self, version: str | None) -> None:
        """Advance origin/main by a commit this branch does not have, shipping a skill change."""
        self.git("switch", "--quiet", "--create", "released")
        self.write(f"{GONE}/notes.md", "released\n")
        self.set_version(version)
        self.commit()
        self.pin_origin()
        self.git("switch", "--quiet", "main")

    def check_revisions(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.root / ".harness" / "version.py"), "check-revisions"],
            env=GIT_ENV, text=True, encoding="utf-8", capture_output=True)


Step = Callable[[Repo], object]  # a deferred Repo method call: call(name, *args)
EDIT = call("write", f"{KEPT}/stable.md")
REVISE = call("set_revision", KEPT, "3")
BUMP = call("set_version", "0.1.1")
COMMIT = call("commit")
PIN = call("pin_origin")
NEW_SKILL = call("set_revision", FRESH, "1")
RETIRED_VERSION_KEYS = skill_text("kept", "2").replace(
    "metadata:\n", 'version: "1.0.0"\nmetadata:\n  version: "1.0.0"\n')


def stale(package: str, revision: int = 2) -> str:
    """The finding for a package changed without raising its base `revision`."""
    return rf'{package}/SKILL\.md: .*metadata\.revision "{revision}".*"{revision + 1}"$'


def not_above(current: str, released: str, path: str = "") -> str:
    """The version finding: both versions in order and, if given, a changed shipped path."""
    return (rf'pyproject\.toml: project\.version "{re.escape(current)}".*'
            rf'"{re.escape(released)}".*{re.escape(path)}')


def assert_gate(repo: Repo, expected: str | tuple[str, ...]) -> None:
    """Run the gate: a success line matching `expected`, or one stderr line per finding in it."""
    result = repo.check_revisions()
    if isinstance(expected, str):
        assert result.returncode == 0, result.stderr
        assert re.search(expected, result.stdout), result.stdout
        return
    assert result.returncode == 1, result.stdout
    findings = result.stderr.removeprefix("version: ").splitlines()
    assert len(findings) == len(expected), result.stderr
    for pattern in expected:
        assert any(re.match(pattern, finding) for finding in findings), result.stderr


@pytest.mark.parametrize(("steps", "expected"), [
    pytest.param((EDIT, call("set_revision", FRESH, "3")),
                 (stale(KEPT), rf'{FRESH}/SKILL\.md: .*metadata\.revision "1".*"3"'),
                 id="each-unbumped-skill-is-named"),
    pytest.param((call("write", f"{KEPT}/extra.txt"),), (stale(KEPT),),
                 id="untracked-file-counts"),
    pytest.param((call("git", "mv", f"{GONE}/notes.md", f"{KEPT}/notes.md"), COMMIT),
                 (stale(KEPT), stale(GONE, 1)),
                 id="file-moved-between-skills-counts-against-both"),
    pytest.param((REVISE, NEW_SKILL, call("remove", GONE)), r"2 changed skill\(s\) OK",
                 id="bumped-new-and-deleted"),
    pytest.param((call("write", f"{KEPT}/SKILL.md", RETIRED_VERSION_KEYS), COMMIT, PIN,
                  call("set_revision", KEPT, "2")),
                 (stale(KEPT),), id="retired-version-keys-on-base"),
    pytest.param((call("set_revision", MOVED, "1"), COMMIT, PIN, call("remove", MOVED)),
                 (r".*ambiguous skill name 'kept'",), id="ambiguous-base-name"),
    pytest.param((call("set_revision", MOVED, "1"),), (r".*ambiguous skill name 'kept'",),
                 id="ambiguous-worktree-name"),
])
def test_changed_skills_raise_their_revision(
    tmp_path: Path, steps: tuple[Step, ...], expected: str | tuple[str, ...]
) -> None:
    repo = Repo(tmp_path)
    for step in steps:
        step(repo)
    repo.set_version("0.1.1")  # so the version gate does not decide these rows
    assert_gate(repo, expected)


@pytest.mark.parametrize(("source", "target", "steps", "expected"), [
    pytest.param(FLAT, KEPT, (), r"0 changed skill\(s\) OK", id="into-category-staged"),
    pytest.param(FLAT, KEPT, (COMMIT,), r"0 changed skill\(s\) OK", id="into-category-committed"),
    pytest.param(KEPT, MOVED, (COMMIT,), r"0 changed skill\(s\) OK", id="between-categories"),
    pytest.param(FLAT, KEPT, (call("git", "reset", "--quiet"),), (stale(KEPT),),
                 id="unstaged"),
    pytest.param(FLAT, KEPT, (EDIT,), (stale(KEPT),), id="with-unstaged-edit"),
    pytest.param(FLAT, KEPT, (call("write", f"{KEPT}/extra.txt"),), (stale(KEPT),),
                 id="with-untracked-file"),
    pytest.param(FLAT, KEPT, (EDIT, COMMIT), (stale(KEPT),), id="with-committed-edit"),
    pytest.param(FLAT, KEPT, (EDIT, REVISE, COMMIT), r"1 changed skill\(s\) OK",
                 id="with-committed-edit-bumped"),
])
def test_only_a_byte_identical_move_keeps_the_revision(
    tmp_path: Path, source: str, target: str, steps: tuple[Step, ...],
    expected: str | tuple[str, ...]
) -> None:
    repo = Repo(tmp_path, kept=source)
    repo.set_version("0.1.1")  # a move ships, so the version gate would refuse it otherwise
    repo.move(source, target)
    for step in steps:
        step(repo)
    assert_gate(repo, expected)


@pytest.mark.parametrize(("steps", "expected"), [
    pytest.param((EDIT, REVISE), (not_above("0.1.0", "0.1.0"),), id="not-raised"),
    pytest.param((EDIT, REVISE, BUMP),
                 r"1 changed skill\(s\) OK; project\.version 0\.1\.1 .* 0\.1\.0", id="raised"),
    pytest.param((EDIT,), (stale(KEPT), not_above("0.1.0", "0.1.0")),
                 id="both-findings"),
    pytest.param((call("release", "0.1.1"), EDIT, REVISE, BUMP),
                 (not_above("0.1.1", "0.1.1"),), id="equal-after-main-advanced"),
    pytest.param((call("release", "0.1.1"),), r"0 changed skill\(s\) OK",
                 id="behind-main-with-nothing-shipped"),
    pytest.param((call("release", "0.1.9"), EDIT, REVISE,
                  call("set_version", "0.1.10")),
                 r"project\.version 0\.1\.10 .* 0\.1\.9", id="pep440-order"),
    pytest.param((call("release", "0.1.10"), EDIT, REVISE,
                  call("set_version", "0.1.9")),
                 (not_above("0.1.9", "0.1.10"),), id="lower-than-main"),
    pytest.param((EDIT, REVISE, call("set_version", "banana")),
                 (r"pyproject\.toml: project\.version 'banana'",), id="invalid-version"),
    pytest.param((call("release", None), EDIT, REVISE, BUMP),
                 (r"origin/main:pyproject\.toml: project\.version\b",),
                 id="main-missing-version"),
    pytest.param((call("move", KEPT, MOVED), COMMIT), (not_above("0.1.0", "0.1.0"),),
                 id="pure-move-shipped"),
    pytest.param((call("remove", GONE),), (not_above("0.1.0", "0.1.0", f"{GONE}/"),),
                 id="deleted-shipped"),
    pytest.param((NEW_SKILL,), (not_above("0.1.0", "0.1.0", f"{FRESH}/SKILL.md"),),
                 id="untracked-shipped"),
    *(pytest.param((call("write", path),), (not_above("0.1.0", "0.1.0", path),),
                   id=f"manifest-only-{path.split('/')[0].lstrip('.')}") for path in MANIFESTS),
    pytest.param((call("write", MANIFESTS[0]), BUMP),
                 r"0 changed skill\(s\) OK; project\.version 0\.1\.1", id="manifest-only-raised"),
    pytest.param((call("write", "docs/guide.md"), call("write", "docs/new.md")),
                 r"0 changed skill\(s\) OK", id="unshipped-only"),
])
def test_shipped_changes_raise_the_project_version(
    tmp_path: Path, steps: tuple[Step, ...], expected: str | tuple[str, ...]
) -> None:
    repo = Repo(tmp_path)
    for step in steps:
        step(repo)
    assert_gate(repo, expected)
