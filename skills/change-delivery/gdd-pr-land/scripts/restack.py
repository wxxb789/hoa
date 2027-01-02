#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = ["pyyaml>=6"]
# ///
"""Rebase one PR worktree onto the base branch and redo its release bookkeeping.

Usage: restack.py WORKTREE [--base BRANCH] [--remote NAME] [--gate CMD]... [--generate CMD]...
                  [--shipped PATHSPEC]... [--union PATH]... [--push] [--json]

1. Fetch, then rebase onto `<remote>/<base>` with rerere off and attributes pinned to the base, on a
   detached HEAD. The branch moves only after the rebase and the bookkeeping succeed.
2. Conflicts: a union file (CHANGELOG.md) keeps both sides. pyproject.toml, uv.lock and SKILL.md are
   re-merged with the version or revision made equal, so only a version conflict passes. Any other
   file must be one a generator rebuilds from nothing. Everything else aborts.
3. project.version becomes the base's patch + 1 when a shipped path or the version changed; each
   changed skill the base already has gets its `metadata.revision` + 1.
4. Run the generators, commit one `chore(release)` commit (amended on reruns), run the gates with
   PR_BASE_SHA and PR_HEAD_SHA set, and with --push push with lease.

A repository without generators, shipped paths, a project version or skills is only rebased.
Exit 0 restacked; 1 refused, conflicting, or a gate or push failed; 2 usage or configuration error.
`--json` prints one object: `verdict` (RESTACKED or REFUSED), `reason`, `paths`, `branch`, `base`,
`head` (set once the branch has moved), `version`, `revisions` and `pushed`.
Launcher: not used; this tool starts no agent run.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
sys.dont_write_bytecode = True

import yaml

import gdd_process
import skill_config
from operator_commands import configured_list, split_command

TRAILER = "Restack"
DEFAULT_UNION = ("CHANGELOG.md",)
VERSION_GATE = ".harness/version.py"  # the repository's own list of shipped paths
GENERATORS = ":(glob).harness/generate_*.py"
REGULAR_MODES = {"100644", "100755"}


type Reason = Literal[
    "precondition", "merge-commit", "conflict", "rebase", "version", "command", "generator",
    "gate", "push", "git", "config",
]


class Refusal(Exception):
    """The restack stops here and says why."""

    def __init__(self, reason: Reason, message: str, *paths: str) -> None:
        super().__init__(message)
        self.reason: Reason = reason
        self.paths = paths


@dataclass
class Report:
    """What `--json` prints."""

    verdict: Literal["RESTACKED", "REFUSED"] = "REFUSED"
    reason: Reason | None = None
    paths: list[str] = field(default_factory=list)
    branch: str | None = None
    base: str | None = None
    head: str | None = None
    version: str | None = None
    revisions: dict[str, str] = field(default_factory=dict)
    pushed: bool = False


@dataclass(frozen=True)
class Worktree:
    root: Path
    env: dict[str, str]
    child_stdout: int | None = None  # where generators and gates print; None inherits

    def raw(
        self, *args: str, options: tuple[str, ...] = (), data: bytes | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        command = ["git", "-C", str(self.root), "-c", "rerere.enabled=false", *options, *args]
        env = self.env | {"GIT_EDITOR": "true"}  # `rebase --continue` must not open one
        return gdd_process.run(command, env=env, input=data, capture_output=True)

    def git(self, *args: str, options: tuple[str, ...] = (), data: bytes | None = None) -> bytes:
        done = self.raw(*args, options=options, data=data)
        if done.returncode:
            detail = (done.stderr or done.stdout).decode("utf-8", "replace").strip()
            raise Refusal("git", f"git {' '.join(args)} failed: {detail}")
        return done.stdout

    def text(self, *args: str) -> str:
        return self.git(*args).decode("utf-8").strip()

    def paths(self, *args: str) -> list[str]:
        return [item.decode("utf-8") for item in self.git(*args).split(b"\0") if item]

    def changed(self, old: str, new: str, *pathspecs: str) -> list[str]:
        return self.paths("diff", "--name-only", "-z", "--no-renames", old, new, "--", *pathspecs)

    def show(self, revision: str, path: str) -> str | None:
        """The file at `revision`, or None when that tree has no such file."""
        if not self.git("ls-tree", "-z", revision, "--", path):
            return None
        return self.git("cat-file", "blob", f"{revision}:{path}").decode("utf-8")

    def read(self, path: str) -> str | None:
        target = self.root / path
        return target.read_bytes().decode("utf-8") if target.is_file() else None

    def generated(self, path: str) -> bytes | None:
        """A worktree file as a generator sees it: a CRLF checkout equals LF output."""
        target = self.root / path
        return target.read_bytes().replace(b"\r\n", b"\n") if target.is_file() else None

    def write(self, path: str, text: str) -> None:
        (self.root / path).write_bytes(text.encode("utf-8"))

    def ahead_of(self, revision: str) -> bool:
        return self.text("rev-list", "--count", f"{revision}..HEAD") != "0"

    def status(self) -> list[str]:
        """Porcelain entries, one `XY path` per change."""
        return self.paths(
            "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
            "--ignore-submodules=none",
        )

    def rebasing(self) -> bool:
        paths = self.text("rev-parse", "--git-path", "rebase-merge", "--git-path", "rebase-apply")
        return any((self.root / path).is_dir() for path in paths.splitlines())

    def unmerged(self) -> dict[str, dict[int, tuple[str, str]]]:
        """Conflicted path -> merge stage -> (mode, blob)."""
        entries: dict[str, dict[int, tuple[str, str]]] = {}
        for record in self.paths("ls-files", "-u", "-z"):
            meta, path = record.split("\t", 1)
            mode, blob, stage = meta.split(" ")
            entries.setdefault(path, {})[int(stage)] = (mode, blob)
        return entries


# --- version fields: a parser decides where each one is ------------------------------------------
def _rewrite(text: str, old: str, new: str, accepts: Callable[[str], bool]) -> str:
    """Replace the quoted `old` for which the parsed result is the intended one."""
    for quote in "\"'":
        needle = f"{quote}{old}{quote}"
        at = text.find(needle)
        while at >= 0:
            candidate = f"{text[:at]}{quote}{new}{quote}{text[at + len(needle):]}"
            try:
                if accepts(candidate):
                    return candidate
            except ValueError:
                pass
            at = text.find(needle, at + 1)
    raise ValueError(f"cannot rewrite the version {old!r}")


def project_version(text: str) -> str | None:
    project = tomllib.loads(text).get("project")
    version = project.get("version") if isinstance(project, dict) else None
    return version if isinstance(version, str) else None


def set_project_version(text: str, version: str) -> str:
    old = project_version(text)
    if old is None:
        raise ValueError("pyproject.toml has no project.version")
    wanted = tomllib.loads(text)
    wanted["project"]["version"] = version
    return _rewrite(text, old, version, lambda candidate: tomllib.loads(candidate) == wanted)


def _root_package(data: dict[str, object]) -> dict[str, object] | None:
    packages = data.get("package")
    for package in packages if isinstance(packages, list) else []:
        source = package.get("source", {})
        if source.get("editable") == "." or source.get("virtual") == ".":
            return package
    return None


def lock_version(text: str) -> str | None:
    package = _root_package(tomllib.loads(text))
    version = package.get("version") if package else None
    return version if isinstance(version, str) else None


def set_lock_version(text: str, version: str) -> str:
    old = lock_version(text)
    if old is None:
        raise ValueError("uv.lock has no root package version")
    wanted = tomllib.loads(text)
    package = _root_package(wanted)
    assert package is not None
    package["version"] = version
    return _rewrite(text, old, version, lambda candidate: tomllib.loads(candidate) == wanted)


def _revision_node(text: str) -> yaml.ScalarNode | None:
    """The frontmatter's `metadata.revision` scalar, with the marks the YAML parser reports."""
    try:
        node: yaml.Node | None = next(yaml.compose_all(text, Loader=yaml.SafeLoader), None)
    except yaml.YAMLError:
        return None
    for key in ("metadata", "revision"):
        if not isinstance(node, yaml.MappingNode):
            return None
        node = next((value for name, value in node.value if name.value == key), None)
    if not isinstance(node, yaml.ScalarNode):
        return None
    try:
        number = json.loads(node.value)  # the catalog writes the revision as a string of one integer
    except ValueError:
        return None
    return node if type(number) is int and number > 0 else None


