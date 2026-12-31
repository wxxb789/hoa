"""The local fast gate: reuse passes for byte-identical inputs and run only the affected test files.

`check.py` without `--full`, outside CI, starts a `Fast` session:

1. `Snapshot.take` gives every file in the working tree the content id of its bytes on disk (one
   `git hash-object --no-filters` over every file; no size, modification time or git attribute
   conversion is trusted).
2. `affected.build` parses only Python files whose blob is not in the parse memo, so a warm run
   re-parses just the files that changed. A change to `affected.py` starts a new memo.
3. A pure check is keyed by the whole tree and the real index, or, when it declares `entry`
   scripts, by the content of everything those scripts can reach; a test file is keyed by the
   content of every file it can reach and the names of every path it can list (`affected.inputs`).
   Every key also carries the interpreter, the installed distributions, the keyed environment, the
   private denylist the privacy check reads, and, when the run sets history bounds, the commits they
   resolve to. A pass stored under the same key is reused; anything else runs.
4. Passes are stored only if a second snapshot after the run equals the first, so an edit or commit
   made while the gate ran can never be recorded as passing.

CI and `--full` never start a session: they run every check and every test file.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import os
import subprocess
import sys
import tempfile
from collections.abc import Generator, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import affected
import gate_cache
from gate_cache import GateCache, blobs_key, digest
from snapshot import Snapshot, SnapshotError, git

_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from hoa_cli.harness.git_evidence import GitEvidenceError, batch_read_blobs  # noqa: E402

# Every check runs through the runner and its plumbing, so entry-keyed checks include them.
RUNNER = (".harness/check.py", ".harness/lib/")
DENYLIST_ENV = "HOA_PRIVACY_DENYLIST_FILE"
DEFAULT_DENYLIST = ".harness/local-privacy-denylist.txt"
# The history bounds the privacy and annotation-debt checks read; HEAD is the default upper bound.
HISTORY_ENV = ("PR_BASE_SHA", "PR_HEAD_SHA", "PUSH_BEFORE", "PUSH_AFTER")


@contextlib.contextmanager
def fresh_bytecode() -> Generator[None]:
    """Compile every module the gate run imports from the bytes on disk, here and in child processes.

    Python and pytest reuse a `.pyc` while its source keeps the size and the modification second it
    was compiled from, so a same-size edit within that second runs the old code, and a pass would be
    stored under the new bytes. The run reads and writes bytecode in an empty directory instead.
    (`check.py` run as a script does the same for its own imports, before `main` starts.)
    """
    saved = sys.pycache_prefix, os.environ.get(gate_cache.PYCACHE_ENV)
    with tempfile.TemporaryDirectory(
        prefix="hoa-pyc-", ignore_cleanup_errors=True
    ) as prefix:
        sys.pycache_prefix = os.environ[gate_cache.PYCACHE_ENV] = prefix
        try:
            yield
        finally:
            sys.pycache_prefix = saved[0]
            if saved[1] is None:
                os.environ.pop(gate_cache.PYCACHE_ENV, None)
            else:
                os.environ[gate_cache.PYCACHE_ENV] = saved[1]


def _file_digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "-"


def history(root: Path, head: str) -> list[str]:
    """The commits this run's history bounds resolve to; nothing when it sets none (the usual case).

    The bounds' values are keyed with the environment, but a ref name moves, and the upper bound
    defaults to HEAD: the same tree can sit on new commits whose added blobs the privacy check scans.
    """
    bounds = {name: os.environ.get(name, "").strip() for name in HISTORY_ENV}
    if not any(bounds.values()):
        return []
    resolved = [f"HEAD={head}"]
    for name, rev in bounds.items():
        if rev:
            try:
                oid = git(root, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}")
            except SnapshotError:
                oid = b"-"
            resolved.append(f"{name}={oid.decode().strip()}")
    return resolved


def environment(root: Path, head: str) -> str:
    """What every key shares: interpreter, distributions, keyed environment, denylist, history."""
    dists = sorted(
        f"{d.metadata['Name']}=={d.version}" for d in importlib.metadata.distributions()
    )
    # The private denylist is gitignored (or outside the tree), so the snapshot cannot see it.
    configured = os.environ.get(DENYLIST_ENV, "").strip()
    denylist = Path(configured).expanduser() if configured else root / DEFAULT_DENYLIST
    if not denylist.is_absolute():
        denylist = root / denylist
    return digest(
        [
            gate_cache.environment_key(),
            *dists,
            f"denylist={_file_digest(denylist)}",
            *history(root, head),
        ]
    )


@dataclass
class Fast:
    root: Path
    snapshot: Snapshot
    cache: GateCache
    env: str
    graph: affected.Graph
    pending: list[tuple[str, str]] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)

    @classmethod
    def start(cls, root: Path) -> Fast | None:
        """A session for `root`, or None when the cache is off or git cannot address the tree."""
        directory = gate_cache.cache_dir()
        if directory is None:
            return None
        try:
            snap = Snapshot.take(root)
            cache = GateCache(directory)
            memo = cache.load_refs()
            wanted = {f"{p}:{b}": b for p, b in snap.blobs.items() if p.endswith(".py")}
            missing = {key: oid for key, oid in wanted.items() if key not in memo}
            blobs = batch_read_blobs(root, missing.values()) if missing else {}
            for key, oid in missing.items():
                memo[key] = affected.references(blobs[oid], key.rsplit(":", 1)[0])
            graph = affected.build(snap.blobs, snap.blobs, lambda _p: b"", memo)
            if missing:
                cache.save_refs({key: memo[key] for key in wanted})
        except SnapshotError, GitEvidenceError, OSError, subprocess.TimeoutExpired:
            return None
        return cls(root, snap, cache, environment(root, snap.head), graph)

    def check_key(self, check_id: str, entry: Sequence[str]) -> str:
        if not entry:
            return digest(
                [self.env, "check", check_id, self.snapshot.tree, self.snapshot.staged]
            )
        paths: set[str] = set()
        for script in entry:
            paths |= self.graph.closure(script)
        paths |= {
            p for p in self.snapshot.blobs if p == RUNNER[0] or p.startswith(RUNNER[1])
        }
        return digest(
            [self.env, "check", check_id, blobs_key(self.snapshot.blobs, paths)]
        )

    def test_key(self, test: str) -> str:
        read, listed = affected.inputs(self.graph, test)
        return digest(
            [
                self.env,
                "test",
                test,
                blobs_key(self.snapshot.blobs, read),
                digest(sorted(listed)),
            ]
        )

    def lookup(self, key: str, label: str) -> str | None:
        detail = self.cache.passed(key)
        if detail is not None:
            self.reused.append(label)
        return detail

    def stale_tests(self, targets: Sequence[str]) -> tuple[list[str], int]:
        """(test files under `targets` with no pass for their current inputs, test files under them)."""
        prefixes = tuple(t.rstrip("/") + "/" for t in targets)
        under = [t for t in self.graph.tests if t in targets or t.startswith(prefixes)]
        return [t for t in under if self.lookup(self.test_key(t), t) is None], len(
            under
        )

    def passed(self, key: str, detail: str) -> None:
        self.pending.append((key, detail))

    def passed_tests(self, tests: Iterable[str]) -> None:
        for test in tests:
            self.passed(self.test_key(test), "pytest passed")

    def commit(self) -> bool:
        """Store the run's passes if the tree, index and HEAD did not change while it ran."""
        try:
            after = Snapshot.take(self.root)
        except SnapshotError, OSError, subprocess.TimeoutExpired:
            return False
        before = self.snapshot
        if (after.tree, after.staged, after.head) != (
            before.tree,
            before.staged,
            before.head,
        ):
            return False
        for key, detail in self.pending:
            self.cache.record(key, detail)
        return True
