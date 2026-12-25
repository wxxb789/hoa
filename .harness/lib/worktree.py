"""Stage the in-scope working tree (tracked + untracked-non-ignored files)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from hoa_cli.harness.git_evidence import GitEvidenceError, list_working_tree_files  # noqa: E402


def _is_within_root(canonical_root: str, target: str) -> bool:
    try:
        return os.path.commonpath([canonical_root, target]) == canonical_root
    except ValueError:
        return False


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction is not None and is_junction())


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def stage(root: Path, dest: Path) -> tuple[int, str | None]:
    """Materialize the scan tree; ignored, deleted, and escaping symlinks never reach it.

    Returns `(staged_count, error_message)`. Fails closed if any staged path
    resolves outside `root` (symlink/reparse escape) or if 0 files are staged.
    """
    dest.mkdir(parents=True, exist_ok=True)
    canonical_root = os.path.realpath(root)
    canonical_dest = os.path.realpath(dest)

    try:
        paths = list_working_tree_files(Path(canonical_root))
    except GitEvidenceError as error:
        return 0, str(error)

    staged = 0
    for relpath in paths:
        candidate = Path(canonical_root) / relpath
        if not candidate.exists() and not _is_reparse_or_symlink(candidate):
            # Tracked file deleted in working tree — skip cleanly.
            continue
        resolved = os.path.realpath(candidate)
        if not _is_within_root(canonical_root, resolved):
            return (
                0,
                f"refusing path escaping repository root: {relpath}",
            )
        src = Path(resolved)
        if not src.is_file():
            continue
        dst = Path(canonical_dest) / relpath
        dst_resolved = os.path.realpath(dst.parent)
        if not _is_within_root(canonical_dest, dst_resolved):
            return (
                0,
                f"refusing destination path escaping staging root: {relpath}",
            )
        _link_or_copy(src, dst)
        staged += 1

    if staged == 0:
        return (
            0,
            "staged 0 files for scanning (empty repository or git ls-files failure)",
        )
    return staged, None