def skill_revision(text: str) -> str | None:
    node = _revision_node(text)
    return node.value if node else None


def set_skill_revision(text: str, revision: str) -> str:
    node = _revision_node(text)
    if node is None or node.start_mark is None or node.end_mark is None:
        raise ValueError("SKILL.md has no metadata.revision")
    start, end = node.start_mark.index, node.end_mark.index
    quote = text[start] if text[start] in "\"'" else ""
    return f"{text[:start]}{quote}{revision}{quote}{text[end:]}"


type Field = tuple[Callable[[str], str | None], Callable[[str, str], str]]

FIELDS: dict[str, Field] = {
    "pyproject.toml": (project_version, set_project_version),
    "uv.lock": (lock_version, set_lock_version),
}


def version_field(path: str) -> Field | None:
    if PurePosixPath(path).name == "SKILL.md":
        return skill_revision, set_skill_revision
    return FIELDS.get(path)


# --- the rebase ---------------------------------------------------------------------------------
def merge_file(
    tree: Worktree, base: bytes, ours: bytes, theirs: bytes, *, union: bool = False
) -> bytes | None:
    """git's own three-way merge of three blobs; None when it still conflicts."""
    with tempfile.TemporaryDirectory(prefix="restack-") as scratch:
        sides = [Path(scratch, name) for name in ("ours", "base", "theirs")]
        for side, content in zip(sides, (ours, base, theirs), strict=True):
            side.write_bytes(content)
        flags = ("--union",) if union else ()
        done = tree.raw("merge-file", "-p", *flags, *map(str, sides))
    return done.stdout if done.returncode == 0 else None


