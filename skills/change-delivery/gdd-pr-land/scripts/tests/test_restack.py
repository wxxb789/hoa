"""`restack.py` against throwaway repositories: what it resolves, what it refuses, what it pushes.

Each test builds a bare origin, a main checkout that advances it and a clone holding the PR branch
`feature`, then runs the CLI with `--json`. Assertions read that object, git state and parsed files.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import gdd_process

RESTACK = SCRIPTS / "restack.py"
PYTHON = shlex.quote(Path(sys.executable).as_posix())
GENERATE = f"{PYTHON} .harness/generate_manifest.py"
PASSING_GATE = f'{PYTHON} -c "pass"'
GENERATOR = '''\
import json, pathlib, tomllib
root = pathlib.Path(__file__).resolve().parents[1]
project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
(root / "manifest.json").write_bytes((json.dumps({"version": project["version"]}) + "\\n").encode())
print("wrote manifest.json")
'''


def project(version: str, extra: str = "") -> str:
    return f'[project]\nname = "demo"\nversion = "{version}"\n{extra}'


def lock(version: str) -> str:
    # The dependency comes first and shares a version the root passes through: only a parsed
    # comparison picks the right one.
    return (
        'version = 1\n\n[[package]]\nname = "other"\nversion = "0.1.3"\n'
        'source = { registry = "https://example.invalid/simple" }\n\n'
        f'[[package]]\nname = "demo"\nversion = "{version}"\nsource = {{ editable = "." }}\n'
    )


def released(version: str) -> dict[str, str | None]:
    manifest = json.dumps({"version": version}) + "\n"
    return {"pyproject.toml": project(version), "uv.lock": lock(version), "manifest.json": manifest}


def skill(revision: int, first: str = "first", second: str = "second", third: str = "third") -> str:
    body = "\n\nx\ny\nz\n\n".join((first, second, third))
    return f'---\nname: demo\nmetadata:\n  revision: "{revision}"\n---\n\n# Demo\n\n{body}\n'


def changelog(*entries: str) -> str:
    return "# Changelog\n\n## Unreleased\n\n" + "".join(f"{entry}\n" for entry in entries)


SKILL = "skills/demo/SKILL.md"
MOVED = "skills/group/demo/SKILL.md"
PLAIN: dict[str, str | None] = {"code.py": "A = 1\n"}
RELEASE: dict[str, str | None] = {
    **PLAIN,
    **released("0.1.0"),
    SKILL: skill(3),
    "CHANGELOG.md": changelog("- base"),
    ".harness/version.py": 'SHIPPED_PATHS = ("skills/",)\n',
    ".harness/generate_manifest.py": GENERATOR,
}


@dataclass
class Repos:
    root: Path
    env: dict[str, str]

    @property
    def work(self) -> Path:
        return self.root / "work"

    def git(self, *args: str, at: Path | None = None) -> str:
        done = gdd_process.run(
            ["git", "-C", str(at or self.work), *args], env=self.env, capture_output=True,
            text=True, check=True,
        )
        return done.stdout.strip()

    def commit(self, files: Mapping[str, str | None], message: str = "change", *, at: Path | None = None) -> str:
        where = at or self.work
        for name, content in files.items():
            path = where / name
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode("utf-8"))
        self.git("add", "-A", at=where)
        self.git("commit", "-q", "-m", message, at=where)
        return self.git("rev-parse", "HEAD", at=where)

    def advance_main(self, files: Mapping[str, str | None]) -> str:
        head = self.commit(files, "main", at=self.root / "main")
        self.git("push", "-q", "origin", "main", at=self.root / "main")
        return head

    def restack(self, *args: str, env: Mapping[str, str] | None = None) -> tuple[int, dict[str, object], str]:
        generator = self.work / ".harness" / "generate_manifest.py"
        configured = {"GDD_GENERATORS": json.dumps([GENERATE])} if generator.is_file() else {}
        done = gdd_process.run(
            [sys.executable, str(RESTACK), str(self.work), "--json", *args],
            env=self.env | configured | dict(env or {}),
            capture_output=True, text=True,
        )
        return done.returncode, json.loads(done.stdout), done.stderr

    def text(self, name: str) -> str:
        return (self.work / name).read_bytes().decode("utf-8")

    def state(self) -> tuple[str, str, str]:
        """The branch tip, what HEAD points at, and uncommitted changes."""
        return (
            self.git("rev-parse", "refs/heads/feature"),
            self.git("rev-parse", "--symbolic-full-name", "HEAD"),
            self.git("status", "--porcelain"),
        )

    def rebasing(self) -> bool:
        return (self.work / self.git("rev-parse", "--git-path", "rebase-merge")).is_dir()


def build(root: Path, files: Mapping[str, str | None]) -> Repos:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GDD_", "GIT_", "XDG_"))}
    env |= {
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PYTHONIOENCODING": "utf-8",
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "XDG_CONFIG_HOME": str(root / "config"),
    }
    repos = Repos(root, env)
    repos.git("init", "-q", "--bare", "-b", "main", "--template=", "origin.git", at=root)
    repos.git("init", "-q", "-b", "main", "--template=", "main", at=root)
    repos.git("remote", "add", "origin", str(root / "origin.git"), at=root / "main")
    repos.commit(files, "seed", at=root / "main")
    repos.git("push", "-q", "-u", "origin", "main", at=root / "main")
    repos.git("clone", "-q", "--template=", "origin.git", "work", at=root)
    repos.git("switch", "-q", "-c", "feature")
    return repos


@dataclass(frozen=True)
class Merges:
    main: Mapping[str, str | None]
    branch: Mapping[str, str | None]
    version: str | None = None
    revision: str | None = None
    expect: tuple[tuple[str, str], ...] = ()
    files: Mapping[str, str | None] = None  # type: ignore[assignment]  # defaults to RELEASE


MERGES = {
    "unshipped change only": Merges({"doc.md": "m\n"}, {"code.py": "A = 2\n"}),
    "same bump merges silently": Merges(
        released("0.1.1"), {**released("0.1.1"), SKILL: skill(4, third="branch")}, "0.1.2", "4",
    ),
    "diverged bump conflicts": Merges(released("0.1.3"), {**released("0.1.1"), "code.py": "A = 2\n"}, "0.1.4"),
    "branch keeps a larger step": Merges(released("0.1.3"), released("0.2.0"), "0.2.0"),
    "branch edit beside the conflicting version survives": Merges(
        released("0.1.3"), {"pyproject.toml": project("0.1.1", "dependencies = []\n")}, "0.1.4",
        expect=(("pyproject.toml", project("0.1.4", "dependencies = []\n")),),
    ),
    "revision conflict": Merges(
        {SKILL: skill(5, first="main")}, {SKILL: skill(4, third="branch")}, "0.1.1", "6",
        expect=((SKILL, skill(6, first="main", third="branch")),),
    ),
    "moved and edited skill follows its revision": Merges(
        {SKILL: skill(5, first="main")}, {SKILL: None, MOVED: skill(4, third="branch")}, "0.1.1", "6",
        expect=((MOVED, skill(6, first="main", third="branch")),),
    ),
    "pure move keeps the revision": Merges(
        {"doc.md": "m\n"}, {SKILL: None, MOVED: skill(3)}, "0.1.1", expect=((MOVED, skill(3)),),
    ),
    "renamed skill starts over": Merges(
        {"doc.md": "m\n"}, {SKILL: None, "skills/other/SKILL.md": skill(1, third="branch")}, "0.1.1",
        expect=(("skills/other/SKILL.md", skill(1, third="branch")),),
    ),
    "changelog conflict": Merges(
        {"CHANGELOG.md": changelog("- main", "- base")}, {"CHANGELOG.md": changelog("- branch", "- base")},
        expect=(("CHANGELOG.md", changelog("- main", "- branch", "- base")),),
    ),
    "repository without version files": Merges({"doc.md": "m\n"}, {"code.py": "A = 2\n"}, files=PLAIN),
}


@pytest.mark.parametrize("case", MERGES.values(), ids=MERGES.keys())
def test_rebases_and_redoes_the_bookkeeping(tmp_path: Path, case: Merges) -> None:
    repos = build(tmp_path, case.files or RELEASE)
    repos.commit(case.branch)
    main = repos.advance_main(case.main)

    code, report, errors = repos.restack()

    assert (code, report["verdict"], report["reason"]) == (0, "RESTACKED", None), errors
    assert (report["version"], report["revisions"]) == (
        case.version, {"demo": case.revision} if case.revision else {},
    )
    assert report["head"] == repos.state()[0] and report["base"] == main
    assert repos.state()[1:] == ("refs/heads/feature", "")
    repos.git("merge-base", "--is-ancestor", main, "HEAD")
    for name, content in case.expect:
        assert repos.text(name) == content
    if case.version:
        packages = tomllib.loads(repos.text("uv.lock"))["package"]
        assert [p["version"] for p in packages] == ["0.1.3", case.version]
        assert tomllib.loads(repos.text("pyproject.toml"))["project"]["version"] == case.version
        assert json.loads(repos.text("manifest.json")) == {"version": case.version}
    bookkeeping = repos.git("log", "--format=%(trailers:key=Restack,valueonly)", f"{main}..HEAD")
    assert bookkeeping == ("bookkeeping" if case.version else "")


@dataclass(frozen=True)
class Refuses:
    main: Mapping[str, str | None]
    branch: Mapping[str, str | None]
    path: str
    files: Mapping[str, str | None] = None  # type: ignore[assignment]  # defaults to RELEASE


REFUSES = {
    "code": Refuses({"code.py": "A = 3\n"}, {"code.py": "A = 2\n"}, "code.py"),
    "code beside a version bump": Refuses(
        {**released("0.1.3"), "code.py": "A = 3\n"}, {**released("0.1.1"), "code.py": "A = 2\n"}, "code.py",
    ),
    "code without any generator": Refuses({"code.py": "A = 3\n"}, {"code.py": "A = 2\n"}, "code.py", PLAIN),
    "skill body": Refuses({SKILL: skill(4, second="main")}, {SKILL: skill(4, second="branch")}, SKILL),
    "pyproject beside the version": Refuses(
        {"pyproject.toml": project("0.1.1", 'description = "main"\n')},
        {"pyproject.toml": project("0.1.2", 'description = "branch"\n')},
        "pyproject.toml",
    ),
    "deleted and changed": Refuses({"code.py": None}, {"code.py": "A = 2\n"}, "code.py"),
}


@pytest.mark.parametrize("case", REFUSES.values(), ids=REFUSES.keys())
def test_a_real_conflict_leaves_the_branch_untouched(tmp_path: Path, case: Refuses) -> None:
    repos = build(tmp_path, case.files or RELEASE)
    tip = repos.commit(case.branch)
    repos.advance_main(case.main)

    code, report, errors = repos.restack("--push", "--gate", PASSING_GATE)

    assert (code, report["verdict"], report["reason"]) == (1, "REFUSED", "conflict"), errors
    assert (report["paths"], report["head"], report["pushed"]) == ([case.path], None, False)
    assert repos.state() == (tip, "refs/heads/feature", "")
    assert not repos.rebasing()
    assert repos.git("ls-remote", "--heads", "origin", "feature") == ""


def test_the_branch_cannot_choose_how_its_own_conflicts_merge(tmp_path: Path) -> None:
    repos = build(tmp_path, PLAIN)
    repos.commit({".gitattributes": "code.py merge=union\n"})
    tip = repos.commit({"code.py": "A = 2\n"})
    repos.advance_main({"code.py": "A = 3\n"})

    code, report, errors = repos.restack()

    assert (code, report["reason"], report["paths"]) == (1, "conflict", ["code.py"]), errors
    assert repos.state() == (tip, "refs/heads/feature", "")


def test_rerere_cannot_replay_a_stale_version(tmp_path: Path) -> None:
    repos = build(tmp_path, RELEASE)
    repos.git("config", "rerere.enabled", "true")
    repos.git("config", "rerere.autoupdate", "true")
    stale = {**released("0.1.1"), "CHANGELOG.md": changelog("- branch", "- base")}
    tip = repos.commit(stale)
    repos.advance_main({**released("0.1.3"), "CHANGELOG.md": changelog("- main", "- base")})
    # The operator once resolved these conflicts by hand; rerere recorded the stale version.
    repos.git("fetch", "-q")
    with pytest.raises(subprocess.CalledProcessError):
        repos.git("merge", "origin/main")
    repos.commit(stale, "resolved by hand")
    repos.git("reset", "-q", "--hard", tip)

    code, report, errors = repos.restack()

    assert (code, report["version"]) == (0, "0.1.4"), errors
    assert tomllib.loads(repos.text("pyproject.toml"))["project"]["version"] == "0.1.4"
    assert repos.text("CHANGELOG.md") == changelog("- main", "- branch", "- base")


def test_a_rerun_amends_the_one_bookkeeping_commit(tmp_path: Path) -> None:
    repos = build(tmp_path, RELEASE)
    repos.commit({SKILL: skill(3, third="branch")})
    repos.advance_main(released("0.1.1"))
    assert repos.restack()[1]["version"] == "0.1.2"
    main = repos.advance_main({**released("0.1.5"), "doc.md": "m\n"})

    code, report, errors = repos.restack()

    assert (code, report["version"], report["revisions"]) == (0, "0.1.6", {"demo": "4"}), errors
    subjects = repos.git("log", "--reverse", "--format=%(trailers:key=Restack,valueonly,separator=%x2C)|", f"{main}..HEAD")
    assert subjects.split("\n") == ["|", "bookkeeping|"]


@pytest.mark.parametrize(
    ("gate_exit", "foreign_commit", "expected"),
    [
        (0, False, (0, "RESTACKED", None, True)),
        (3, False, (1, "REFUSED", "gate", False)),
        (0, True, (1, "REFUSED", "push", False)),
    ],
    ids=["passing gate pushes", "failing gate keeps the remote", "foreign commit survives"],
)
def test_push_is_gated_and_leased(
    tmp_path: Path, gate_exit: int, foreign_commit: bool, expected: tuple[int, str, str | None, bool]
) -> None:
    repos = build(tmp_path, RELEASE)
    repos.commit({SKILL: skill(3, third="branch")})
    repos.git("push", "-q", "-u", "origin", "feature")
    if foreign_commit:
        repos.git("clone", "-q", "--template=", "-b", "feature", "origin.git", "other", at=tmp_path)
        repos.commit({"foreign.txt": "f\n"}, "someone else", at=tmp_path / "other")
        repos.git("push", "-q", "origin", "feature", at=tmp_path / "other")
    before = repos.git("ls-remote", "--heads", "origin", "feature").split()[0]
    main = repos.advance_main({"doc.md": "m\n"})
    seen = tmp_path / "gate-env.json"
    gate = tmp_path / "gate.py"
    gate.write_text(
        "import json, os, sys\n"
        "keys = ('GITHUB_EVENT_NAME', 'PR_BASE_SHA', 'PR_HEAD_SHA')\n"
        f"open({str(seen)!r}, 'w').write(json.dumps([os.environ[key] for key in keys]))\n"
        f"sys.exit({gate_exit})\n",
        encoding="utf-8",
    )

    code, report, errors = repos.restack(
        "--push", "--gate", f"{PYTHON} {shlex.quote(gate.as_posix())}"
    )

    assert (code, report["verdict"], report["reason"], report["pushed"]) == expected, errors
    head = repos.state()[0]
    assert report["head"] == head != before
    assert json.loads(seen.read_text(encoding="utf-8")) == ["pull_request", main, head]
    remote = repos.git("ls-remote", "--heads", "origin", "feature").split()[0]
    assert remote == (head if report["pushed"] else before)


def test_only_a_merge_without_its_own_changes_is_replayed(tmp_path: Path) -> None:
    repos = build(tmp_path, PLAIN)
    repos.commit({"feature.txt": "f\n"})
    repos.advance_main({"one.txt": "1\n"})
    repos.git("fetch", "-q")
    repos.git("merge", "-q", "--no-edit", "origin/main")
    main = repos.advance_main({"two.txt": "2\n"})

    code, _, errors = repos.restack()
    assert code == 0, errors
    assert repos.git("rev-list", "--merges", f"{main}..HEAD") == ""

    repos.advance_main({"three.txt": "3\n"})
    repos.git("fetch", "-q")
    repos.git("merge", "-q", "--no-commit", "--no-ff", "origin/main")
    tip = repos.commit({"only-in-the-merge.txt": "x\n"}, "merge with a fix")

    code, report, errors = repos.restack()
    assert (code, report["reason"]) == (1, "merge-commit"), errors
    assert repos.state() == (tip, "refs/heads/feature", "")


def dirty(repos: Repos) -> None:
    (repos.work / "scratch.txt").write_text("keep me\n", encoding="utf-8")


def on_base(repos: Repos) -> None:
    repos.git("switch", "-q", "main")


def detached(repos: Repos) -> None:
    repos.git("switch", "-q", "--detach")


def mid_rebase(repos: Repos) -> None:
    repos.advance_main({"code.py": "A = 3\n"})
    repos.git("fetch", "-q")
    with pytest.raises(subprocess.CalledProcessError):
        repos.git("rebase", "origin/main")


def repository_config(repos: Repos) -> None:
    repos.commit({".hoa/skills.toml": '[gdd]\nGDD_GATES = \'["payload"]\'\n'})


@pytest.mark.parametrize(
    ("setup", "args", "code", "reason"),
    [
        (dirty, (), 1, "precondition"),
        (on_base, (), 1, "precondition"),
        (detached, (), 1, "precondition"),
        (mid_rebase, (), 1, "precondition"),
        (None, ("--push",), 1, "precondition"),
        (repository_config, (), 2, "config"),
    ],
    ids=["dirty", "base branch", "detached", "rebase in progress", "push without a gate", "repository config"],
)
def test_refuses_to_start(
    tmp_path: Path, setup: object, args: tuple[str, ...], code: int, reason: str
) -> None:
    repos = build(tmp_path, PLAIN)
    repos.commit({"code.py": "A = 2\n"})
    if callable(setup):
        setup(repos)
    before = (repos.git("rev-parse", "HEAD"), repos.git("status", "--porcelain"), repos.rebasing())

    actual, report, errors = repos.restack(*args)

    assert (actual, report["verdict"], report["reason"]) == (code, "REFUSED", reason), errors
    assert (repos.git("rev-parse", "HEAD"), repos.git("status", "--porcelain"), repos.rebasing()) == before


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--gate", PASSING_GATE), (1, "REFUSED", "gate")), ((), (0, "RESTACKED", None))],
    ids=["a gate would read the stale checkout", "no gate reads it"],
)
def test_a_submodule_the_base_moved_is_not_moved_back(
    tmp_path: Path, args: tuple[str, ...], expected: tuple[int, str, str | None]
) -> None:
    repos = build(tmp_path, RELEASE)
    upstream = tmp_path / "main" / "sub"
    repos.git("init", "-q", "--template=", "sub", at=tmp_path / "main")
    repos.commit({"a.txt": "1\n"}, at=upstream)
    (tmp_path / "main" / ".gitmodules").write_text(
        f'[submodule "sub"]\n\tpath = sub\n\turl = {upstream.as_posix()}\n', encoding="utf-8"
    )
    repos.advance_main({})
    repos.git("pull", "-q", "origin", "main")
    repos.git("clone", "-q", "--template=", str(upstream), "sub")
    repos.commit({SKILL: skill(3, third="branch")})
    moved = repos.commit({"a.txt": "2\n"}, at=upstream)
    repos.advance_main({})

    code, report, errors = repos.restack(*args)

    assert (code, report["verdict"], report["reason"]) == expected, errors
    assert report["head"] == repos.state()[0] and repos.git("rev-parse", "HEAD:sub") == moved

    repos.git("-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
    code, report, errors = repos.restack("--gate", PASSING_GATE)
    assert (code, report["verdict"]) == (0, "RESTACKED"), errors
    assert repos.git("rev-parse", "HEAD:sub") == moved


def test_a_branch_already_in_the_base_is_left_alone(tmp_path: Path) -> None:
    repos = build(tmp_path, RELEASE)
    merged = {**released("0.1.1"), SKILL: skill(4, third="branch")}
    tip = repos.commit(merged)
    repos.advance_main(merged)  # the squash merge

    code, report, errors = repos.restack()

    assert (code, report["reason"]) == (1, "precondition"), errors
    assert repos.state() == (tip, "refs/heads/feature", "")


def test_generators_are_discovered_and_run_with_the_python_on_path(tmp_path: Path) -> None:
    repos = build(tmp_path, {k: v for k, v in RELEASE.items() if k != "uv.lock"})
    bumped = {k: v for k, v in released("0.1.3").items() if k != "uv.lock"}
    mine = {k: v for k, v in released("0.1.1").items() if k != "uv.lock"}
    repos.commit({**mine, "code.py": "A = 2\n"})
    repos.advance_main(bumped)
    path = os.pathsep.join((str(Path(sys.executable).parent), repos.env.get("PATH", "")))

    code, report, errors = repos.restack(env={"GDD_GENERATORS": "", "PATH": path})

    assert (code, report["version"]) == (0, "0.1.4"), errors
    assert json.loads(repos.text("manifest.json")) == {"version": "0.1.4"}
