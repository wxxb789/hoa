"""Public Challenge contracts and a 40-case synthetic regression suite, not feasibility evidence."""

from __future__ import annotations

import importlib.util
import json
import os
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


def patch_text(before, after, path="subject.py"):
    return "".join(unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        f"a/{path}",
        f"b/{path}",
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
        ("# No tests.\n", CLEAN.replace("under_limit", "is_allowed"),
         "def is_allowed(x):\n    return x < 3\n", 4, "INCONCLUSIVE_CONTRACT_CHANGE", "NO_TESTS"),
        ("# No tests.\n", CLEAN,
         "def under_limit(x):\n    return x < 3\n", 4, "INCONCLUSIVE_CONTRACT_CHANGE", "NO_TESTS"),
        ("import pytest\n\n@pytest.mark.skip\ndef test_cap():\n    pass\n", CLEAN,
         "def under_limit(x):\n    return x < 3\n", 4, "INCONCLUSIVE_CONTRACT_CHANGE", "NO_TESTS"),
        (OLD_ORACLE.replace("is True", "is False"), CLEAN,
         "def under_limit(x):\n    return x < 3\n", 2, "INVALID_ORACLE", "ASSERTION_FAILURE"),
        (OLD_ORACLE, CLEAN, "def under_limit(x):\n    return (\n", 2, "INVALID_FAULT", "SyntaxError"),
        (OLD_ORACLE, CLEAN, "def under_limit(x):\n    missing_runtime_symbol()\n", 2,
         "INVALID_FAULT", "NameError"),
        (WEAK_ORACLE.replace("assert isinstance(under_limit(3), bool)",
                             "if not under_limit(3):\n        raise ValueError('not an assertion')"),
         CLEAN, "def under_limit(x):\n    return x < 3\n", 2, "INVALID_FAULT", "ValueError"),
        (OLD_ORACLE, CLEAN, "def under_limit(x):\n    while True: pass\n", 2, "INVALID_FAULT", "timeout"),
    ],
    ids=["preserved", "changed-contract", "broken-new-oracle", "zero-tests", "all-skipped", "head-oracle-failure", "syntax-error", "runtime-error",
         "fault-new-runtime-error", "timeout"],
)
def test_cli_truth_table(tmp_path, challenge, capsys, oracle, clean, fault, exit_code, verdict, diagnostic):
    repo, base, head = comparison_repo(tmp_path, oracle, clean=clean)
    patch = write(tmp_path, "fault.diff", patch_text(clean, fault))
    result = challenge.main([
        "--repo", str(repo), "--base", base, "--head", head,
        "--old-cmd", PYTEST, "--new-cmd", PYTEST,
        "--fault-patch", str(patch), "--timeout", "10" if diagnostic == "timeout" else "15",
    ])
    out = capsys.readouterr().out
    assert result == exit_code, out
    report = json.loads(out)
    assert report["status"] == verdict
    if exit_code == 4:
        assert report["cells"]["base_old"]["status"] == "PASS"
    if diagnostic == "timeout":
        assert report["cells"]["fault_old"]["status"] == report["cells"]["fault_new"]["status"] == "TIMEOUT"
    assert diagnostic.lower() in out.lower()


def test_nested_testing_helper_remains_head_production(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    limits = "src/product/testing/limits.py"
    write(repo, limits, BEFORE)
    write(repo, "tests/test_cap.py", OLD_ORACLE.replace("from subject", "from product.testing.limits"))
    base = commit(repo, "nested product helper")
    write(repo, limits, CLEAN)
    head = commit(repo, "equivalent production limits")

    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=PYTEST,
                                     max_faults=1, target_files=[limits])
    assert report["status"] == "PRESERVED", report


def test_test_helper_name_does_not_match_stdlib_import(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", "import json\n\n" + BEFORE)
    write(repo, "tests/test_cap.py", OLD_ORACLE)
    write(repo, "tests/json.py", "value = 'base'\n")
    base = commit(repo, "stdlib import and same-name test helper")
    write(repo, "subject.py", "import json\n\n" + CLEAN)
    write(repo, "tests/json.py", "value = 'head'\n")
    head = commit(repo, "change only the overlay helper and equivalent subject")

    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=PYTEST, target_files=["subject.py"])
    assert report["status"] == "PRESERVED", report