def merge_around(
    tree: Worktree, versioned: Field, base: bytes, ours: bytes, theirs: bytes
) -> bytes | None:
    """Merge with the field equal to ours on every side, so that it alone cannot conflict."""
    read, write = versioned
    try:
        value = read(ours.decode("utf-8"))
        if value is None:
            return None
        base, theirs = (write(side.decode("utf-8"), value).encode("utf-8") for side in (base, theirs))
    except ValueError:
        return None
    return merge_file(tree, base, ours, theirs)


def settle(
    tree: Worktree, path: str, stages: dict[int, tuple[str, str]], union: frozenset[str]
) -> bool:
    """Resolve one conflicted path; True when only a generator can vouch for the result."""
    if 2 not in stages or 3 not in stages:
        raise Refusal("conflict", f"{path}: deleted on one side and changed on the other", path)
    if not {mode for mode, _ in stages.values()} <= REGULAR_MODES:
        raise Refusal("conflict", f"{path}: conflict on a link or submodule", path)
    base, ours, theirs = (
        tree.git("cat-file", "blob", stages[stage][1]) if stage in stages else b""
        for stage in (1, 2, 3)
    )
    versioned = version_field(path)
    derived = False
    if path in union:
        merged = merge_file(tree, base, ours, theirs, union=True)
    elif versioned:
        merged = merge_around(tree, versioned, base, ours, theirs) if 1 in stages else None
    else:
        # During a rebase "ours" is the base branch. A generator must rebuild this file, or
        # `verify_derived` refuses the whole restack.
        merged, derived = ours, True
    if merged is None:
        raise Refusal("conflict", f"{path}: conflict outside the version bookkeeping", path)
    mode = stages[3][0] if 1 in stages and stages[1][0] == stages[2][0] else stages[2][0]
    blob = tree.git("hash-object", "-w", "--stdin", "--no-filters", data=merged).decode().strip()
    tree.git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")
    tree.git("checkout-index", "-f", "--", path)
    return derived


