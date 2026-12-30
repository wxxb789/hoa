"""The local fast gate: reuse passes for byte-identical inputs and run only the affected test files.

`check.py` without `--full`, outside CI, starts a `Fast` session:

1. `Snapshot.take` gives every file in the working tree a content id (one `git add` into an empty
   scratch index hashes every file's bytes; no size or modification time is trusted).
2. `affected.build` parses only Python files whose blob is not in the parse memo, so a warm run
   re-parses just the files that changed.
3. A pure check is keyed by the whole tree and the real index, or, when it declares `entry`
   scripts, by the content of everything those scripts can reach; a test file is keyed by the
   content of every file it can reach and the names of every path it can list (`affected.inputs`).
   Every key also carries the interpreter, the installed distributions, the keyed environment, and
   the private denylist the privacy check reads. A pass stored under the same key is reused; anything else runs.
4. Passes are stored only if a second snapshot after the run equals the first, so an edit made while
   the gate ran can never be recorded as passing.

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
import xml.etree.ElementTree as ElementTree
from collections.abc import Generator, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import affected
import gate_cache
from gate_cache import GateCache, blobs_key, digest
from snapshot import Snapshot, SnapshotError

_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from hoa_cli.harness.git_evidence import GitEvidenceError, batch_read_blobs  # noqa: E402

# Every check runs through the runner and its plumbing, so entry-keyed checks include them.
RUNNER = (".harness/check.py", ".harness/lib/")
DENYLIST_ENV = "HOA_PRIVACY_DENYLIST_FILE"
DEFAULT_DENYLIST = ".harness/local-privacy-denylist.txt"


@contextlib.contextmanager
def fresh_bytecode() -> Generator[None]:
    """Compile every module the gate run imports from the bytes on disk, here and in child processes.

    Python and pytest reuse a `.pyc` while its source keeps the size and the modification second it
    was compiled from, so a same-size edit within that second runs the old code, and a pass would be
    stored under the new bytes. The run reads and writes bytecode in an empty directory instead.
    (Modules imported before the run, such as the checkers, are already loaded.)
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


def environment(root: Path) -> str:
    """What every key shares: interpreter, installed distributions, keyed environment, denylist."""
    dists = sorted(
        f"{d.metadata['Name']}=={d.version}" for d in importlib.metadata.distributions()
    )
    # The private denylist is gitignored (or outside the tree), so the snapshot cannot see it.
    configured = os.environ.get(DENYLIST_ENV, "").strip()
    denylist = Path(configured).expanduser() if configured else root / DEFAULT_DENYLIST
    if not denylist.is_absolute():
        denylist = root / denylist
    return digest(
        [gate_cache.environment_key(), *dists, f"denylist={_file_digest(denylist)}"]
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
        return cls(root, snap, cache, environment(root), graph)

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
        """Store the run's passes if the tree did not change while it ran; False if it did."""
        try:
            after = Snapshot.take(self.root)
        except SnapshotError, OSError, subprocess.TimeoutExpired:
            return False
        if (after.tree, after.staged) != (self.snapshot.tree, self.snapshot.staged):
            return False
        for key, detail in self.pending:
            self.cache.record(key, detail)
        return True


def passed_files(report: Path, files: Iterable[str], *, run_passed: bool) -> list[str]:
    """The test `files` that passed in `report`, the JUnit file of one finished pytest run.

    A file with a failure or error never passes. When the whole run passed, every file passed,
    including a `test_*.py` that defines no pytest cases (a standalone script such as the verdict
    matrix); otherwise a file passes only when it ran at least one case.
    """
    files = list(files)
    try:
        cases = list(ElementTree.parse(report).getroot().iter("testcase"))
    except OSError, ElementTree.ParseError:
        return files if run_passed else []
    ran: set[str] = set()
    bad: set[str] = set()
    for case in cases:
        name = (case.get("file") or "").replace("\\", "/")
        ran.add(name)
        if case.find("failure") is not None or case.find("error") is not None:
            bad.add(name)
    if run_passed:
        return [f for f in files if f not in bad]
    # pytest names the file that defines a case, which is not always the file that ran it (an
    # inherited `test_*` method). A failure outside `files` cannot be attributed, so nothing passes.
    if bad - set(files):
        return []
    return [f for f in files if f in ran and f not in bad]
