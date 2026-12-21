"""Run one isolated Challenge cell and interpret its test evidence."""

from __future__ import annotations

import json
import os
import re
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


# pytest's report object carries the exception type and phase; its terminal text does not.
PYTEST_PROBE = '''\
import json
import os
from pathlib import Path
import pytest

collected = []
executed = []
assertions = []
errors = []
oracle_errors = []
prohibited = set(json.loads(Path(os.environ["CHALLENGE_PROHIBITED_TESTS"]).read_text(encoding="utf-8")))

def pytest_configure(config):
    if config.getoption("numprocesses", 0):
        raise pytest.UsageError("Challenge requires serial pytest execution")

def _inside(path):
    resolved = path.resolve()
    root = Path.cwd()
    return resolved.is_relative_to(root) and resolved.relative_to(root).as_posix() not in prohibited

@pytest.hookimpl(tryfirst=True)
def pytest_pycollect_makemodule(module_path, parent):
    if not _inside(module_path):
        oracle_errors.append("test file is outside the selected revision's test overlay: " + str(module_path))
        raise pytest.UsageError(oracle_errors[-1])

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
def pytest_load_initial_conftests(early_config, parser, args):
    outcome = yield
    if outcome.excinfo:
        from _pytest.config import ConftestImportFailure
        if isinstance(outcome.excinfo[1], ConftestImportFailure):
            errors.append("collection: " + str(outcome.excinfo[1]))
            _save()

def _save():
    Path(os.environ["CHALLENGE_PYTEST_REPORT"]).write_text(json.dumps({
        "collected": collected, "executed": executed, "assertions": assertions, "errors": errors,
        "oracle_errors": oracle_errors,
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
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home), "LOCALAPPDATA": str(home),
        "XDG_CONFIG_HOME": str(home), "XDG_CACHE_HOME": str(home), "XDG_STATE_HOME": str(home),
        "TEMP": str(home), "TMP": str(home), "TMPDIR": str(home),
        "PYTHONPATH": os.pathsep.join(map(str, imports)), "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8",
        "PYTEST_PLUGINS": "_challenge_pytest_probe", "CHALLENGE_PYTEST_REPORT": str(report),
        "CHALLENGE_PROHIBITED_TESTS": str(support / "prohibited.json"),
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


def run_cell(scratch, seed, command, timeout, fault=None, prohibited=()):
    observation = {"status": "RUNNER_ERROR", "collected": 0, "executed": 0, "returncode": None, "output": ""}
    with tempfile.TemporaryDirectory(prefix="cell-", dir=scratch) as temp:
        area = Path(temp)
        tree, home, support = area / "repo", area / "home", area / "support"
        shutil.copytree(seed, tree, symlinks=True)
        home.mkdir()
        support.mkdir()
        (support / "_challenge_pytest_probe.py").write_text(PYTEST_PROBE, encoding="utf-8", newline="\n")
        (support / "prohibited.json").write_text(json.dumps(prohibited), encoding="utf-8", newline="\n")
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
                    raise ValueError(evidence["oracle_errors"][0])
            elif junit.is_file():
                collected, executed, assertions, errors, failure_excerpt = _junit(junit)
            else:
                raise ValueError("runner produced neither pytest evidence nor {junit} report")
        except (ET.ParseError, OSError, ValueError, KeyError) as error:
            observation["reason"] = str(error)
            return observation, ([], [])
        observation.update(collected=len(collected), executed=len(executed), assertions=len(assertions))
        if errors and returncode:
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