def rebase(tree: Worktree, onto: str, tip: str, union: frozenset[str]) -> list[str]:
    """Rebase `tip` onto `onto` on a detached HEAD; return the paths a generator must vouch for."""
    # A branch must not widen how its own conflicts merge, so attributes come from the base.
    pinned = (f"--attr-source={onto}",)
    for line in tree.text("rev-list", "--merges", "--parents", f"{onto}..{tip}").splitlines():
        commit, *parents = line.split()
        # `git show` owns --remerge-diff; `diff-tree` does not document it and aborts on some versions.
        own = ("show", "--remerge-diff", "--format=", "-z", "--name-only", commit)
        if len(parents) != 2 or tree.git(*own, options=pinned):
            raise Refusal(
                "merge-commit", f"{commit[:12]}: a merge commit with its own changes, which a rebase drops"
            )
    done = tree.raw(
        "rebase", "--merge", "--no-update-refs", "--no-rebase-merges", "--no-autosquash", "--no-autostash",
        "--empty=drop", onto, tip, options=pinned,
    )
    derived: dict[str, None] = {}
    while tree.rebasing():
        conflicts = tree.unmerged()
        if not conflicts:
            detail = done.stderr.decode("utf-8", "replace").strip()
            raise Refusal("rebase", f"the rebase stopped without a conflict: {detail}")
        for path, stages in conflicts.items():
            if settle(tree, path, stages, union):
                derived[path] = None
        done = tree.raw("rebase", "--continue", options=pinned)
    if done.returncode:
        raise Refusal("rebase", f"rebase failed: {done.stderr.decode('utf-8', 'replace').strip()}")
    return list(derived)


# --- bookkeeping --------------------------------------------------------------------------------
def release_tuple(version: str) -> tuple[int, int, int]:
    """MAJOR, MINOR, PATCH; `int` parses each dot-separated field."""
    try:
        major, minor, patch = map(int, version.split("."))
    except ValueError as exc:
        raise Refusal("version", f"project.version {version!r} is not MAJOR.MINOR.PATCH") from exc
    return major, minor, patch


def version_at(tree: Worktree, revision: str) -> str | None:
    return project_version(tree.show(revision, "pyproject.toml") or "")


def raise_project_version(
    tree: Worktree, onto: str, chosen: str | None, shipped: list[str]
) -> str | None:
    """`chosen` is the version the branch set itself, or None when it kept the fork's."""
    current, main = tree.read("pyproject.toml"), version_at(tree, onto)
    if current is None or main is None:
        return None
    if chosen is None and not (shipped and tree.changed(onto, "HEAD", *shipped)):
        return None
    major, minor, patch = release_tuple(main)
    wanted = (major, minor, patch + 1)
    if chosen is not None:
        # The branch chose a larger step (a minor or major release): keep it.
        wanted = max(wanted, release_tuple(chosen))
    version = ".".join(map(str, wanted))
    tree.write("pyproject.toml", set_project_version(current, version))
    lock = tree.read("uv.lock")
    if lock is not None and lock_version(lock) is not None:
        tree.write("uv.lock", set_lock_version(lock, version))
    return version


def released_manifest(released: list[str], package: PurePosixPath) -> str | None:
    """The base's SKILL.md of `package`. A skill is its directory name, wherever it lives."""
    here = (package / "SKILL.md").as_posix()
    if here in released:
        return here
    moved = [path for path in released if PurePosixPath(path).parent.name == package.name]
    return moved[0] if len(moved) == 1 else None


def raise_revisions(tree: Worktree, onto: str) -> dict[str, str]:
    packages: set[PurePosixPath] = set()
    for changed in tree.changed(onto, "HEAD"):
        for parent in PurePosixPath(changed).parents:
            if (tree.root / parent / "SKILL.md").is_file():
                packages.add(parent)
                break
    listed = tree.paths("ls-tree", "-r", "-z", "--name-only", onto)
    released = [path for path in listed if PurePosixPath(path).name == "SKILL.md"]
    raised: dict[str, str] = {}
    for package in sorted(packages):
        manifest = (package / "SKILL.md").as_posix()
        source = released_manifest(released, package)
        if source is None:
            continue  # a new or renamed skill keeps its own revision
        if source != manifest and tree.text("rev-parse", f"{onto}:{PurePosixPath(source).parent}") == (
            tree.text("rev-parse", f"HEAD:{package}")
        ):
            continue  # a move without an edit keeps the revision
        main, text = skill_revision(tree.show(onto, source) or ""), tree.read(manifest)
        if main is None or text is None or skill_revision(text) is None:
            continue
        wanted = str(int(main) + 1)
        tree.write(manifest, set_skill_revision(text, wanted))
        raised[package.name or manifest] = wanted
    return raised


