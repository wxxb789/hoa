"""The local fast gate reuses a pass only for byte-identical inputs and re-runs exactly what changed.

Each case builds a small git repository with a source module, a test that imports it, an unrelated
test, and a pure check that counts its runs, then drives `check.main` the way a developer does.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import py_compile
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import check  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]

import affected  # noqa: E402  # the module object the gate reads, on the path check.py sets
from gate_cache import GateCache  # noqa: E402
from lib.result import CheckContext, CheckResult, CheckSpec  # noqa: E402
from lib.snapshot import Snapshot  # noqa: E402

FILES = {
    "pkg/mod.py": "def value() -> int:\n    return 1\n",
    "pkg/other.py": "def other() -> int:\n    return 2\n",
    "tests/test_mod.py": "from pkg.mod import value\n\n\ndef test_value() -> None:\n    assert value() == 1\n",
    "tests/test_other.py": "from pkg.other import other\n\n\ndef test_other() -> None:\n    assert other() == 2\n",
    "docs/notes.md": "notes\n",
    ".harness/pytest/plugin.py": "",
    "pytest.ini": "[pytest]\npythonpath = .\n",
    ".gitignore": "__pycache__/\n.pytest_cache/\n",
}


def git(root: Path, *argv: str) -> None:
    subprocess.run(["git", "-C", str(root), *argv], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "repo"
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    git(root, "init", "-q", "--template=")
    git(root, "config", "core.autocrlf", "false")
    git(root, "add", "-A")
    git(
        root,
        "-c",
        "user.name=T",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-qm",
        "init",
    )
    for name in ("CI", "GITHUB_EVENT_NAME", "PR_BASE_SHA", "PR_HEAD_SHA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOA_CHECK_CACHE_DIR", str(tmp_path / "cache"))
    yield root


def registry(runs: list[str]) -> tuple[CheckSpec, ...]:
    def counted(ctx: CheckContext) -> CheckResult:
        runs.append("pure")
        return CheckResult("PASS", "pure ok")

    def docs_only(ctx: CheckContext) -> CheckResult:
        runs.append("entry")
        return CheckResult("PASS", "entry ok")

    def impure(ctx: CheckContext) -> CheckResult:
        runs.append("impure")
        return CheckResult("PASS", "impure ok")

    return (
        CheckSpec("pure", "Pure", "core", counted, pure=True),
        CheckSpec(
            "entry", "Entry", "core", docs_only, pure=True, entry=("pkg/other.py",)
        ),
        CheckSpec("impure", "Impure", "core", impure),
        CheckSpec(
            "tests",
            "Tests",
            "core",
            check._pytest(("tests",), parallel=False),
            tests=("tests",),
        ),
        CheckSpec("ci-only", "CI only", "core", impure, scope="ci", ci_reason="slow"),
    )


def gate(root: Path, runs: list[str], *argv: str) -> dict[str, dict[str, object]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        rc = check.main(["--json", *argv], checks=registry(runs), root=root)
    data = json.loads(out.getvalue())
    assert rc == (0 if data["ok"] else 1)
    return {c["id"]: c for c in data["checks"]}


def ran(checks: dict[str, dict[str, object]]) -> set[str]:
    """Checks that did work this run (not reused, not skipped as unaffected)."""
    return {
        cid
        for cid, c in checks.items()
        if "unchanged" not in str(c["detail"]) and "no affected" not in str(c["detail"])
    }


def test_warm_run_reuses_every_pass_and_runs_only_impure_checks(repo: Path) -> None:
    runs: list[str] = []
    cold = gate(repo, runs)
    assert ran(cold) == {"pure", "entry", "impure", "tests"}
    assert "2 of 2 test files affected" in str(cold["tests"]["detail"])
    assert "ci-only" not in cold
    runs.clear()
    warm = gate(repo, runs)
    assert runs == ["impure"]
    assert ran(warm) == {"impure"}


@pytest.mark.parametrize(
    ("edit", "expected", "tests_rerun"),
    [
        # A source file: the whole-tree check, its importing test, and nothing that cannot see it.
        ("pkg/mod.py", {"pure", "impure", "tests"}, "1 of 2"),
        # A file the entry script reaches: the entry-keyed check re-runs too.
        ("pkg/other.py", {"pure", "entry", "impure", "tests"}, "1 of 2"),
        # A file no test reaches: only the whole-tree check.
        ("docs/notes.md", {"pure", "impure"}, None),
        # A test file: only that test.
        ("tests/test_other.py", {"pure", "impure", "tests"}, "1 of 2"),
        # pytest's configuration: every test below it.
        ("pytest.ini", {"pure", "impure", "tests"}, "2 of 2"),
        # A plugin pytest.ini loads by name, which no import shows: every test below it.
        (".harness/pytest/plugin.py", {"pure", "impure", "tests"}, "2 of 2"),
    ],
)
def test_an_edit_reruns_exactly_the_entries_whose_inputs_include_it(
    repo: Path, edit: str, expected: set[str], tests_rerun: str | None
) -> None:
    runs: list[str] = []
    gate(repo, runs)
    path = repo / edit
    original = path.read_bytes()
    path.write_bytes(original + b"\n# edited\n")
    edited = gate(repo, runs)
    assert ran(edited) == expected
    if tests_rerun:
        assert f"{tests_rerun} test files affected" in str(edited["tests"]["detail"])
    # Restoring the bytes restores the keys: the earlier passes are reused again.
    path.write_bytes(original)
    assert ran(gate(repo, runs)) == {"impure"}


def test_untracked_and_staged_changes_count_and_failures_are_never_stored(
    repo: Path,
) -> None:
    runs: list[str] = []
    target = repo / "pkg" / "mod.py"
    # A `.pyc` is accepted while its source keeps the same size and whole-second mtime, so the edit
    # below would run the old bytecode from the first run unless the gate compiles from the source.
    stamp = int(time.time()) - 60
    os.utime(target, (stamp, stamp))
    gate(repo, runs)
    (repo / "pkg" / "new.py").write_bytes(b"X = 1\n")  # untracked, not ignored
    assert "pure" in ran(gate(repo, runs))
    git(
        repo, "add", "pkg/new.py"
    )  # staging alone changes the index the EOL check reads
    assert "pure" in ran(gate(repo, runs))
    target.write_bytes(
        b"def value() -> int:\n    return 2\n"
    )  # same size as the first body
    os.utime(target, (stamp, stamp))
    failed = gate(repo, runs)
    assert failed["tests"]["status"] == "FAIL"
    assert "1 of 2 test files affected" not in str(failed["tests"]["detail"])
    runs.clear()
    gate(repo, runs)
    assert runs == ["impure"], "passes recorded during a failing run are reused"
    again = gate(repo, runs)
    assert again["tests"]["status"] == "FAIL", (
        "a failing test file is never reused as passing"
    )


def test_a_same_size_rewrite_within_the_same_second_runs_the_new_bytes(
    repo: Path,
) -> None:
    gate(repo, [])  # the pytest child compiles pkg/mod.py
    path = repo / "pkg" / "mod.py"
    before = path.stat()
    path.write_bytes(path.read_bytes().replace(b"return 1", b"return 2"))
    # Same size and modification time: a bytecode cache would still match the old source.
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert gate(repo, [])["tests"]["status"] == "FAIL"


def test_environment_that_steers_pytest_is_part_of_the_key(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = b"\n\ndef test_broken() -> None:\n    assert False\n"
    path = repo / "tests" / "test_other.py"
    path.write_bytes(path.read_bytes() + broken)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k 'not broken'")
    assert gate(repo, [])["tests"]["status"] == "PASS"
    monkeypatch.delenv("PYTEST_ADDOPTS")
    assert gate(repo, [])["tests"]["status"] == "FAIL"


def test_a_failing_run_stores_no_pass_even_for_a_file_whose_cases_passed(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cases run in name order across files, and `-x` stops at the first failure: test_a.py has passed
    # test_1 and not yet run test_3 when test_b.py's test_2 fails.
    for rel, text in {
        "tests/conftest.py": "def pytest_collection_modifyitems(items):\n    items.sort(key=lambda i: i.name)\n",
        "tests/test_a.py": "def test_1() -> None:\n    pass\n\n\ndef test_3() -> None:\n    assert False\n",
        "tests/test_b.py": "def test_2() -> None:\n    assert False\n",
    }.items():
        (repo / rel).write_bytes(text.encode())
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    assert gate(repo, [])["tests"]["status"] == "FAIL"
    (repo / "tests" / "test_b.py").write_bytes(b"def test_2() -> None:\n    pass\n")
    assert gate(repo, [])["tests"]["status"] == "FAIL", "test_a.py's test_3 never ran"


def test_a_test_file_that_defines_no_cases_passes_when_it_is_the_only_one_affected(
    repo: Path,
) -> None:
    # A script that its own check runs, like the verdict matrix.
    script = repo / "tests" / "test_script.py"
    script.write_bytes(b'"""pytest collects nothing here."""\n')
    gate(repo, [])
    script.write_bytes(script.read_bytes() + b"# edited\n")
    tests = gate(repo, [])["tests"]
    assert tests["status"] == "PASS", tests
    assert "1 of 3 test files affected" in str(tests["detail"])


@pytest.mark.parametrize(
    ("table", "owner", "pattern", "change", "reruns"),
    [
        # A file in a test's closure reads a tree: editing a file in it re-runs the test.
        ("SCANS", "pkg/other.py", "docs/**", "docs/notes.md", True),
        # A test lists a tree: adding a file re-runs it, editing one does not.
        ("LISTS", "tests/test_other.py", "docs/*", "docs/new.md", True),
        ("LISTS", "tests/test_other.py", "docs/*", "docs/notes.md", False),
    ],
)
def test_trees_a_test_reads_or_lists_are_inputs(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    table: str,
    owner: str,
    pattern: str,
    change: str,
    reruns: bool,
) -> None:
    monkeypatch.setitem(getattr(affected, table), owner, (pattern,))
    gate(repo, [])
    (repo / change).write_bytes(b"changed\n")
    detail = str(gate(repo, [])["tests"]["detail"])
    assert ("1 of 2 test files affected" in detail) is reruns


def test_the_parse_memo_is_not_reused_once_the_rules_that_wrote_it_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = GateCache(tmp_path / "cache")
    parsed: dict[str, affected.Refs | None] = {"pkg/mod.py:1": (["os"], ["mod.py"])}
    cache.save_refs(parsed)
    assert cache.load_refs() == parsed
    changed = tmp_path / "affected.py"
    changed.write_bytes(Path(affected.__file__).read_bytes() + b"# a new rule\n")
    monkeypatch.setattr(affected, "__file__", str(changed))
    assert GateCache(tmp_path / "cache").load_refs() == {}


def test_the_gate_imports_its_checkers_from_their_bytes_not_a_matching_stale_pyc(
    tmp_path: Path,
) -> None:
    # Bytecode compiled from other code but stamped with the checker's size and modification second,
    # in the bytecode directory the gate is started with: Python would load it as current.
    source = HARNESS_DIR / "checks" / "check_file_size.py"
    stat = source.stat()
    body = b"raise SystemExit('stale bytecode ran')\n"
    stale = tmp_path / "stale.py"
    stale.write_bytes(body + b"#" * (stat.st_size - len(body) - 1) + b"\n")
    os.utime(stale, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    prefix = tmp_path / "pyc"
    saved, sys.pycache_prefix = sys.pycache_prefix, str(prefix)
    try:
        cfile = importlib.util.cache_from_source(str(source))
    finally:
        sys.pycache_prefix = saved
    py_compile.compile(
        str(stale),
        cfile=cfile,
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
    )
    run = subprocess.run(
        [sys.executable, str(HARNESS_DIR / "check.py"), "--list"],
        env={
            **os.environ,
            "PYTHONPYCACHEPREFIX": str(prefix),
            "HOA_CHECK_CACHE_DIR": "",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert run.returncode == 0, run.stderr


def test_editing_a_checker_reruns_its_entries(repo: Path) -> None:
    runs: list[str] = []
    gate(repo, runs)
    (repo / ".harness").mkdir(exist_ok=True)
    (repo / ".harness" / "check.py").write_bytes(
        b"# the runner is an input of entry-keyed checks\n"
    )
    assert ran(gate(repo, runs)) >= {"pure", "entry"}


def test_full_and_ci_run_everything_and_never_touch_the_cache(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []
    gate(repo, runs)
    full = gate(repo, runs, "--full")
    assert ran(full) == {"pure", "entry", "impure", "tests", "ci-only"}
    monkeypatch.setenv("CI", "true")
    assert ran(gate(repo, runs)) == {"pure", "entry", "impure", "tests", "ci-only"}
    monkeypatch.delenv("CI")
    monkeypatch.setenv("HOA_CHECK_CACHE_DIR", "")
    assert ran(gate(repo, runs)) == {"pure", "entry", "impure", "tests"}


def test_a_file_id_is_its_bytes_on_disk_whatever_git_attributes_would_convert(
    repo: Path,
) -> None:
    (repo / ".gitattributes").write_bytes(b"*.py text eol=lf\n")
    path = repo / "pkg" / "mod.py"
    before = Snapshot.take(repo).blobs["pkg/mod.py"]
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert Snapshot.take(repo).blobs["pkg/mod.py"] != before


def test_a_run_that_scans_history_keys_on_the_commits_it_scans(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("PR_BASE_SHA", base)
    runs: list[str] = []
    gate(repo, runs)
    # Add a file in one commit and remove it in the next: the tree and the index are as they were,
    # but the history the privacy check scans now holds the file.
    leak = repo / "docs" / "leak.md"
    leak.write_bytes(b"token\n")
    for argv in (("add", "docs/leak.md"), ("rm", "-q", "docs/leak.md")):
        git(repo, *argv)
        git(
            repo,
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "step",
        )
    runs.clear()
    gate(repo, runs)
    assert "pure" in runs


def test_a_tracked_file_an_ignore_rule_matches_stays_in_the_snapshot(
    repo: Path,
) -> None:
    hidden = repo / "tests" / "test_hidden.py"
    hidden.write_bytes(b"def test_hidden() -> None:\n    assert True\n")
    (repo / ".gitignore").write_bytes(b"tests/test_hidden.py\n")
    git(repo, "add", "--force", "tests/test_hidden.py", ".gitignore")
    before = Snapshot.take(repo).blobs
    assert "tests/test_hidden.py" in before
    hidden.write_bytes(b"def test_hidden() -> None:\n    assert False\n")
    assert (
        Snapshot.take(repo).blobs["tests/test_hidden.py"]
        != before["tests/test_hidden.py"]
    )
    (repo / "tests" / "untracked.py").write_bytes(b"X = 1\n")
    (repo / ".gitignore").write_bytes(b"tests/test_hidden.py\ntests/untracked.py\n")
    assert "tests/untracked.py" not in Snapshot.take(repo).blobs


def test_the_wheel_test_reads_the_package_and_the_bundled_base_skills() -> None:
    reads = affected.SCANS[".harness/tests/test_wheel_packaging.py"]
    for path in ("pyproject.toml", "src/hoa_cli/cli.py", "skills/change-delivery/gdd/SKILL.md"):
        assert any(Path(path).full_match(glob) for glob in reads), path
