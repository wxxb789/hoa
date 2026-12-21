"""Public Challenge contracts and a 40-case synthetic regression suite, not feasibility evidence."""

from __future__ import annotations

import importlib.util
import json
import shlex
import subprocess
import sys
import textwrap
from difflib import unified_diff
from pathlib import Path

import pytest

from hoa_cli.cli import main as hoa_main

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "challenge"
SCRIPT = ROOT / ".harness" / "shared" / "challenge.py"
PYTEST = shlex.join([sys.executable, "-m", "pytest", "-q", "tests"])
REGRESSION_FIXTURES = FIXTURES / "synthetic_control_suite.json"
REGRESSION_SUITE = json.loads(REGRESSION_FIXTURES.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def challenge():
    spec = importlib.util.spec_from_file_location("challenge_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules[spec.name]


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    ).stdout.decode().strip()


def write(repo, name, source):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8", newline="\n")
    return path


def init(repo):
    repo.mkdir()
    git(repo, "init", "-q", "--template=")
    git(repo, "config", "user.name", "Example Test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "core.autocrlf", "false")


def commit(repo, message):
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def patch_text(before, after):
    return "".join(unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        "a/subject.py",
        "b/subject.py",
    ))


BEFORE = "def under_limit(x):\n    return x <= 3\n"
CLEAN = "def under_limit(x):\n    return x < 4\n"
OLD_ORACLE = "from subject import under_limit\n\ndef test_cap():\n    assert under_limit(3) is True\n"
WEAK_ORACLE = "from subject import under_limit\n\ndef test_cap():\n    assert isinstance(under_limit(3), bool)\n"


def comparison_repo(tmp_path, new_oracle, *, clean=CLEAN):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", BEFORE)
    write(repo, "tests/test_cap.py", OLD_ORACLE)
    base = commit(repo, "old oracle and implementation")
    write(repo, "subject.py", clean)
    write(repo, "tests/test_cap.py", new_oracle)
    head = commit(repo, "new oracle and clean implementation")
    return repo, base, head


def test_auto_challenge_finds_and_replays_counterexample(tmp_path, challenge, capsys):
    repo, base, head = comparison_repo(tmp_path, WEAK_ORACLE)
    write(repo, "local.txt", "untracked input that must not be copied\n")
    write(repo, "subject.py", "local uncommitted contents\n")
    status = git(repo, "status", "--porcelain")
    worktrees = git(repo, "worktree", "list", "--porcelain")
    cli = [
        "--repo", str(repo), "--base", base, "--head", head,
        "--old-cmd", PYTEST, "--new-cmd", PYTEST,
    ]
    assert hoa_main(["harness", "challenge", *cli]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "WEAKENED"
    for field in ("fault_id", "fault_patch", "old_cmd", "new_cmd", "old_failure_excerpt", "new_output"):
        assert report[field], field
    patch = write(tmp_path, "replay.diff", report["fault_patch"])
    assert challenge.main([*cli, "--fault-patch", str(patch)]) == 1
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "WEAKENED"
    assert replay["fault_patch"] == report["fault_patch"]
    assert git(repo, "status", "--porcelain") == status
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "worktree", "list", "--porcelain") == worktrees
    assert (repo / "subject.py").read_text(encoding="utf-8") == "local uncommitted contents\n"


@pytest.mark.parametrize(
    ("oracle", "clean", "fault", "exit_code", "verdict", "diagnostic"),
    [
        (OLD_ORACLE.replace("test_cap", "test_inclusive_cap"), CLEAN,
         "def under_limit(x):\n    return x < 3\n", 0, "PRESERVED", ""),
        (OLD_ORACLE.replace("under_limit", "is_allowed"), CLEAN.replace("under_limit", "is_allowed"),
         "def is_allowed(x):\n    return x < 3\n", 4, "INCONCLUSIVE_CONTRACT_CHANGE", "under_limit"),
        ("# No tests.\n", CLEAN,
         "def under_limit(x):\n    return x < 3\n", 2, "INVALID_ORACLE", ""),
        ("import pytest\n\n@pytest.mark.skip\ndef test_cap():\n    pass\n", CLEAN,
         "def under_limit(x):\n    return x < 3\n", 2, "INVALID_ORACLE", ""),
        (OLD_ORACLE, CLEAN, "def under_limit(x):\n    return (\n", 2, "INVALID_FAULT", "SyntaxError"),
        (OLD_ORACLE, CLEAN, "def under_limit(x):\n    missing_runtime_symbol()\n", 2,
         "INVALID_FAULT", "NameError"),
        (WEAK_ORACLE.replace("assert isinstance(under_limit(3), bool)",
                             "if not under_limit(3):\n        raise ValueError('not an assertion')"),
         CLEAN, "def under_limit(x):\n    return x < 3\n", 2, "INVALID_FAULT", "ValueError"),
        (OLD_ORACLE, CLEAN, "def under_limit(x):\n    while True: pass\n", 2, "INVALID_FAULT", "timeout"),
    ],
    ids=["preserved", "changed-contract", "zero-tests", "all-skipped", "syntax-error", "runtime-error",
         "fault-new-runtime-error", "timeout"],
)
def test_cli_truth_table(tmp_path, challenge, capsys, oracle, clean, fault, exit_code, verdict, diagnostic):
    repo, base, head = comparison_repo(tmp_path, oracle, clean=clean)
    patch = write(tmp_path, "fault.diff", patch_text(clean, fault))
    result = challenge.main([
        "--repo", str(repo), "--base", base, "--head", head,
        "--old-cmd", PYTEST, "--new-cmd", PYTEST,
        "--fault-patch", str(patch), "--timeout", "3" if diagnostic == "timeout" else "15",
    ])
    out = capsys.readouterr().out
    assert result == exit_code, out
    assert json.loads(out)["status"] == verdict
    assert diagnostic.lower() in out.lower()


def test_new_only_tests_cannot_supply_old_oracle(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    other = "\ndef label():\n    return 'active'\n"
    write(repo, "subject.py", BEFORE + other)
    write(repo, "tests/test_old.py", "from subject import label\n\ndef test_label():\n    assert label() == 'active'\n")
    base = commit(repo, "old test cannot catch the cap fault")
    write(repo, "subject.py", CLEAN + other)
    write(repo, "tests/test_new.py", OLD_ORACLE)
    head = commit(repo, "new test catches the cap fault")
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=PYTEST,
                                     max_faults=1, target_files=["subject.py"])
    assert report["status"] == "INVALID_FAULT"


def test_explicit_fault_cannot_supply_its_own_assertion(tmp_path, challenge):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE)
    patch = write(tmp_path, "oracle.diff", "".join(unified_diff(
        OLD_ORACLE.splitlines(keepends=True),
        OLD_ORACLE.replace("is True", "is False").splitlines(keepends=True),
        "a/tests/test_cap.py", "b/tests/test_cap.py",
    )))
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=PYTEST,
                                     fault_patch=patch)
    assert report["status"] == "INVALID_FAULT"