def shipped_paths(tree: Worktree, flags: list[str] | None) -> list[str]:
    configured = configured_list("GDD_SHIPPED_PATHS", flags, repo=tree.root)
    source = tree.read(VERSION_GATE)
    if configured or source is None:
        return configured
    for node in ast.parse(source, filename=VERSION_GATE).body:
        match node:
            case ast.Assign(targets=targets, value=assigned):
                pass
            case ast.AnnAssign(target=target, value=ast.expr() as assigned):
                targets = [target]
            case _:
                continue
        if any(isinstance(target, ast.Name) and target.id == "SHIPPED_PATHS" for target in targets):
            value = ast.literal_eval(assigned)
            if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
                raise Refusal("version", f"{VERSION_GATE}: SHIPPED_PATHS is not a list of paths", VERSION_GATE)
            return list(value)
    return []


def generator_commands(tree: Worktree, flags: list[str] | None) -> list[list[str]]:
    configured = configured_list("GDD_GENERATORS", flags, repo=tree.root)
    if configured:
        return [split_command(command) for command in configured]
    scripts = tree.paths("ls-files", "-z", "--", GENERATORS)
    if (tree.root / "uv.lock").is_file():
        python = ["uv", "run", "--locked", "python"]
    else:
        path = tree.env.get("PATH")
        found = shutil.which("python", path=path) or shutil.which("python3", path=path)
        python = [found or sys.executable]
    return [[*python, script] for script in scripts]


def run_command(tree: Worktree, argv: list[str], env: dict[str, str]) -> int:
    """Run one operator or generator command in the worktree, without a shell."""
    name = os.path.expanduser(argv[0])
    if os.path.dirname(name):
        binary = name
    else:
        # The command runs in the worktree, so a relative PATH entry is relative to it.
        with contextlib.chdir(tree.root):
            binary = shutil.which(name, path=env.get("PATH"))
    binary = os.path.join(tree.root, binary) if binary else ""
    if not os.path.isfile(binary):
        raise Refusal("command", f"command not found: {argv[0]}")
    if hazard := gdd_process.shim_hazard(binary, argv[1:]):
        raise Refusal("command", hazard)
    sys.stdout.flush()
    command = [*gdd_process.command_prefix(binary), *argv[1:]]
    return gdd_process.run(
        command, cwd=tree.root, env=env, stdin=subprocess.DEVNULL, stdout=tree.child_stdout
    ).returncode


def generate(tree: Worktree, commands: list[list[str]], env: dict[str, str]) -> None:
    for argv in commands:
        if code := run_command(tree, argv, env):
            raise Refusal("generator", f"generator {' '.join(argv)!r} exited {code}")


def verify_derived(
    tree: Worktree, derived: list[str], commands: list[list[str]], env: dict[str, str]
) -> None:
    """A conflict settled with the base side holds only if the generators rebuild it from nothing."""
    first = {path: tree.generated(path) for path in derived}
    for path in derived:
        (tree.root / path).unlink(missing_ok=True)
    generate(tree, commands, env)
    for path in derived:
        if first[path] is None or tree.generated(path) != first[path]:
            raise Refusal("conflict", f"{path}: conflict in a file no generator rebuilds; resolve it by hand", path)


def summary(version: str | None, revisions: dict[str, str]) -> str:
    notes = [f"project.version {version}"] if version else []
    notes += [f"{name} revision {revision}" for name, revision in revisions.items()]
    return ", ".join(notes)


def commit_bookkeeping(
    tree: Worktree, onto: str, base: str, notes: str, before: list[str]
) -> None:
    """Commit what the bookkeeping changed, not what the rebase left behind (a stale submodule)."""
    changed = [entry[3:] for entry in tree.status() if entry not in before]
    if not changed:
        return
    tree.git(
        "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", options=("--literal-pathspecs",),
        data="\0".join(changed).encode("utf-8"),
    )
    trailer = f"--format=%(trailers:key={TRAILER},valueonly)"
    ours = tree.ahead_of(onto)  # never amend a base commit
    amend = ("--amend", "--allow-empty") if ours and tree.text("log", "-1", trailer) else ()
    subject = f"chore(release): restack onto {base}: {notes or 'regenerate'}"
    tree.git("commit", "-q", *amend, "-m", subject, "-m", f"{TRAILER}: bookkeeping")


