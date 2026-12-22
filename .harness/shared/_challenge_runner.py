"""Run one isolated Challenge cell and interpret its test evidence."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

if __package__:
    from . import gdd_process
else:
    import importlib.util

    _spec = importlib.util.spec_from_file_location("gdd_process", Path(__file__).with_name("gdd_process.py"))
    gdd_process = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(gdd_process)

OUTPUT_LIMIT = 6000
PYTEST_HIDDEN_GLOBS = (".*", "**/.*")
PYTEST_PATTERNS = ("test_*.py", "*_test.py")
PYTEST_PROBE_NAME = "_challenge_pytest_probe"


def is_pytest(command):
    return command[0] == sys.executable and command[1:3] == ["-m", "pytest"]


# pytest's report object carries the exception type and phase; its terminal text does not.
PYTEST_PROBE = f"PYTEST_HIDDEN_GLOBS = {PYTEST_HIDDEN_GLOBS!r}\n" + '''\
import json
import os
from pathlib import Path
import pytest

collected = []
executed = []
assertions = []
errors = []
oracle_errors = []
missing_selectors = []
root = Path(os.environ["CHALLENGE_TEST_ROOT"])
ini = Path(os.environ["CHALLENGE_PYTEST_CONFIG"])
test_files = set(json.loads(ini.with_name("test-files.json").read_text(encoding="utf-8")))

if os.environ.get("CHALLENGE_PYTEST_PARSE_ONLY"):
    @pytest.hookimpl(tryfirst=True)
    def pytest_cmdline_main(config):
        return 0  # Pytest has parsed the command; do not collect or execute tests.

def _inside(path):
    resolved = path.resolve()
    return resolved.is_relative_to(root) and resolved.relative_to(root).as_posix() in test_files

def pytest_configure(config):
    globs = config.getoption("ignore_glob")
    if globs and any(Path(glob).as_posix() in PYTEST_HIDDEN_GLOBS for glob in globs):
        # Pytest anchors ignore globs at the cell cwd; cover both root and nested paths.
        globs.extend(glob for glob in PYTEST_HIDDEN_GLOBS if glob not in globs)

@pytest.hookimpl(tryfirst=True)
def pytest_pycollect_makemodule(module_path, parent):
    if not _inside(module_path):
        oracle_errors.append("test file is outside the selected revision's test overlay: " + str(module_path))
        raise pytest.UsageError(oracle_errors[-1])

def _node_selector(selector):
    path, _, node = selector.partition("::")
    return root / path, node.partition("[")[0]

@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection(session):
    try:
        return (yield)
    except pytest.UsageError as error:
        from _pytest.main import resolve_collection_argument
        # Accept selector diagnostics only from pytest's own resolution code.
        trace = error.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        origin = trace.tb_frame.f_code
        if origin is resolve_collection_argument.__code__:
            prefix = "file or directory not found: "
        elif origin is pytest.Session.perform_collect.__code__:
            prefix = "not found: "
        else:
            raise
        selectors = [message.split("\\n", 1)[0].removeprefix(prefix) for message in error.args]
        if any(not message.startswith(prefix) for message in error.args):
            raise
        if origin is pytest.Session.perform_collect.__code__:
            # Pytest renders missing nodes with absolute paths and can omit the parameter ID.
            requested = {_node_selector(arg) for arg in session.config.args if "::" in arg}
            missing = [_node_selector(arg) for arg in selectors if "::" in arg]
            if len(missing) == len(selectors) and all(
                (path, node) in requested and path.is_relative_to(root) for path, node in missing
            ):
                missing_selectors.extend(f"{path.relative_to(root).as_posix()}::{node}" for path, node in missing)
        elif all(selector in session.config.args for selector in selectors):
            missing_selectors.extend(selectors)
        raise

def pytest_collection_finish(session):
    collected.extend(item.nodeid for item in session.items)
    if any(not _inside(item.path) for item in session.items):
        oracle_errors.append("collection outside the selected revision's test overlay")
        pytest.exit(oracle_errors[-1])

def pytest_collectreport(report):
    if report.failed:
        errors.append("collection: " + report.nodeid)

@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    if report.when == "call" and not report.skipped:
        executed.append(item.nodeid)
    if report.failed:
        if report.when == "call" and call.excinfo and call.excinfo.errisinstance(AssertionError):
            assertions.append(item.nodeid)
        else:
            errors.append(report.when + ": " + item.nodeid)

def pytest_sessionfinish(session):
    _save()

@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_load_initial_conftests(early_config):
    options = early_config.known_args_namespace
    strictness = {"strict=true", "strict_config=true", "strict_markers=true"}
    if (early_config.inipath != ini or early_config.rootpath != root or
            options.confcutdir != str(root) or options.pyargs or set(options.override_ini or ()) - strictness):
        oracle_errors.append("pytest configuration or discovery overrides the isolated contract")
    if getattr(options, "numprocesses", 0):
        oracle_errors.append("Challenge requires serial pytest execution")
    if oracle_errors:
        _save()
        raise pytest.UsageError(oracle_errors[-1])
    outcome = yield
    if outcome.excinfo:
        from _pytest.config import ConftestImportFailure
        if isinstance(outcome.excinfo[1], ConftestImportFailure):
            errors.append("collection: " + str(outcome.excinfo[1]))
            _save()

def _save():
    Path(os.environ["CHALLENGE_PYTEST_REPORT"]).write_text(json.dumps({
        "collected": collected, "executed": executed, "assertions": assertions, "errors": errors,
        "oracle_errors": oracle_errors, "missing_selectors": missing_selectors,
    }), encoding="utf-8")
'''


def _junit(report):
    root = ET.parse(report).getroot()
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("unsupported JUnit root element")
    collected, executed, assertions, errors = [], [], [], []
    failure_excerpt = ""
    cases = list(root.iter("testcase"))
    for case in cases:
        identity = "::".join(case.get(key, "") for key in ("file", "classname", "name"))
        collected.append(identity)
        if case.find("skipped") is not None:
            if case.find("error") is not None or case.find("failure") is not None:
                errors.append(identity)
            continue
        if case.find("error") is not None:
            errors.append(identity)
            continue
        executed.append(identity)
        for failure in case.findall("failure"):
            category = failure.get("type", "")
            message = failure.get("message", "")
            if category in {"AssertionError", "builtins.AssertionError"} or (
                    not category and re.match(r"^(?:builtins\.)?AssertionError(?::|$)", message)):
                assertions.append(identity)
                if not failure_excerpt:
                    failure_excerpt = (failure.text or message)[-OUTPUT_LIMIT:]
            else:
                errors.append(identity)
    if len(set(collected)) != len(collected) or any(not case.get("name") for case in cases):
        raise ValueError("JUnit evidence does not uniquely identify test cases")
    for suite in root.iter():
        if suite.tag not in {"testsuite", "testsuites"}:
            continue
        for attribute, element in (("tests", None), ("errors", "error"),
                                   ("failures", "failure"), ("skipped", "skipped")):
            total = suite.get(attribute)
            if total is not None and int(total) != sum(
                    element is None or case.find(element) is not None for case in suite.iter("testcase")):
                raise ValueError(f"JUnit {attribute} total disagrees with the reported test cases")
    return collected, executed, assertions, errors, failure_excerpt


def _environment(home, tree, support, report, isolated_python):
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    imports = [support, tree, tree / "src"]
    if isolated_python:
        # Add installed dependencies without executing .pth files (including editable installs).
        sites = {sysconfig.get_path(key) for key in ("purelib", "platlib")}
        imports.extend(sorted(sites))
    ini = support / "pytest.ini"
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home), "LOCALAPPDATA": str(home),
        "XDG_CONFIG_HOME": str(home), "XDG_CACHE_HOME": str(home), "XDG_STATE_HOME": str(home),
        "TEMP": str(home), "TMP": str(home), "TMPDIR": str(home),
        "PYTHONPATH": os.pathsep.join(map(str, imports)), "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8",
        "PYTEST_ADDOPTS": shlex.join(["-c", str(ini), f"--rootdir={tree}", f"--confcutdir={tree}"]),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_PLUGINS": PYTEST_PROBE_NAME,
        "CHALLENGE_PYTEST_REPORT": str(report), "CHALLENGE_TEST_ROOT": str(tree),
        "CHALLENGE_PYTEST_CONFIG": str(ini),
    })
    return env


def _tail(path):
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - OUTPUT_LIMIT))
        return stream.read(OUTPUT_LIMIT).decode("utf-8", "replace")


def _kill(process, env):
    if os.name == "nt":
        try:
            gdd_process.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_cell(scratch, seed, command, timeout, test_files, fault=None, *, parse_only=False):
    observation = {"status": "RUNNER_ERROR", "collected": 0, "executed": 0, "returncode": None, "output": ""}
    with tempfile.TemporaryDirectory(prefix="cell-", dir=scratch) as temp:
        area = Path(temp).resolve()
        tree, home, support = area / "repo", area / "home", area / "support"
        shutil.copytree(seed, tree, symlinks=True)
        home.mkdir()
        support.mkdir()
        (support / "pytest.ini").write_text(
            f"[pytest]\npython_files = {' '.join(PYTEST_PATTERNS)}\ncache_dir = {home.as_posix()}/pytest-cache\n",
            encoding="utf-8", newline="\n",
        )
        (support / f"{PYTEST_PROBE_NAME}.py").write_text(PYTEST_PROBE, encoding="utf-8", newline="\n")
        (support / "test-files.json").write_text(json.dumps(test_files), encoding="utf-8", newline="\n")
        for name, replacement in (fault or {}).items():
            if replacement is None:
                (tree / name).unlink()
            else:
                shutil.copyfile(replacement, tree / name)
        junit, report = area / "junit.xml", area / "pytest.json"
        argv = [arg.replace("{junit}", str(junit)) for arg in command]
        if not Path(argv[0]).is_absolute() and Path(argv[0]).parent != Path("."):
            argv[0] = str(tree / argv[0])
        isolated = Path(argv[0]).resolve() == Path(sys.executable).resolve()
        if isolated:
            argv[1:1] = ["-S", "-P"]
        env = _environment(home, tree, support, report, isolated)
        if parse_only:
            env["CHALLENGE_PYTEST_PARSE_ONLY"] = "1"
        output = area / "output.log"
        try:
            with output.open("wb") as stream, gdd_process.popen(
                argv, cwd=tree, env=env, stdout=stream, stderr=subprocess.STDOUT,
                start_new_session=os.name != "nt",
            ) as process:
                try:
                    returncode = process.wait(timeout)
                except subprocess.TimeoutExpired:
                    _kill(process, env)
                    return {**observation, "status": "TIMEOUT", "output": _tail(output)}, ([], [])
                finally:
                    if os.name != "nt" and process.returncode is not None:
                        _kill(process, env)
        except OSError as error:
            return {**observation, "output": str(error)}, ([], [])
        observation.update(returncode=returncode, output=_tail(output))
        try:
            using_pytest = report.is_file()
            failure_excerpt = ""
            if using_pytest:
                evidence = json.loads(report.read_text(encoding="utf-8"))
                collected, executed, assertions, errors = (evidence[key] for key in (
                    "collected", "executed", "assertions", "errors"))
                if evidence["oracle_errors"]:
                    observation.update(status="CONTRACT_ERROR", reason=evidence["oracle_errors"][0])
                    return observation, ([], [])
            elif not is_pytest(command) and junit.is_file():
                collected, executed, assertions, errors, failure_excerpt = _junit(junit)
            elif is_pytest(command) and returncode in {0, 5}:
                observation["status"] = "NO_TESTS"
                return observation, ([], [])
            else:
                raise ValueError("runner produced neither pytest evidence nor {junit} report")
        except (ET.ParseError, OSError, ValueError, KeyError) as error:
            observation["reason"] = str(error)
            return observation, ([], [])
        observation.update(collected=len(collected), executed=len(executed), assertions=len(assertions))
        if using_pytest and returncode == 4:
            if not (collected or executed or assertions or errors) and evidence["missing_selectors"]:
                observation.update(status="NO_TESTS", reason="pytest selectors not found: "
                                   + ", ".join(evidence["missing_selectors"]))
            else:
                observation.update(reason="pytest usage error", errors=errors[:10])
        elif errors and returncode:
            observation.update(status="TEST_ERROR", errors=errors[:10])
        elif not errors and not executed and (not returncode or using_pytest and returncode == 5):
            observation["status"] = "NO_TESTS"
        elif executed and returncode == 0 and not (errors or assertions):
            observation["status"] = "PASS"
        elif executed and returncode == 1 and assertions:
            observation.update(status="ASSERTION_FAILURE", assertion_cases=assertions[:10],
                               failure_excerpt=failure_excerpt or observation["output"] or assertions[0])
        else:
            observation["reason"] = "runner exit status disagrees with its test evidence"
        return observation, (collected, executed)