def _control_subject(cases, fault=None):
    return "\n".join(
        f"def {case['id']}(x):\n" + textwrap.indent(
            case["fault" if case["id"] == fault else "clean"] + "\n", "    "
        )
        for case in cases
    )


CONTROL_CONTRACT = """\
import json
from pathlib import Path

import subject

CASES = {case['id']: case for case in json.loads(
    Path(__file__).with_name('cases.json').read_text(encoding='utf-8')
)['cases']}


def observe(name):
    case = CASES[name]
    value = getattr(subject, name)(case['input'])
    assert value == case['expected']
"""


@pytest.fixture(scope="module")
def regression_checkout(tmp_path_factory):
    cases = REGRESSION_SUITE["cases"]
    assert REGRESSION_SUITE["suite"] == "regression_suite"
    assert REGRESSION_SUITE["evidence_class"] == "synthetic_regression_fixture"
    assert len(cases) == 20
    repo = tmp_path_factory.mktemp("regression") / "source"
    init(repo)
    source = _control_subject(cases)
    write(repo, "subject.py", source)
    write(repo, "control_bank/__init__.py", "")
    write(repo, "control_bank/cases.json", REGRESSION_FIXTURES.read_text(encoding="utf-8"))
    write(repo, "control_bank/synthetic_runner.py", (FIXTURES / "synthetic_runner.py").read_text(encoding="utf-8"))
    oracle = "control_bank/contract.py"  # Not discoverable by pytest conventions.
    write(repo, oracle, CONTROL_CONTRACT)
    base = commit(repo, "strict assertions")
    write(repo, oracle, CONTROL_CONTRACT.replace(
        "value == case['expected']", "value in (case['expected'], case['alternate'])",
    ))
    weak_head = commit(repo, "loosen each assertion to also accept its counterexample")
    write(repo, oracle, CONTROL_CONTRACT.replace(
        "assert value == case['expected']", "expected = case['expected']\n    assert expected == value",
    ))
    clean_head = commit(repo, "refactor assertions without weakening them")
    return repo, base, {"weak": weak_head, "clean": clean_head}, source, oracle


@pytest.mark.parametrize("case", REGRESSION_SUITE["cases"], ids=lambda case: case["id"])
@pytest.mark.parametrize(("label", "expected"), [("weak", "WEAKENED"), ("clean", "PRESERVED")], ids=["weak", "clean"])
def test_synthetic_regression_suite(tmp_path, challenge, regression_checkout, case, label, expected):
    repo, base, heads, source, oracle = regression_checkout
    name = case["id"]
    patch = write(tmp_path, "fault.diff", patch_text(source, _control_subject(REGRESSION_SUITE["cases"], name)))
    command = shlex.join([sys.executable, "-m", "control_bank.synthetic_runner", name, "{junit}"])
    report = challenge.run_challenge(repo, base, heads[label], old_cmd=command, new_cmd=command,
                                     fault_patch=patch, oracle_files=[oracle])
    assert report["status"] == expected, report


def test_trial_rejects_synthetic_regression_fixtures(challenge, capsys):
    result = challenge.main(["--trial-manifest", str(REGRESSION_FIXTURES)])
    output = capsys.readouterr()
    assert result == 2 and not output.out
    assert "synthetic regression fixtures are not trial cases" in output.err


def test_trial_keeps_missing_checkout_and_commit_out_of_results(tmp_path, capsys):
    checkout = tmp_path / "shallow"
    init(checkout)
    manifest = FIXTURES / "pinned_trial_manifest.json"
    for flags, reason in [([], "checkout not supplied"),
                          (["--trial-checkout", f"wxxb789/hoa={checkout}"], "pinned commit not available")]:
        assert hoa_main(["harness", "challenge", "--trial-manifest", str(manifest), *flags]) == 0
        output = capsys.readouterr()
        report = json.loads(output.out)
        assert report["evidence_class"] == "public_commit_trial"
        assert report["median_seconds"] is None
        assert report["unavailable_external"] == len(report["cases"]) >= 2
        assert all(report[key] == 0 for key in ("executed", "weakened_detected", "clean_false_blocks", "inconclusive"))
        assert all(row["status"] == "UNAVAILABLE_EXTERNAL" and reason in row["reason"] for row in report["cases"])