def restore(tree: Worktree, branch: str) -> None:
    """Back to the untouched branch. Untracked files are never deleted, only named."""
    if tree.rebasing():
        tree.raw("rebase", "--abort")
    if tree.raw("symbolic-ref", "--quiet", "HEAD").returncode:  # still on the detached replay
        tree.raw("reset", "-q", "--hard")
        back = tree.raw("switch", "-q", branch)
        if back.returncode:
            detail = back.stderr.decode("utf-8", "replace").strip()
            print(f"restack: still detached, could not return to {branch}: {detail}", file=sys.stderr)
    if left := tree.status():
        print(f"restack: left in the worktree for you to check: {', '.join(left[:5])}", file=sys.stderr)


# --- the command --------------------------------------------------------------------------------
def base_branch(tree: Worktree, remote: str, flag: str | None) -> str:
    """Flag, GDD_BASE_BRANCH, the remote's HEAD, then main."""
    configured = skill_config.resolve(
        "gdd", "GDD_BASE_BRANCH", flag=flag, repo_root=tree.root, allow_repo=False
    )
    if configured:
        return configured.strip()
    head = tree.raw("symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD")
    if head.returncode == 0:
        return head.stdout.decode("utf-8").strip().removeprefix(f"{remote}/")
    return "main"