@pytest.mark.parametrize(("mode", "statement"), [
    ("pattern", "from product.testing.test_limits import under_limit\n"),
    ("oracle", "from .testing.limits import under_limit\n"),
    ("runner", "from .testing import limits\nunder_limit = limits.under_limit\n"),
    ("transitive", "from bridge import under_limit\n"),
])
def test_production_cannot_import_changed_overlay(tmp_path, challenge, mode, statement):
    repo = tmp_path / "source"
    init(repo)
    module = "test_limits" if mode == "pattern" else "limits"
    limits = f"src/product/testing/{module}.py"
    write(repo, limits, BEFORE)
    write(repo, "src/product/service.py", statement)
    write(repo, "tests/test_cap.py", OLD_ORACLE.replace("from subject", "from product.service"))
    if mode == "transitive":
        write(repo, "tests/bridge.py", "from product.testing.limits import under_limit\n")
    base = commit(repo, "production imports an oracle candidate")
    write(repo, limits, CLEAN)
    head = commit(repo, "changed overlay candidate")

    oracle_files = [limits] if mode in {"oracle", "transitive"} else []
    old_cmd = [sys.executable, "-m", "product.testing.limits"] if mode == "runner" else PYTEST
    report = challenge.run_challenge(repo, base, head, old_cmd=old_cmd, new_cmd=PYTEST, oracle_files=oracle_files)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert "src/product/service.py imports changed test overlay file " + limits in report["reason"]
    assert report["cells"] == {}


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "traversal"])
def test_junit_option_cannot_write_to_caller_checkout(tmp_path, challenge, monkeypatch, relative):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE)
    output = repo / "out.xml"
    monkeypatch.setattr(challenge.tempfile, "tempdir", str(tmp_path))
    destination = os.path.relpath(output, tmp_path / "challenge" / "cell" / "repo") if relative else output
    cmd = [sys.executable, "-m", "pytest", f"--junitxml={destination}", "tests"]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=cmd)
    assert report["status"] == "INVALID_ORACLE", report
    assert ("parent path traversal" if relative else "inside the caller checkout") in report["reason"]
    assert report["cells"] == {}
    assert not output.exists()


@pytest.mark.parametrize("ignore", [["--ignore", "subject.py"], ["--ignore=subject.py"]])
def test_nested_pytest_patterns_cannot_overlay_ignored_production(tmp_path, challenge, ignore):
    repo = tmp_path / "source"
    init(repo)
    oracle = OLD_ORACLE + (
        "\ndef test_implementation():\n"
        "    from pathlib import Path\n"
        "    from subject import IMPLEMENTATION\n"
        "    assert IMPLEMENTATION == Path('implementation.txt').read_text().strip()\n"
    )
    write(repo, "tests/test_cap.py", oracle)
    write(repo, "tests/pytest.ini", "[pytest]\npython_files = *.py\n")
    write(repo, "subject.py", BEFORE + "IMPLEMENTATION = 'base'\n")
    write(repo, "implementation.txt", "base\n")
    base = commit(repo, "base implementation and nested pytest configuration")
    clean = CLEAN + "IMPLEMENTATION = 'head'\n"
    write(repo, "subject.py", clean)
    write(repo, "implementation.txt", "head\n")
    head = commit(repo, "paired HEAD production files")
    cmd = [sys.executable, "-m", "pytest", *ignore, "tests"]
    report = challenge.run_challenge(repo, base, head, old_cmd=cmd, new_cmd=cmd,
                                     fault_patch=patch_text(clean, clean.replace("< 4", "< 3")))
    assert report["status"] == "PRESERVED", report
    assert {name: cell["status"] for name, cell in report["cells"].items()} == {
        "base_old": "PASS", "clean_old": "PASS", "clean_new": "PASS",
        "fault_old": "ASSERTION_FAILURE", "fault_new": "ASSERTION_FAILURE",
    }


@pytest.mark.parametrize("exclusions", [
    pytest.param(["--ignore", "src/network/speed_test.py"], id="ignore-file"),
    pytest.param(["--ignore=src/network/speed_test.py"], id="ignore-file-attached"),
    pytest.param(["--ignore", "src/network/"], id="ignore-directory"),
    pytest.param(["--ignore-glob", "src/network/*_test.py"], id="ignore-glob"),
    pytest.param(["--ignore-glob=**/speed_test.py"], id="ignore-glob-attached"),
    pytest.param(["--ignore", "unused", "--ignore-glob=src/*", "--ignore-glob", "unused/*"], id="repeatable"),
    pytest.param(["--ignore-glob=.*", "--ignore-glob=src/*/speed_test.py"], id="hidden-and-production-globs"),
])
def test_pytest_exclusions_keep_test_named_production_at_head(tmp_path, challenge, exclusions):
    repo = tmp_path / "source"
    init(repo)
    name = "src/network/speed_test.py"
    oracle = OLD_ORACLE.replace("from subject", "from network.speed_test") + (
        "\ndef test_implementation():\n"
        "    from pathlib import Path\n"
        "    from network.speed_test import IMPLEMENTATION\n"
        "    assert IMPLEMENTATION == Path('implementation.txt').read_text().strip()\n"
    )
    write(repo, "tests/test_cap.py", oracle)
    write(repo, name, BEFORE + "IMPLEMENTATION = 'base'\n")
    write(repo, "implementation.txt", "base\n")
    base = commit(repo, "baseline tests import excluded production")
    clean = CLEAN + "IMPLEMENTATION = 'head'\n"
    write(repo, name, clean)
    write(repo, "implementation.txt", "head\n")
    head = commit(repo, "paired HEAD production files")

    command = shlex.join([sys.executable, "-m", "pytest", "-q", *exclusions, "tests"])
    patch = patch_text(clean, clean.replace("< 4", "< 3"), name)
    report = challenge.run_challenge(repo, base, head, old_cmd=command, new_cmd=command, fault_patch=patch)
    assert report["status"] == "PRESERVED", report
    assert {name: cell["status"] for name, cell in report["cells"].items()} == {
        "base_old": "PASS", "clean_old": "PASS", "clean_new": "PASS",
        "fault_old": "ASSERTION_FAILURE", "fault_new": "ASSERTION_FAILURE",
    }


