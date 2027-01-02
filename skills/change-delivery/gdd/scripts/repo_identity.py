"""Git repository identity, legacy checkout names and the ledger path shared by GDD state."""

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

# A filesystem path as callers hold it.
type StrPath = str | os.PathLike[str]

import gdd_process
import skill_config


def xdg_state_home() -> str:
    return os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )


def state_file(repo: skill_config.RepoRoot = None) -> str:
    """The ledger path (`GDD_STATE_FILE`); GDD's other state sits beside it."""
    return skill_config.resolve(
        "gdd",
        "GDD_STATE_FILE",
        default=os.path.join(xdg_state_home(), "hoa", "gdd", "ledger.tsv"),
        repo_root=repo,
        allow_repo=False,
    )


def _git_output(path: StrPath, *args: str) -> bytes | None:
    try:
        proc = gdd_process.run(["git", "-C", path, *args], capture_output=True)
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


def _git_path(path: StrPath, *args: str) -> Path | None:
    output = _git_output(path, *args)
    if not output:
        return None
    # Remove the record terminator, not whitespace that may belong to the path.
    name = output.removesuffix(b"\n")
    if os.name == "nt":
        name = name.removesuffix(b"\r")
    return Path(os.fsdecode(name)).resolve() if name else None


def repo_common_root(path: StrPath) -> str:
    """Return the resolved Git common root, independent of the active worktree."""
    expanded = os.path.expanduser(path)
    common = _git_path(expanded, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common is not None:
        return str(common.parent if common.name == ".git" else common)
    toplevel = _git_path(expanded, "rev-parse", "--show-toplevel")
    return str(toplevel if toplevel is not None else Path(expanded).resolve())


def repo_state_key(common_root: StrPath) -> str:
    """The directory that holds one repository's state beside the ledger."""
    return hashlib.sha256(os.fsencode(os.path.normcase(common_root))).hexdigest()


def _listed_worktrees(path: StrPath) -> Iterator[Path]:
    output = _git_output(path, "worktree", "list", "--porcelain", "-z")
    if not output:
        return
    for record in output.split(b"\0\0"):
        first, _, attributes = record.partition(b"\0")
        label, _, name = first.partition(b" ")
        if label != b"worktree" or not name:
            continue
        if any(field.partition(b" ")[0] == b"prunable" for field in attributes.split(b"\0")):
            continue
        worktree = Path(os.fsdecode(name))
        if worktree.is_dir():
            yield worktree.resolve()


def repo_worktree_paths(path: StrPath) -> list[Path]:
    """List live worktrees in Git's order, including the resolved input path."""
    expanded = os.path.expanduser(path)
    paths = dict.fromkeys(_listed_worktrees(expanded))
    paths.setdefault(Path(expanded).resolve())
    return list(paths)


def _repo_candidate(value: str, default_root: StrPath | None) -> str | None:
    path = os.path.expanduser(value)
    if os.path.isdir(path):
        return path
    if default_root is None:
        default_root = os.environ.get("GDD_REPO_ROOT") or ""
    if default_root:
        candidate = os.path.join(os.path.expanduser(default_root), value)
        if os.path.isdir(candidate):
            return candidate
    return None


def normalize_repo(value: StrPath, *, default_root: StrPath | None = None) -> str:
    """Resolve a local checkout to its common repo name; keep unresolved names."""
    value = os.fspath(value)
    candidate = _repo_candidate(value, default_root)
    return Path(repo_common_root(candidate)).name if candidate is not None else value


def repo_legacy_names(value: StrPath, *, default_root: StrPath | None = None) -> tuple[str, ...]:
    """Return the canonical name, then the distinct names of live checkouts."""
    value = os.fspath(value)
    candidate = _repo_candidate(value, default_root)
    if candidate is None:
        return (value,)
    canonical = Path(repo_common_root(candidate)).name
    return tuple(dict.fromkeys([canonical, *(path.name for path in _listed_worktrees(candidate))]))
