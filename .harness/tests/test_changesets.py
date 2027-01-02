"""CLI contract of .harness/changesets.py against throwaway Git repositories."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib.skill_metadata import CATEGORIES  # noqa: E402

CATEGORY, OTHER_CATEGORY = CATEGORIES[:2]
KEPT = f"skills/{CATEGORY}/kept"
MOVED = f"skills/{OTHER_CATEGORY}/kept"
FRESH = f"skills/{OTHER_CATEGORY}/fresh"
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


def write(root: Path, relative: str, text: str = "changed\n") -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))


def apply(root: Path, files: dict[str, str | None]) -> None:
    """Write each file; None deletes it."""
    for relative, text in files.items():
        if text is None:
            (root / relative).unlink()
        else:
            write(root, relative, text)


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], env=GIT_ENV, capture_output=True, check=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with a copy of the script, whose origin/main is its 0.1.9 base commit."""
    for relative in ("changesets.py", "lib/proc.py", "lib/skill_metadata.py",
                     "lib/skill_paths.py"):
        (tmp_path / ".harness" / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(HARNESS_DIR / relative, tmp_path / ".harness" / relative)
    write(tmp_path, "pyproject.toml", '[project]\nname = "fixture"\nversion = "0.1.9"\n')
    write(tmp_path, "uv.lock", '[[package]]\nname = "dep"\nversion = "0.1.9"\n\n'
                               '[[package]]\nname = "fixture"\nversion = "0.1.9"\n')
    write(tmp_path, "CHANGELOG.md", "# Changelog\n\nIntro.\n\n## 2000-01-01\n\n- Old.\n")
    write(tmp_path, f"{KEPT}/SKILL.md", skill_text("kept", "2"))
    write(tmp_path, f"{KEPT}/notes.md", "notes\n")
    write(tmp_path, "package.json", "{}\n")
    write(tmp_path, "docs/guide.md", "guide\n")
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "--quiet", "-m", "base")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    return tmp_path


def run(root: Path, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(root / ".harness/changesets.py"), command],
                          env=GIT_ENV, text=True, encoding="utf-8", capture_output=True)


EDIT = {f"{KEPT}/notes.md": "edited\n"}
NAMED = {"changes/a.md": "patch: kept\nEdited notes.\n"}


@pytest.mark.parametrize(("files", "finding"), [
    pytest.param({"docs/guide.md": "edited\n"}, None, id="nothing-shipped"),
    pytest.param(EDIT, "adds no changeset", id="no-fragment"),
    pytest.param({"package.json": "[]\n"}, "adds no changeset", id="shipped-file"),
    pytest.param({**EDIT, **NAMED}, None, id="fragment"),
    pytest.param({**EDIT, "changes/a.md": "patch:\nText.\n"}, "'kept' changed", id="unnamed"),
    pytest.param({"changes/a.md": "patch: nope\nText.\n"}, "'nope'", id="unknown-name"),
    pytest.param({**EDIT, "changes/a.md": "huge: kept\nText.\n"}, "expected a first line",
                 id="bad-level"),
    pytest.param({f"{FRESH}/SKILL.md": skill_text("fresh", "1"),
                  "changes/a.md": "minor:\nNew skill.\n"}, None, id="new-skill"),
    pytest.param({f"{FRESH}/SKILL.md": skill_text("fresh", "2"),
                  "changes/a.md": "minor:\nNew skill.\n"}, "must start at", id="new-at-2"),
    pytest.param({**EDIT, **NAMED, "changes/sub/b.md": "patch:\nText.\n"},
                 "changes/sub/b.md: fragments must sit directly", id="nested-fragment"),
    pytest.param({"CHANGELOG.md": None,
                  "HISTORY.md": "# Changelog\n\nIntro.\n\n## 2000-01-01\n\n- Old.\n"},
                 None, id="root-rename"),
    pytest.param({"pyproject.toml": '[project]\nname = "fixture"\nversion = "0.2.0"\n'},
                 "pyproject.toml: project.version", id="project-version"),
    pytest.param({"uv.lock": '[[package]]\nname = "fixture"\nversion = "0.2.0"\n'},
                 "uv.lock: the fixture version", id="lock-version"),
    pytest.param({f"{KEPT}/SKILL.md": skill_text("kept", "3"), **NAMED},
                 "kept: metadata.revision", id="revision-bump"),
])
@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "committed"])
def test_check(repo: Path, files: dict[str, str | None], finding: str | None,
               commit: bool) -> None:
    apply(repo, files)
    if commit:
        git(repo, "add", "-A")
        git(repo, "commit", "--quiet", "-m", "change")
    result = run(repo, "check")
    assert result.returncode == (1 if finding else 0), result.stderr
    assert (finding or "") in result.stderr