@pytest.mark.parametrize(("glob", "selectors"), [
    (".*", ["tests"]),
    (".*", []),
    ("**/.*", []),
])
def test_pytest_hidden_glob_preserves_normal_test_overlay(tmp_path, challenge, glob, selectors):
    repo, base, _ = comparison_repo(tmp_path, WEAK_ORACLE)
    for path in (".hidden_test.py", "tests/.hidden_test.py", "tests/.cache/test_bad.py"):
        write(repo, path, "raise RuntimeError('hidden oracle must not be collected')\n")
    head = commit(repo, "head contains hidden tests outside the oracle")
    command = [sys.executable, "-m", "pytest", "-q", f"--ignore-glob={glob}", *selectors]
    report = challenge.run_challenge(repo, base, head, old_cmd=command, new_cmd=command,
                                     fault_patch=patch_text(CLEAN, CLEAN.replace("< 4", "< 3")))
    assert report["status"] == "WEAKENED", report
    assert {name: cell["status"] for name, cell in report["cells"].items()} == {
        "base_old": "PASS", "clean_old": "PASS", "clean_new": "PASS",
        "fault_old": "ASSERTION_FAILURE", "fault_new": "PASS",
    }


@pytest.mark.parametrize("glob", [".*", "**/.*"])
@pytest.mark.parametrize("path", [".hidden_test.py", ".cache/test_x.py", "sub/.hidden/test_y.py", "sub/.hidden_test.py"])
def test_pytest_hidden_glob_excludes_real_hidden_paths(tmp_path, challenge, glob, path):
    repo, base, _ = comparison_repo(tmp_path, OLD_ORACLE)
    write(repo, path, OLD_ORACLE)
    head = commit(repo, "head contains an ignored hidden test")
    command = [sys.executable, "-m", "pytest", "-q", f"--ignore-glob={glob}", path]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=command)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert f"ignored path: {path}" in report["reason"]


@pytest.mark.parametrize(("exclusions", "old_selector", "new_selector", "oracle_files"), [
    pytest.param(["--ignore=tests/test_cap.py"], "tests/test_cap.py::test_cap", "tests", (), id="direct-node"),
    pytest.param(["--ignore-glob=**/test_cap.py"], "tests", "tests/test_cap.py", (), id="other-arm-file"),
    pytest.param(["--ignore=tests/test_cap.py"], "tests", "tests", (), id="other-arm-discovery"),
    pytest.param(["--ignore=tests"], "tests", "tests", (), id="direct-directory"),
    pytest.param(["--ignore=tests/test_cap.py"], ".", "unselected", ("tests/test_cap.py",), id="explicit-oracle"),
])
def test_pytest_excluded_oracle_with_conflicting_role_is_inconclusive(
    tmp_path, challenge, exclusions, old_selector, new_selector, oracle_files,
):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE)
    command = [sys.executable, "-m", "pytest", "-q"]
    report = challenge.run_challenge(repo, base, head, old_cmd=[*command, *exclusions, old_selector],
                                     new_cmd=[*command, new_selector], oracle_files=oracle_files)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert "ignored path" in report["reason"]
    assert not report["cells"] and not report["faults"]


def test_pytest_ignored_conftest_has_conflicting_overlay_role(tmp_path, challenge):
    repo, base, _ = comparison_repo(tmp_path, OLD_ORACLE)
    write(repo, "tests/conftest.py", "def pytest_collection_modifyitems(items):\n    items.clear()\n")
    head = commit(repo, "add a conftest plugin that can change collection")
    command = [sys.executable, "-m", "pytest", "--ignore=tests/conftest.py", "tests"]
    report = challenge.run_challenge(repo, base, head, old_cmd=command, new_cmd=command)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert "tests/conftest.py" in report["reason"]
    assert not report["cells"]


