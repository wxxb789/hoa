"""Canonical repository names shared by the GDD plan and delivery ledger."""

import os

import gdd_process


def repo_common_root(path):
    """Canonical real path of the primary Git common repository root (shared across linked worktrees)."""
    expanded = os.path.expanduser(str(path))
    if os.path.isdir(expanded):
        try:
            proc = gdd_process.run(
                ["git", "-C", expanded, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                capture_output=True, text=True,
            )
        except OSError:
            proc = None
        common = (proc.stdout or "").strip() if proc is not None and proc.returncode == 0 else ""
        if common:
            common_real = os.path.realpath(common)
            if os.path.basename(common_real) == ".git":
                return os.path.dirname(common_real)
            return common_real
        try:
            proc = gdd_process.run(
                ["git", "-C", expanded, "rev-parse", "--show-toplevel"],
                capture_output=True, text=True,
            )
        except OSError:
            proc = None
        root = (proc.stdout or "").strip() if proc is not None and proc.returncode == 0 else ""
        return os.path.realpath(root) if root else os.path.realpath(os.path.abspath(expanded))
    return os.path.realpath(os.path.abspath(expanded))


def normalize_repo(value, *, default_root=None):
    """Use the Git toplevel basename for a directory, otherwise resolve a short name."""
    path = os.path.expanduser(value)
    if os.path.isdir(path):
        common_root = repo_common_root(path)
        return os.path.basename(common_root) if common_root else os.path.basename(os.path.abspath(path))
    if default_root is None:
        default_root = os.environ.get("GDD_REPO_ROOT") or ""
    if default_root:
        candidate = os.path.join(os.path.expanduser(default_root), value)
        if os.path.isdir(candidate):
            return os.path.basename(repo_common_root(candidate))
    return value