def open_worktree(path: str, child_stdout: int | None) -> Worktree:
    env = gdd_process.caller_env(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    start = Path(path).resolve()
    if not start.is_dir():
        raise Refusal("precondition", f"not a directory: {path}", path)
    root = Worktree(start, env).text("rev-parse", "--show-toplevel")
    return Worktree(Path(root).resolve(), env, child_stdout)


def restack(args: argparse.Namespace, report: Report) -> None:
    tree = open_worktree(args.worktree, 2 if args.json else None)
    notices = sys.stderr if args.json else sys.stdout
    if tree.rebasing():
        # Cleanup aborts a stopped rebase, so never start next to one that is not ours.
        raise Refusal("precondition", "a rebase is already in progress in this worktree")
    attached = tree.raw("symbolic-ref", "--quiet", "--short", "HEAD")
    branch = report.branch = attached.stdout.decode("utf-8").strip() or None
    if attached.returncode or not branch:
        raise Refusal("precondition", "the worktree is on a detached HEAD")
    base = base_branch(tree, args.remote, args.base)
    if branch == base:
        raise Refusal("precondition", f"{branch} is the base branch; restack a pull request branch")
    if dirty := tree.status():
        raise Refusal("precondition", f"the worktree is not clean: {', '.join(dirty[:5])}")
    gates = [split_command(c) for c in configured_list("GDD_GATES", args.gate, repo=tree.root)]
    if args.push and not gates:
        raise Refusal("precondition", "--push needs a gate (--gate or GDD_GATES)")
    union = frozenset(
        configured_list("GDD_UNION_PATHS", args.union, repo=tree.root) or DEFAULT_UNION
    )

    tree.git("fetch", "-q", args.remote)
    onto = report.base = tree.text("rev-parse", "--verify", f"refs/remotes/{args.remote}/{base}^{{commit}}")
    tip = tree.text("rev-parse", "--verify", "HEAD")
    fork = tree.text("merge-base", onto, tip)
    env = tree.env | {"PYTHONDONTWRITEBYTECODE": "1"}
    try:
        nothing = Refusal("precondition", f"{base} already has every change of {branch}; nothing to restack")
        derived = rebase(tree, onto, tip, union)
        before = tree.status()
        shipped = shipped_paths(tree, args.shipped)
        try:
            mine, main = version_at(tree, tip), version_at(tree, onto)
            chosen = mine if mine != version_at(tree, fork) else None
            # A derived conflict is judged by the generators below, even when it left no commit.
            if not derived and not tree.ahead_of(onto) and not (
                chosen and main and release_tuple(chosen) > release_tuple(main)
            ):
                raise nothing
            version = raise_project_version(tree, onto, chosen, shipped)
            revisions = raise_revisions(tree, onto)
        except ValueError as exc:
            raise Refusal("version", str(exc)) from exc
        commands = generator_commands(tree, args.generate)
        try:
            generate(tree, commands, env)
            if derived:
                verify_derived(tree, derived, commands, env)
        except Refusal as exc:
            if not derived or exc.reason == "conflict":
                raise
            # A generator can also fail because a source file was settled with the base side.
            raise Refusal("conflict", f"{exc} (conflicting: {', '.join(derived)})", *derived) from exc
        notes_text = summary(version, revisions)
        commit_bookkeeping(tree, onto, base, notes_text, before)
        if not tree.ahead_of(onto):
            raise nothing
        head = tree.text("rev-parse", "--verify", "HEAD")
        tree.git("update-ref", "-m", f"restack: onto {base}", f"refs/heads/{branch}", head, tip)
        tree.git("switch", "-q", branch)
    except BaseException:
        restore(tree, branch)
        raise
    report.head, report.version, report.revisions = head, version, revisions
    print(
        f"restacked {branch} onto {args.remote}/{base}: {notes_text or 'no bookkeeping'}; head {head}",
        file=notices,
    )
    if not gates:
        print("restack: no gate configured (--gate or GDD_GATES); nothing was verified", file=sys.stderr)
    if stale := tree.status():
        # Gates would read something other than the commit they vouch for.
        message = f"the worktree differs from {head[:12]}: {', '.join(stale[:5])} (update submodules and rerun)"
        if gates:
            raise Refusal("gate", f"{message}; {branch} is restacked, not pushed")
        print(f"restack: {message}", file=sys.stderr)

    gate_env = env | {"GITHUB_EVENT_NAME": "pull_request", "PR_BASE_SHA": onto, "PR_HEAD_SHA": head}
    for argv in gates:
        if code := run_command(tree, argv, gate_env):
            raise Refusal("gate", f"gate {' '.join(argv)!r} exited {code}; {branch} is restacked, not pushed")
    if gates and (tree.status() or tree.text("rev-parse", "--verify", "HEAD") != head):
        raise Refusal("gate", "a gate changed the worktree or moved HEAD; not pushed")
    if args.push:
        # The lease rejects a remote that moved; --force-if-includes one this branch never saw.
        ref = f"refs/heads/{branch}"
        try:
            tree.git("push", "-q", f"--force-with-lease={ref}", "--force-if-includes", args.remote,
                     f"{ref}:{ref}")
        except Refusal as exc:
            raise Refusal("push", str(exc)) from exc
        report.pushed = True
        print(f"pushed {branch} to {args.remote}", file=notices)
    report.verdict = "RESTACKED"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("worktree", help="the pull request branch's worktree")
    parser.add_argument("--base", help="base branch (default: GDD_BASE_BRANCH, remote HEAD, main)")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--gate", action="append", help="gate command (default: GDD_GATES)")
    parser.add_argument("--generate", action="append",
                        help="generator command (default: GDD_GENERATORS, else .harness/generate_*.py)")
    parser.add_argument("--shipped", action="append",
                        help="pathspec whose change raises project.version (default: "
                             "GDD_SHIPPED_PATHS, else SHIPPED_PATHS in .harness/version.py)")
    parser.add_argument("--union", action="append",
                        help="file whose conflicts keep both sides (default: GDD_UNION_PATHS, "
                             "else CHANGELOG.md)")
    parser.add_argument("--push", action="store_true", help="push with lease after the gates pass")
    parser.add_argument("--json", action="store_true", help="print one JSON result object")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = Report()
    code = 0
    try:
        restack(args, report)
    except Refusal as exc:
        report.reason, report.paths, code = exc.reason, list(exc.paths), 1
        print(f"restack: {exc}", file=sys.stderr)
    except (skill_config.ConfigError, OSError, SyntaxError, ValueError) as exc:
        report.reason, code = "config", 2
        print(f"restack: {exc}", file=sys.stderr)
    if args.json:
        print(json.dumps(asdict(report), sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