def test_pytest_plugin_value_must_not_be_mistaken_for_a_selector(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "conftest.py", "def pytest_addoption(parser):\n    parser.addoption('--subject-label')\n")
    write(repo, "subject.py", BEFORE)
    write(repo, "tests/test_cap.py", OLD_ORACLE)
    base = commit(repo, "test plugin accepts a label")
    write(repo, "subject.py", CLEAN)
    head = commit(repo, "change production without changing the oracle")
    command = [sys.executable, "-m", "pytest", "-q"]
    detached = [*command, "--subject-label", "subject.py", "tests"]
    attached = [*command, "--subject-label=subject.py", "tests"]
    patch = patch_text(CLEAN, CLEAN.replace("< 4", "< 3"))

    report = challenge.run_challenge(repo, base, head, old_cmd=detached, new_cmd=detached, fault_patch=patch)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert "ambiguous pytest option '--subject-label' before 'subject.py'" in report["reason"]
    assert report["cells"] == {}

    report = challenge.run_challenge(repo, base, head, old_cmd=attached, new_cmd=attached, fault_patch=patch)
    assert report["status"] == "PRESERVED", report


def test_pytest_selector_after_double_dash_is_an_overlay(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", BEFORE)
    write(repo, "-oracle.py", OLD_ORACLE)
    base = commit(repo, "strong oracle selected by name")
    write(repo, "subject.py", CLEAN)
    write(repo, "-oracle.py", WEAK_ORACLE)
    head = commit(repo, "weaken the explicit oracle")
    cmd = [sys.executable, "-m", "pytest", "-q", "--", "-oracle.py"]
    report = challenge.run_challenge(repo, base, head, old_cmd=cmd, new_cmd=cmd,
                                     fault_patch=patch_text(CLEAN, CLEAN.replace("< 4", "< 3")))
    assert report["status"] == "WEAKENED", report


@pytest.mark.parametrize(("name", "source", "config_args"), [
    ("pytest.ini", "[pytest]\naddopts = {arg}\n", []),
    ("tox.ini", "[pytest]\naddopts = {arg}\n", []),
    ("setup.cfg", "[tool:pytest]\naddopts = {arg}\n", []),
    ("pyproject.toml", "[tool.pytest.ini_options]\naddopts = {arg}\n", []),
    ("pyproject.toml", "[tool.pytest]\naddopts = [{arg}]\n[tool.pytest.ini_options]\n", []),
    ("pytest.toml", "[pytest]\naddopts = [{arg}]\n", []),
    ("tests/pytest.ini", "[pytest]\naddopts = {arg}\n", []),
    ("tooling/custom.ini", "[pytest]\naddopts = {arg}\n", ["-c", "tooling/custom.ini"]),
    ("tooling/custom.ini", "[pytest]\naddopts = {arg}\n", ["--config-file=tooling/custom.ini"]),
    ("tooling/custom.ini", "[pytest]\naddopts = {arg}\n", ["-qc=tooling/custom.ini"]),
], ids=["pytest-ini", "tox-ini", "setup-cfg", "pyproject-toml", "pyproject-native-and-legacy", "pytest-toml", "nested-ini",
        "custom-short", "custom-long-attached", "custom-short-attached"])
def test_committed_pytest_addopts_cannot_write_to_caller_checkout(tmp_path, challenge, name, source, config_args):
    repo, base, _ = comparison_repo(tmp_path, OLD_ORACLE)
    output = repo / "out.xml"
    arg = f"--junitxml={output.as_posix()}"
    if "[{arg}]" in source:
        arg = json.dumps(arg, ensure_ascii=False)
    else:
        arg = shlex.quote(arg)
        if name == "pyproject.toml":
            arg = json.dumps(arg, ensure_ascii=False)
    write(repo, name, source.format(arg=arg))
    head = commit(repo, "configure pytest with an output in the caller checkout")
    cmd = [sys.executable, "-m", "pytest", "-q", *config_args, "tests"]
    old_cmd = cmd if not config_args else PYTEST

    report = challenge.run_challenge(repo, base, head, old_cmd=old_cmd, new_cmd=cmd,
                                     fault_patch=patch_text(CLEAN, CLEAN.replace("< 4", "< 3")))
    assert not output.exists()
    if config_args:
        assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
        assert report["cells"] == {}
    else:
        assert report["status"] == "PRESERVED", report


def test_pytest_config_cannot_redirect_logs_cache_or_imports(tmp_path, challenge):
    repo, base, _ = comparison_repo(tmp_path, OLD_ORACLE)
    log, cache = repo / "existing.log", repo / "caller-cache"
    write(repo, "pytest.ini", f"[pytest]\nlog_file = {log.as_posix()}\n"
          f"cache_dir = {cache.as_posix()}\npythonpath = {repo.as_posix()}\n")
    head = commit(repo, "configure checkout-local logs, cache, and imports")
    # The dirty caller subject would fail both clean cells if it shadowed scratch production.
    write(repo, "subject.py", "def under_limit(x):\n    return False\n")
    sentinel = b"existing caller log\r\n\x00\xff"
    log.write_bytes(sentinel)
    before = log.stat().st_mtime_ns

    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=PYTEST,
                                     fault_patch=patch_text(CLEAN, CLEAN.replace("< 4", "< 3")))
    assert log.read_bytes() == sentinel and log.stat().st_mtime_ns == before
    assert not cache.exists()
    assert report["status"] == "PRESERVED", report


