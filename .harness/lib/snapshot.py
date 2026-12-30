"""Content addresses of the working tree, read once per gate run.

`Snapshot.take(root)` lists the whole working tree (tracked plus untracked, non-ignored files) in a
throwaway index, gives every file the id of its bytes on disk, and writes the index as a tree. Git
then gives every directory a content id too: the same bytes always give the same id, and any change
to a file changes the id of every directory above it. The real index and the working tree are never
touched.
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
REGULAR = (b"100644", b"100755")


class SnapshotError(Exception):
    """Git could not produce a content address for the working tree."""


def git(
    root: Path, *argv: str, env: dict[str, str] | None = None, input: bytes = b""
) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(root), *argv],
        input=input,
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


def _add(root: Path, env: dict[str, str], paths: list[bytes], *flags: str) -> None:
    """`git add` exactly `paths` (no glob expansion), however many there are, in one process."""
    if paths:
        pathspec = ("--pathspec-from-file=-", "--pathspec-file-nul")
        git(
            root,
            "--literal-pathspecs",
            "add",
            *flags,
            *pathspec,
            env=env,
            input=b"\0".join(paths),
        )


def _line(path: bytes) -> bytes:
    """`path` as one `hash-object --stdin-paths` line, C-quoted when it holds a quote or control byte."""
    if not any(c < 0x20 or c in b'"\\' for c in path):
        return path + b"\n"
    return (
        b'"'
        + b"".join(
            b"\\%03o" % c if c < 0x20 or c in b'"\\' else bytes([c]) for c in path
        )
        + b'"\n'
    )


@dataclass(frozen=True)
class Snapshot:
    """The working tree as content ids.

    `tree` covers every tracked and untracked non-ignored file with its bytes on disk. `staged` is
    the tree of the real index, which the EOL check reads. `head` is the commit the tree sits on;
    a run that scans history keys on it (`fastgate.history`). `blobs` maps each file to its blob id.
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
            # Git only lists the files: an intent-to-add entry holds a path and its mode, no content.
            env = {**os.environ, "GIT_INDEX_FILE": str(scratch)}
            git(root, "add", "--intent-to-add", "--all", "--", ".", env=env)
            # An ignore rule hides a path from `add --all` even when the real index tracks it;
            # those stay in the tree like every other file.
            hidden = git(
                root, "ls-files", "-z", "--cached", "--ignored", "--exclude-standard"
            )
            _add(
                root,
                env,
                [
                    p
                    for p in hidden.split(b"\0")
                    if p and (root / os.fsdecode(p)).is_file()
                ],
                "--intent-to-add",
                "--force",
            )
            entries = [
                (meta.split()[0], path)
                for meta, _, path in (
                    record.partition(b"\t")
                    for record in git(root, "ls-files", "-z", "-s", env=env).split(
                        b"\0"
                    )
                    if record
                )
            ]
            # A file's id is the hash of its bytes on disk, read once, with no end-of-line
            # conversion or clean filter that git attributes would apply on `git add`. An empty
            # index has no stat cache, so an edit that keeps size and modification time counts.
            files = [(m, p) for m, p in entries if m in REGULAR]
            oids = git(
                root,
                "hash-object",
                "--no-filters",
                "-w",
                "--stdin-paths",
                input=b"".join(_line(p) for _, p in files),
            ).split()
            if len(oids) != len(files):
                raise SnapshotError(
                    f"hash-object gave {len(oids)} ids for {len(files)} files"
                )
            info = b"".join(
                b"%s %s\t%s\0" % (m, o, p) for (m, p), o in zip(files, oids)
            )
            git(root, "update-index", "-z", "--index-info", env=env, input=info)
            # A symlink's blob is its target and a nested repository's entry is its commit; git
            # passes neither through a filter.
            _add(root, env, [p for m, p in entries if m not in REGULAR], "--force")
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
        listed = 0
        for record in filter(None, git(root, "ls-tree", "-r", "-z", tree).split(b"\0")):
            meta, _, raw = record.partition(b"\t")
            _mode, kind, oid = meta.split()
            listed += 1
            if kind == b"blob":
                blobs[os.fsdecode(raw)] = oid.decode()
        # `write-tree` leaves out an entry still marked intent-to-add, which would hide that file.
        if listed != len(entries):
            raise SnapshotError(
                f"the tree holds {listed} of {len(entries)} listed paths"
            )
        return cls(tree, staged, head, blobs)

    def changed_since(self, earlier: Snapshot) -> set[str]:
        """Paths added, removed or edited between `earlier` and this snapshot."""
        return {
            path
            for path in self.blobs.keys() | earlier.blobs.keys()
            if self.blobs.get(path) != earlier.blobs.get(path)
        }