@pytest.mark.parametrize(("history", "files", "finding"), [
    pytest.param([NAMED, {"changes/a.md": None}], {**EDIT, **NAMED}, "already released",
                 id="resurrected"),
    pytest.param([NAMED], {"changes/a.md": None}, "changes/a.md: this pending", id="deleted"),
    pytest.param([NAMED], {"changes/a.md": "patch: kept\nRewritten.\n"},
                 "changes/a.md: this pending", id="modified"),
    pytest.param([NAMED], {**EDIT, "changes/b.md": "patch: kept\nMore.\n"}, None,
                 id="pending-untouched"),
])
def test_check_against_base_history(repo: Path, history: list[dict[str, str | None]],
                                    files: dict[str, str | None], finding: str | None) -> None:
    for step in history:
        apply(repo, step)
        git(repo, "add", "-A")
        git(repo, "commit", "--quiet", "-m", "history")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    apply(repo, files)
    result = run(repo, "check")
    assert result.returncode == (1 if finding else 0), result.stderr
    assert (finding or "") in result.stderr


@pytest.mark.parametrize(("extra", "finding"), [
    pytest.param({}, None, id="release"),
    pytest.param({f"{KEPT}/notes.md": "slipped in\n"}, "only a release changes it",
                 id="release-plus-edit"),
])
def test_check_release_diff(repo: Path, extra: dict[str, str | None],
                            finding: str | None) -> None:
    apply(repo, {**EDIT, **NAMED})
    git(repo, "add", "-A")
    git(repo, "commit", "--quiet", "-m", "pending")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert run(repo, "release").returncode == 0
    apply(repo, extra)
    git(repo, "add", "-A")
    git(repo, "commit", "--quiet", "-m", "release")
    result = run(repo, "check")
    assert result.returncode == (1 if finding else 0), result.stderr
    assert (finding or "") in result.stderr


def test_pure_move_needs_a_fragment_but_names_no_skill(repo: Path) -> None:
    (repo / MOVED).parent.mkdir()
    git(repo, "mv", KEPT, MOVED)
    assert "adds no changeset" in run(repo, "check").stderr
    write(repo, "changes/a.md", "patch:\nMoved.\n")
    result = run(repo, "check")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("quote", ['"', "'"], ids=["double", "single"])
def test_release_consumes_fragments(repo: Path, quote: str) -> None:
    write(repo, f"{KEPT}/SKILL.md",
          skill_text("kept", "2").replace('revision: "2"', f"revision: {quote}2{quote}"))
    write(repo, "changes/a.md", "patch: kept\nFixed it.\n")
    write(repo, "changes/b.md", "minor: kept, removed-since\nAdded a thing\nover two lines.\n")
    result = run(repo, "release")
    assert (result.returncode, result.stdout) == (0, "0.2.0\n"), result.stderr
    assert 'version = "0.2.0"' in (repo / "pyproject.toml").read_text()
    lock = (repo / "uv.lock").read_text()
    assert 'name = "fixture"\nversion = "0.2.0"' in lock
    assert 'name = "dep"\nversion = "0.1.9"' in lock
    assert f"revision: {quote}3{quote}" in (repo / KEPT / "SKILL.md").read_text()
    changelog = (repo / "CHANGELOG.md").read_text()
    new, old = changelog.index("## 0.2.0 - "), changelog.index("## 2000-01-01")
    assert new < changelog.index("- Fixed it.\n- Added a thing\n  over two lines.\n") < old
    assert not list((repo / "changes").glob("*.md"))


def test_release_without_fragments_changes_nothing(repo: Path) -> None:
    result = run(repo, "release")
    assert (result.returncode, result.stdout) == (0, ""), result.stderr
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "-uno"],
                            env=GIT_ENV, capture_output=True, text=True, check=True)
    assert status.stdout == ""