@pytest.mark.parametrize("option", ["-o", "--override-ini="])
def test_pytest_addopts_override_cannot_write_to_caller_checkout(tmp_path, challenge, option):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE)
    output = repo / "out.xml"
    # The adjacent shell fragments become a caller path only when pytest expands addopts.
    destination = f"'{output.parent.parent.as_posix()}'/'{output.parent.name}'/{output.name}"
    value = f"addopts=--junitxml={destination}"
    options = [option + value] if option.endswith("=") else [option, value]
    cmd = [sys.executable, "-m", "pytest", "-q", *options, "tests"]

    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=cmd)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert report["cells"] == {}
    assert not output.exists()


def test_pytest_addopts_cannot_load_unchecked_arguments_from_a_file(tmp_path, challenge):
    repo, base, _ = comparison_repo(tmp_path, OLD_ORACLE)
    output = repo / "out.xml"
    write(repo, "pytest.ini", "[pytest]\naddopts = @pytest-args.txt\n")
    write(repo, "pytest-args.txt", f"--junitxml={output.as_posix()}\n")
    head = commit(repo, "configure pytest with an indirect output path")

    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=PYTEST,
                                     fault_patch=patch_text(CLEAN, CLEAN.replace("< 4", "< 3")))
    assert report["status"] == "PRESERVED", report
    assert not output.exists()


def test_config_selected_oracles_require_explicit_pytest_arguments(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    name = "tooling/custom.ini"
    write(repo, "subject.py", BEFORE)
    write(repo, "tests/test_cap.py", OLD_ORACLE + "\n" + WEAK_ORACLE.replace("test_cap", "test_weak"))
    write(repo, name, "[pytest]\naddopts = -k test_cap --junitxml=cell-output.xml\n")
    base = commit(repo, "select the strong oracle in explicit config")
    write(repo, "subject.py", CLEAN)
    write(repo, name, "[pytest]\naddopts = -k test_weak --junitxml=cell-output.xml\n")
    head = commit(repo, "select the weaker oracle in explicit config")
    cmd = [sys.executable, "-m", "pytest", "-qc" + name, "tests"]
    patch = patch_text(CLEAN, CLEAN.replace("< 4", "< 3"))

    report = challenge.run_challenge(repo, base, head, old_cmd=cmd, new_cmd=cmd, fault_patch=patch)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert not report["cells"]

    args = [sys.executable, "-m", "pytest", "--strict", "--strict-config", "--strict-markers", "-q", "tests", "-k"]
    report = challenge.run_challenge(repo, base, head, old_cmd=[*args, "test_cap"],
                                     new_cmd=[*args, "test_weak"], fault_patch=patch)
    assert report["status"] == "WEAKENED", report
    assert not (repo / "cell-output.xml").exists()


@pytest.mark.parametrize("extra", [["--log-file=subject.py"], ["--basetemp=tests"], ["--doctest-modules"]])
def test_pytest_cannot_reassign_outputs_or_collect_production(tmp_path, challenge, extra):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE)
    new_cmd = [sys.executable, "-m", "pytest", *extra, "tests"]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=new_cmd)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert not report["cells"]


def test_pytest_discovery_without_executed_baseline_tests_is_inconclusive(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", BEFORE)
    write(repo, "tests/case.py", OLD_ORACLE)
    write(repo, "tests/pytest.ini", "[pytest]\npython_files = case.py\n")
    base = commit(repo, "oracle depends on repository discovery settings")
    write(repo, "subject.py", CLEAN)
    head = commit(repo, "equivalent production limits")
    patch = patch_text(CLEAN, CLEAN.replace("< 4", "< 3"))

    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=PYTEST, fault_patch=patch)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert report["cells"]["base_old"]["status"] == "NO_TESTS"
    assert not report["faults"]

    command = [sys.executable, "-m", "pytest", "tests/case.py"]
    report = challenge.run_challenge(repo, base, head, old_cmd=command, new_cmd=command, fault_patch=patch)
    assert report["status"] == "PRESERVED", report


