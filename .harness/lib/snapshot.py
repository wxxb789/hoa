"""Content addresses of the working tree, read once per gate run.

`Snapshot.take(root)` stages the whole working tree (tracked plus untracked, non-ignored files, with
their current bytes) into a throwaway index and writes it as a tree. Git then gives every directory
and file a content id: the same bytes always give the same id, and any change to a file changes the
id of every directory above it. The real index and the working tree are never touched.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from lib.proc import creation_flags

GIT_TIMEOUT_SECS = 120.0
EMPTY = "-"


class SnapshotError(Exception):
    """Git could not produce a content address for the working tree."""


def git(root: Path, *argv: str, env: dict[str, str] | None = None) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(root), *argv],
        capture_output=True,
        env=env,
        timeout=GIT_TIMEOUT_SECS,
        check=False,
        creationflags=creation_flags(),
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise SnapshotError(f"git {' '.join(argv)} exited {proc.returncode}: {detail}")
    return proc.stdout


@dataclass(frozen=True)
class Snapshot:
    """The working tree as content ids.

    `tree` covers every tracked and untracked non-ignored file with its bytes on disk. `staged` is
    the tree of the real index, which the EOL check reads. `head` is the commit the tree sits on;
    checks that compare against history key on it. `blobs` maps each file to its blob id.
    """

    tree: str
    staged: str
    head: str
    blobs: dict[str, str]

    @classmethod
    def take(cls, root: Path) -> Snapshot:
        index = Path(git(root, "rev-parse", "--git-path", "index").decode().strip())
        if not index.is_absolute():
            index = root / index
        with tempfile.TemporaryDirectory(prefix="hoa-snapshot-") as tmp:
            copy, scratch = Path(tmp) / "staged", Path(tmp) / "tree"
            if index.is_file():
                shutil.copyfile(index, copy)
            # The tree of an untouched copy of the real index is exactly what is staged.
            env = {**os.environ, "GIT_INDEX_FILE": str(copy)}
            staged = git(root, "write-tree", env=env).decode().strip()
            # An empty index has no stat cache, so every file is hashed from its bytes: an edit that
            # keeps a file's size and modification time still changes its id.
            env = {**os.environ, "GIT_INDEX_FILE": str(scratch)}
            git(root, "-c", "core.autocrlf=false", "add", "--all", "--", ".", env=env)
            # An ignore rule hides a path from `add --all` even when the real index tracks it;
            # those stay in the tree, hashed from their bytes like every other file.
            hidden = git(
                root, "ls-files", "-z", "--cached", "--ignored", "--exclude-standard"
            )
            for raw in filter(None, hidden.split(b"\0")):
                path = os.fsdecode(raw)
                if (root / path).is_file():
                    git(
                        root,
                        "-c",
                        "core.autocrlf=false",
                        "add",
                        "--force",
                        "--",
                        path,
                        env=env,
                    )
            tree = git(root, "write-tree", env=env).decode().strip()
        try:
            head = (
                git(root, "rev-parse", "--verify", "-q", "HEAD^{commit}")
                .decode()
                .strip()
            )
        except SnapshotError:
            head = EMPTY  # an unborn branch has no commit yet
        blobs: dict[str, str] = {}
        for record in filter(None, git(root, "ls-tree", "-r", "-z", tree).split(b"\0")):
            meta, _, raw = record.partition(b"\t")
            _mode, kind, oid = meta.split()
            if kind == b"blob":
                blobs[os.fsdecode(raw)] = oid.decode()
        return cls(tree, staged, head, blobs)

    def changed_since(self, earlier: Snapshot) -> set[str]:
        """Paths added, removed or edited between `earlier` and this snapshot."""
        return {
            path
            for path in self.blobs.keys() | earlier.blobs.keys()
            if self.blobs.get(path) != earlier.blobs.get(path)
        }