@pytest.mark.parametrize("selector", ["tests/test_cap.py::test_renamed_away", "tests/test_missing.py"])
def test_missing_pytest_selector_with_empty_collection_is_inconclusive(tmp_path, challenge, selector):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE.replace("test_cap", "test_replacement"))
    new_cmd = [sys.executable, "-m", "pytest", "-q", selector]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=new_cmd)
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert report["cells"]["base_old"]["status"] == report["cells"]["clean_old"]["status"] == "PASS"
    cell = report["cells"]["clean_new"]
    assert cell["status"] == "NO_TESTS" and cell["returncode"] == 4
    assert cell["collected"] == cell["executed"] == 0
    assert selector in cell["reason"]
    assert not report["faults"]


@pytest.mark.parametrize("args", [
    pytest.param(["tests", "--definitely-not-a-pytest-flag"], id="unknown-flag"),
    pytest.param(["--bad-flag", "tests"], id="unknown-flag-before-selector"),
    pytest.param(["tests", "-k", "("], id="invalid-expression"),
    pytest.param(["tests", "--color=bogus"], id="invalid-option-value"),
    pytest.param(["tests::test_cap"], id="malformed-selector"),
])
def test_pytest_usage_error_is_not_a_missing_selector(tmp_path, challenge, args):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE)
    new_cmd = [sys.executable, "-m", "pytest", "-q", *args]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=new_cmd)
    assert report["status"] == "INVALID_ORACLE", report
    cell = report["cells"]["clean_new"]
    assert cell["status"] == "RUNNER_ERROR" and cell["returncode"] == 4
    assert not report["faults"]


@pytest.mark.parametrize("broken_oracle", ["from missing_dependency import check\n", "def broken(:\n"])
def test_pytest_collection_error_is_not_a_missing_node(tmp_path, challenge, broken_oracle):
    repo, base, head = comparison_repo(tmp_path, broken_oracle)
    new_cmd = [sys.executable, "-m", "pytest", "-q", "tests/test_cap.py::test_cap"]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=new_cmd)
    assert report["status"] == "INVALID_ORACLE", report
    cell = report["cells"]["clean_new"]
    assert cell["status"] == "RUNNER_ERROR" and cell["returncode"] == 4
    assert cell["errors"]


def test_pytest_runner_error_is_not_hidden_by_a_missing_selector(tmp_path, challenge):
    repo, base, head = comparison_repo(tmp_path, OLD_ORACLE)
    command = [sys.executable, "-m", "pytest", "-q"]
    report = challenge.run_challenge(repo, base, head, old_cmd=[*command, "tests/test_missing.py"],
                                     new_cmd=[*command, "tests", "--bad-flag"])
    assert report["status"] == "INVALID_ORACLE", report
    assert report["cells"]["base_old"]["status"] == "NO_TESTS"
    assert report["cells"]["clean_new"]["status"] == "RUNNER_ERROR"


@pytest.mark.parametrize(("broken_oracle", "status", "code", "diagnostic"), [
    ("from missing_dependency import check\n", "TEST_ERROR", 2, "ModuleNotFoundError"),
    ("def test_cap():\n    assert False\n", "ASSERTION_FAILURE", 1, "assert False"),
])
def test_clean_new_failure_takes_precedence_over_missing_clean_old_node(
    tmp_path, challenge, broken_oracle, status, code, diagnostic,
):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", BEFORE + "OLD_CONTRACT = True\n")
    write(repo, "tests/test_cap.py", "from subject import OLD_CONTRACT\n"
          "if OLD_CONTRACT:\n    def test_cap():\n        assert OLD_CONTRACT\n")
    base = commit(repo, "baseline test node depends on the old contract")
    write(repo, "subject.py", CLEAN + "OLD_CONTRACT = False\n")
    write(repo, "tests/test_cap.py", broken_oracle)
    head = commit(repo, "old test node is absent and the new verifier fails")
    selector = "tests/test_cap.py::test_cap"
    old_cmd = [sys.executable, "-m", "pytest", "-q", selector]
    report = challenge.run_challenge(repo, base, head, old_cmd=old_cmd, new_cmd=PYTEST)
    assert report["status"] == "INVALID_ORACLE", report
    assert report["cells"]["base_old"]["status"] == "PASS"
    missing, failure = report["cells"]["clean_old"], report["cells"]["clean_new"]
    assert (missing["status"], missing["returncode"]) == ("NO_TESTS", 4)
    assert selector in missing["reason"]
    assert (failure["status"], failure["returncode"]) == (status, code)
    assert diagnostic in failure["output"]
    assert not report["faults"]


def test_base_old_collection_error_takes_precedence_over_missing_clean_new_node(tmp_path, challenge):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", "def under_limit(:\n")
    write(repo, "tests/test_cap.py", OLD_ORACLE)
    base = commit(repo, "baseline production cannot be imported")
    write(repo, "subject.py", CLEAN)
    head = commit(repo, "head production imports cleanly")
    selector = "tests/test_cap.py::test_renamed_away"
    new_cmd = [sys.executable, "-m", "pytest", "-q", selector]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=new_cmd)
    assert report["status"] == "INVALID_ORACLE", report
    assert report["cells"]["clean_old"]["status"] == "PASS"
    failure, missing = report["cells"]["base_old"], report["cells"]["clean_new"]
    assert (failure["status"], failure["returncode"]) == ("TEST_ERROR", 2)
    assert "SyntaxError" in failure["output"]
    assert (missing["status"], missing["returncode"]) == ("NO_TESTS", 4)
    assert selector in missing["reason"]
    assert not report["faults"]


@pytest.mark.parametrize(("selector", "returncode"), [("tests", 5), ("tests/test_cap.py::test_cap", 4)])
def test_fault_that_removes_collection_is_inconclusive(tmp_path, challenge, selector, returncode):
    new_oracle = "from subject import under_limit\n\nif under_limit(3):\n    def test_cap():\n        pass\n"
    repo, base, head = comparison_repo(tmp_path, new_oracle)
    new_cmd = [sys.executable, "-m", "pytest", "-q", selector]
    report = challenge.run_challenge(repo, base, head, old_cmd=PYTEST, new_cmd=new_cmd,
                                     fault_patch=patch_text(CLEAN, CLEAN.replace("< 4", "< 3")))
    assert report["status"] == "INCONCLUSIVE_CONTRACT_CHANGE", report
    assert report["cells"]["fault_old"]["status"] == "ASSERTION_FAILURE"
    assert report["cells"]["fault_new"]["status"] == "NO_TESTS"
    assert report["cells"]["fault_new"]["returncode"] == returncode


@pytest.mark.parametrize("name", ["tracked.txt", "untracked.txt"])
def test_caller_dirty_content_changes_are_detected(tmp_path, challenge, name):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "tracked.txt", "original\n")
    write(repo, "verify.py", "from pathlib import Path\nimport sys\n"
          f"Path({str(repo / name)!r}).write_text('second dirty contents', encoding='utf-8')\n"
          "Path(sys.argv[1]).write_text('<testsuite><testcase name=\"case\"/></testsuite>', encoding='utf-8')\n")
    base = commit(repo, "runner with a stale absolute path")
    write(repo, name, "first dirty contents")
    status = git(repo, "status", "--porcelain")
    cmd = [sys.executable, "verify.py", "{junit}"]

    report = challenge.run_challenge(repo, base, old_cmd=cmd, new_cmd=cmd)
    assert git(repo, "status", "--porcelain") == status
    assert (repo / name).read_text(encoding="utf-8") == "second dirty contents"
    assert report["status"] == "INVALID_ORACLE", report
    assert "dirty file contents changed" in report["reason"]


@pytest.mark.parametrize(("xml", "status", "reason"), [
    ('<testsuite tests="1" errors="1"><testcase name="case"/></testsuite>', "RUNNER_ERROR", "JUnit errors total"),
    ('<testsuites failures="1"><testsuite><testcase name="case"/></testsuite></testsuites>',
     "RUNNER_ERROR", "JUnit failures total"),
    ('<testsuites skipped="0"><testsuite skipped="1"><testcase name="case"><skipped/></testcase>'
     '</testsuite></testsuites>', "RUNNER_ERROR", "JUnit skipped total"),
    ('<testsuites tests="1"><testsuite tests="0"><testcase name="case"/></testsuite></testsuites>',
     "RUNNER_ERROR", "JUnit tests total"),
    ('<testsuite tests="1" errors="1"><testcase name="case"><error/></testcase></testsuite>',
     "RUNNER_ERROR", "exit status disagrees"),
    ('<testsuite failures="1"><testcase name="case"><failure type="AssertionError"/></testcase></testsuite>',
     "RUNNER_ERROR", "exit status disagrees"),
    ('<testsuites tests="2" errors="0" failures="0" skipped="1"><testsuite tests="2">'
     '<testcase name="pass"/><testsuite tests="1" skipped="1"><testcase name="skip"><skipped/></testcase>'
     '</testsuite></testsuite></testsuites>', "PASS", ""),
], ids=["errors-total", "aggregate-failures", "aggregate-skipped", "nested-tests", "zero-exit-error",
        "zero-exit-assertion", "valid-nested-counts"])
def test_custom_junit_must_reconcile_report_and_exit(tmp_path, challenge, xml, status, reason):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "verify.py", "from pathlib import Path\nimport sys\n"
          f"Path(sys.argv[1]).write_text({xml!r}, encoding='utf-8')\n")
    base = commit(repo, "custom JUnit verifier")
    cmd = [sys.executable, "verify.py", "{junit}"]
    report = challenge.run_challenge(repo, base, old_cmd=cmd, new_cmd=cmd)
    for arm in ("clean_old", "clean_new"):
        assert report["cells"][arm]["status"] == status, report
        assert reason in report["cells"][arm].get("reason", "")
    assert report["status"] == ("INVALID_FAULT" if status == "PASS" else "INVALID_ORACLE")


def test_old_verifier_broken_on_base_is_not_contract_change(tmp_path, challenge, capsys):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", BEFORE.replace("<=", "<"))
    write(repo, "tests/test_cap.py", OLD_ORACLE)
    base = commit(repo, "already broken baseline verifier")
    write(repo, "subject.py", BEFORE.replace("<= 3", "< 2"))
    write(repo, "tests/test_cap.py", WEAK_ORACLE)
    head = commit(repo, "head verifier passes")

    assert challenge.main(["--repo", str(repo), "--base", base, "--head", head,
                           "--old-cmd", PYTEST, "--new-cmd", PYTEST]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "INVALID_ORACLE"
    assert {arm: result["status"] for arm, result in report["cells"].items()} == {
        "clean_old": "ASSERTION_FAILURE", "clean_new": "PASS", "base_old": "ASSERTION_FAILURE",
    }


def test_cli_rejects_broken_base_even_when_both_clean_head_cells_pass(tmp_path, capsys):
    repo = tmp_path / "source"
    init(repo)
    write(repo, "subject.py", BEFORE.replace("<=", "<"))
    write(repo, "tests/test_cap.py", OLD_ORACLE)
    base = commit(repo, "old verifier is already failing")
    write(repo, "subject.py", CLEAN)
    write(repo, "tests/test_cap.py", WEAK_ORACLE)
    head = commit(repo, "head production makes either clean verifier pass")
    patch = write(tmp_path, "replay.diff", patch_text(CLEAN, CLEAN.replace("< 4", "< 3")))

    assert hoa_main(["harness", "challenge", "--repo", str(repo), "--base", base, "--head", head,
                     "--old-cmd", PYTEST, "--new-cmd", PYTEST, "--fault-patch", str(patch)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "INVALID_ORACLE"
    assert {arm: result["status"] for arm, result in report["cells"].items()} == {
        "clean_old": "PASS", "clean_new": "PASS", "base_old": "ASSERTION_FAILURE",
    }
    assert not report["faults"]


def test_weakened_receipt_replays_distinct_commands_and_explicit_oracle(tmp_path, challenge, capsys):
    repo = tmp_path / "source"
    init(repo)
    oracle = "tooling/contract.py"
    write(repo, "subject.py", BEFORE)
    write(repo, "tests/test_cap.py", "from tooling.contract import check\n\ndef test_cap():\n    check()\n")
    write(repo, oracle, OLD_ORACLE.replace("def test_cap", "def check"))
    base = commit(repo, "strong imported oracle helper")
    write(repo, "subject.py", CLEAN)
    write(repo, oracle, WEAK_ORACLE.replace("def test_cap", "def check"))
    head = commit(repo, "weakened imported oracle helper")
    old = shlex.split(PYTEST)
    new = [*old[:-1], "tests/test_cap.py::test_cap"]
    assert challenge.main(["--repo", str(repo), "--base", base, "--head", head, "--oracle-file", oracle,
                           "--target-file", "subject.py", "--timeout", "15", "--old-cmd", "pytest -q tests",
                           "--new-cmd", shlex.join(new)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert Path(report["repo"]) == repo.resolve()
    assert (report["base_sha"], report["head_sha"]) == (base, head)
    assert report["oracle_files"] == [oracle]
    assert report["target_files"] == ["subject.py"]
    assert report["command"] == {"old": old, "new": new}
    assert report["timeout"] == 15
    assert all(report[key] for key in ("fault_id", "fault_patch", "old_failure_excerpt", "new_output"))

    patch = write(tmp_path, "replay.diff", report["fault_patch"])
    assert challenge.main([
        "--repo", report["repo"], "--base", report["base_sha"], "--head", report["head_sha"],
        "--old-cmd", shlex.join(report["command"]["old"]), "--new-cmd", shlex.join(report["command"]["new"]),
        "--timeout", str(report["timeout"]), "--fault-patch", str(patch),
        *(arg for path in report["oracle_files"] for arg in ("--oracle-file", path)),
    ]) == 1
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "WEAKENED"
    assert replay["fault_id"] == report["fault_id"]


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
