#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Challenge preservation of a test contract with isolated, commit-bound fault probes."""

from __future__ import annotations

import argparse
import ast
import configparser
import difflib
import fnmatch
import hashlib
import io
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath


DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_FAULTS = 8
DEFAULT_COMMAND = ("python", "-m", "pytest", "-q")
EXIT_CODES = {
    "PRESERVED": 0,
    "WEAKENED": 1,
    "INVALID_FAULT": 2,
    "INVALID_ORACLE": 2,
    "INCONCLUSIVE_CONTRACT_CHANGE": 4,
}
TEST_DIRS = {"test", "tests", "testing", "spec", "specs", "__tests__"}
PYTEST_CONFIGS = {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml"}
MIXED_CONFIGS = {"pyproject.toml", "tox.ini", "setup.cfg"}
DEFAULT_PATTERNS = ("test_*.py", "*_test.py")
OUTPUT_LIMIT = 6000


class Refusal(Exception):
    """An input or observation that cannot support a preservation claim."""


def _git_env():
    return {**{k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")},
            "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1"}


def _git(repo, *args, data=None, standalone=False):
    env = _git_env()
    if standalone:
        env["GIT_CEILING_DIRECTORIES"] = str(repo.parent)
    result = subprocess.run(
        ["git", *args], cwd=repo, env=env, input=data, capture_output=True,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise Refusal(f"git {args[0]} failed: {detail}")
    return result.stdout


def _commit(repo, ref):
    return _git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()


def _snapshot(repo):
    status = _git(repo, "status", "--porcelain=v2", "--branch", "--no-ahead-behind", "-z", "--untracked-files=all")
    header, _, _ = status.partition(b"\0")
    head = header.removeprefix(b"# branch.oid ")
    if head == header or not re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?", head):
        raise Refusal("caller Git status does not identify a committed HEAD")
    return head.decode("ascii"), status


def _relative(name):
    if isinstance(name, PurePath):
        name = name.as_posix()
    path = PurePosixPath(name)
    if (not path.parts or path.as_posix() != name or path.is_absolute() or ".." in path.parts
            or any(c in name for c in '\\:*?"<>|\n\r\t') or PureWindowsPath(name).drive
            or any(part.casefold() == ".git" for part in path.parts)):
        raise Refusal(f"not a portable repository-relative path: {name!r}")
    return path


def _tree(repo, sha):
    entries = {}
    for row in _git(repo, "ls-tree", "-r", "-z", sha).split(b"\0"):
        if row:
            info, name = row.split(b"\t", 1)
            mode, _, oid = info.decode("ascii").split()
            entries[_relative(name.decode("utf-8"))] = (mode, oid)
    return entries


def _materialize(repo, entries, root):
    """Read raw blobs; checkout filters and export attributes must not change the probe."""
    root.mkdir()
    if not entries:
        return
    links = []
    with tempfile.TemporaryFile() as requests:
        for _, oid in entries.values():
            requests.write(oid.encode("ascii") + b"\n")
        requests.seek(0)
        with subprocess.Popen(
            ["git", "cat-file", "--batch"], cwd=repo, env=_git_env(), stdin=requests,
            stdout=subprocess.PIPE,
        ) as child:
            try:
                for name, (mode, oid) in entries.items():
                    header = child.stdout.readline().split()
                    if len(header) != 3 or header[:2] != [oid.encode("ascii"), b"blob"]:
                        raise Refusal(f"cannot materialize Git blob {name} ({mode})")
                    payload = child.stdout.read(int(header[2]))
                    if child.stdout.read(1) != b"\n":
                        raise Refusal(f"truncated Git blob: {name}")
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if mode == "120000":
                        links.append((path, os.fsdecode(payload)))
                    elif mode in {"100644", "100755"}:
                        with path.open("xb") as stream:
                            stream.write(payload)
                        if mode == "100755":
                            path.chmod(0o755)
                    else:
                        raise Refusal(f"unsupported Git tree mode {mode} for {name}")
            finally:
                # Close first so a refusal cannot leave Git blocked on the pipe.
                child.stdout.close()
            if child.wait():
                raise Refusal("git cat-file failed while materializing the challenge tree")
    for path, target in links:
        if Path(target).is_absolute() or PureWindowsPath(target).drive or "\\" in target:
            raise Refusal(f"nonportable symbolic link: {path.relative_to(root)}")
        path.symlink_to(target, target_is_directory=(path.parent / target).is_dir())


def _check_links(root):
    resolved = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in (*dirs, *files):
            path = Path(directory) / name
            if path.is_symlink():
                target = path.resolve()
                if not target.is_relative_to(root):
                    raise Refusal(f"symbolic link escapes the challenge tree: {path.relative_to(root)}")
                resolved[PurePosixPath(path.relative_to(root).as_posix())] = PurePosixPath(target.relative_to(root).as_posix())
    return resolved


def _is_test(path, patterns):
    return (
        bool(TEST_DIRS.intersection(part.casefold() for part in path.parts[:-1]))
        or path.name in {"conftest.py", *PYTEST_CONFIGS}
        or any(fnmatch.fnmatchcase(path.name, pattern) for pattern in patterns)
    )


def _command_paths(argv, all_paths):
    """Resolve repository-owned runner entry points and explicit pytest selectors."""
    paths = set()
    pytest = argv[0] == sys.executable and argv[1:3] == ["-m", "pytest"]
    if pytest:
        for arg in argv[3:]:
            if arg.startswith("--config-file="):
                arg = arg.split("=", 1)[1]
            if not arg.startswith("-"):
                path = PurePosixPath(arg.split("::", 1)[0])
                if path in all_paths:
                    paths.add(path)
    elif len(argv) > 2 and argv[1] == "-m":
        path = PurePosixPath(*argv[2].split("."))
        if not path.name:
            raise Refusal("test command has no Python module name")
        paths.update({path.with_suffix(".py"), path / "__init__.py", path / "__main__.py"} & all_paths)
        paths.update(p / "__init__.py" for p in path.parents if p / "__init__.py" in all_paths)
    else:
        command = argv[1] if argv[0] == sys.executable and len(argv) > 1 else argv[0]
        path = PurePosixPath(command)
        if path in all_paths:
            paths.add(path)
    return paths


def _config(path, name):
    """Separate pytest settings from shared production/project configuration."""
    if path.is_symlink():
        raise Refusal(f"cannot resolve pytest configuration through a symlink: {name}")
    if not path.is_file():
        return {}, {}
    if name.endswith(".toml"):
        with path.open("rb") as stream:
            rest = tomllib.load(stream)
        if name in PYTEST_CONFIGS:
            return rest.get("pytest", {}), {}
        tools = rest.get("tool", {})
        settings = tools.pop("pytest", {})
        if not tools:
            rest.pop("tool", None)
        return settings.get("ini_options", settings), rest
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=", ":"))
    parser.read_string(path.read_text(encoding="utf-8-sig"))
    section = "tool:pytest" if name == "setup.cfg" else "pytest"
    sections = {key: dict(parser[key]) for key in parser}
    return sections.pop(section, {}), {} if name in PYTEST_CONFIGS else sections


def _test_layout(repo, scratch, baseline, head, head_tree, old_cmd, new_cmd, oracle_files):
    all_paths = baseline.keys() | head.keys()
    configs = {path for path in all_paths if path.name in PYTEST_CONFIGS | MIXED_CONFIGS
               and not TEST_DIRS.intersection(part.casefold() for part in path.parts[:-1])}
    command_paths = _command_paths(old_cmd, all_paths) | _command_paths(new_cmd, all_paths)
    explicit = {_relative(path) for path in oracle_files}
    if unknown := explicit - all_paths:
        raise Refusal(f"oracle path is not tracked at base or head: {min(unknown)}")
    config_tree = scratch / "base-config"
    _materialize(repo, {p: baseline[p] for p in sorted(configs & baseline.keys())}, config_tree)
    _check_links(config_tree)
    patterns = set(DEFAULT_PATTERNS)
    overlay_configs = set()
    for path in sorted(configs):
        before, old_rest = _config(config_tree / path, path.name)
        after, new_rest = _config(head_tree / path, path.name)
        for settings in (before, after):
            names = settings.get("python_files", ())
            patterns.update(shlex.split(names) if isinstance(names, str) else names)
        if path.name in MIXED_CONFIGS and before != after:
            if old_rest != new_rest:
                raise Refusal(f"pytest and production configuration both changed in {path}")
            overlay_configs.add(path)
    # Mixed files without test configuration changes stay byte-for-byte at head.
    overlay = (({path for path in all_paths if _is_test(path, patterns)} | command_paths | explicit)
               - (configs - overlay_configs))
    overlay.update(path for path in configs if path.name in PYTEST_CONFIGS)
    return overlay, overlay | configs


def _overlay(repo, scratch, baseline, head, head_tree, test_paths, head_links):
    changed = {path for path in test_paths if baseline.get(path) != head.get(path)}
    overlay, links = head_tree, head_links
    if changed:
        overlay = scratch / "old"
        entries = {p: head[p] for p in head.keys() - changed}
        entries.update({p: baseline[p] for p in changed & baseline.keys()})
        for path in entries:
            if any(parent in entries for parent in path.parents):
                raise Refusal(f"baseline test path conflicts with head production: {path}")
        _materialize(repo, dict(sorted(entries.items())), overlay)
        links = _check_links(overlay)
    source_changes = {p for p in (baseline.keys() | head.keys()) - test_paths if baseline.get(p) != head.get(p)}
    for link, target in links.items():
        crossed = source_changes if link in test_paths else changed
        if any(p == target or target in p.parents or p in target.parents for p in crossed):
            raise Refusal(f"symbolic link crosses changed test and production files: {link}")
    return overlay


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


def _command(command):
    argv = shlex.split(command) if isinstance(command, str) else list(command)
    if not argv or not argv[0]:
        raise Refusal("test command is empty")
    executable = Path(argv[0])
    if executable.name in {"python", "python.exe", "python3", "python3.exe"} and executable == Path(executable.name):
        argv[0] = sys.executable
    elif executable.name in {"pytest", "pytest.exe", "py.test"} and executable == Path(executable.name):
        argv = [sys.executable, "-m", "pytest", *argv[1:]]
    return argv


def _junit(report):
    root = ET.parse(report).getroot()
    if root.tag not in {"testsuite", "testsuites"}:
        raise Refusal("unsupported JUnit root element")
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
        raise Refusal("JUnit evidence does not uniquely identify test cases")
    for suite in (root, *root.iterfind(".//testsuite")):
        total = suite.get("tests")
        if total is not None and int(total) != (len(cases) if suite is root else sum(1 for _ in suite.iter("testcase"))):
            raise Refusal("JUnit total disagrees with the reported test cases")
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
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _run_cell(scratch, seed, command, timeout, fault=None, prohibited=()):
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
            with output.open("wb") as stream, subprocess.Popen(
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
                    raise Refusal(evidence["oracle_errors"][0])
            elif junit.is_file():
                collected, executed, assertions, errors, failure_excerpt = _junit(junit)
            else:
                raise Refusal("runner produced neither pytest evidence nor {junit} report")
        except (Refusal, ET.ParseError, OSError, ValueError, KeyError) as error:
            observation["reason"] = str(error)
            return observation, ([], [])
        observation.update(collected=len(collected), executed=len(executed), assertions=len(assertions))
        if errors:
            observation.update(status="TEST_ERROR", errors=errors[:10])
        elif not executed and (not returncode or using_pytest and returncode == 5):
            observation["status"] = "NO_TESTS"
        elif executed and returncode == 0 and not assertions:
            observation["status"] = "PASS"
        elif executed and returncode == 1 and assertions:
            observation.update(status="ASSERTION_FAILURE", assertion_cases=assertions[:10],
                               failure_excerpt=failure_excerpt or observation["output"] or assertions[0])
        else:
            observation["reason"] = "runner exit status disagrees with its test evidence"
        return observation, (collected, executed)


COMPARE_FLIPS = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.LtE: ast.Gt,
    ast.Gt: ast.LtE, ast.GtE: ast.Lt, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
    ast.In: ast.NotIn, ast.NotIn: ast.In,
}
MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear", "add", "discard", "update",
            "setdefault", "popitem", "sort", "reverse", "difference_update", "intersection_update"}


def _expression_mutation(node, field, value, index=None):
    old = getattr(node, field) if index is None else getattr(node, field)[index]
    if index is None:
        setattr(node, field, value)
    else:
        getattr(node, field)[index] = value
    try:
        return f"({ast.unparse(node)})"
    finally:
        if index is None:
            setattr(node, field, old)
        else:
            getattr(node, field)[index] = old


def _state_target(node):
    return isinstance(node, (ast.Attribute, ast.Subscript)) or (
        isinstance(node, (ast.Tuple, ast.List)) and any(map(_state_target, node.elts)))


def _edits(root, category):
    for node in ast.walk(root):
        if category == "comparison-flip" and isinstance(node, ast.Compare):
            for index, op in enumerate(node.ops):
                yield node, _expression_mutation(node, "ops", COMPARE_FLIPS[type(op)](), index), False
        elif category == "boolean-short-circuit" and isinstance(node, ast.BoolOp):
            op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
            yield node, _expression_mutation(node, "op", op), False
        elif category == "boundary" and isinstance(node, ast.Constant) and type(node.value) is int:
            for delta in (-1, 1):
                yield node, f"({node.value + delta})", False
        elif category == "early-return" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                body = body[1:]
            if body:
                first = body[0]
                if isinstance(first, ast.Return):
                    if first.value is not None and not (isinstance(first.value, ast.Constant) and first.value.value is None):
                        yield first, "return None", False
                elif not getattr(first, "decorator_list", ()):
                    yield first, "return None; ", True
        elif category == "drop-state-mutation" and (
                isinstance(node, (ast.AugAssign, ast.Delete))
                or isinstance(node, ast.Assign) and any(map(_state_target, node.targets))
                or isinstance(node, ast.AnnAssign) and _state_target(node.target)
                or isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute) and node.value.func.attr in MUTATORS):
            yield node, "pass", False


def _patch(name, before, after):
    rows = difflib.unified_diff(list(io.StringIO(before)), list(io.StringIO(after)),
                                f"a/{name}\t", f"b/{name}\t", lineterm="\n")
    return "".join(row if row.endswith("\n") else row + "\n\\ No newline at end of file\n" for row in rows)


def _faults(head_tree, names, limit):
    sources = []
    for name in names:
        try:
            source = (head_tree / name).read_bytes().decode("utf-8")
            root = ast.parse(source, filename=str(name))
        except (SyntaxError, UnicodeError) as error:
            raise Refusal(f"cannot generate faults for {name}: {error}") from error
        lines = list(io.StringIO(source, newline=""))
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        sources.append((name, source, root, lines, offsets))

    def candidates(category):
        for name, source, root, lines, offsets in sources:
            def offset(line, col):
                return offsets[line - 1] + len(lines[line - 1].encode("utf-8")[:col].decode("utf-8"))

            for node, replacement, insertion in _edits(root, category):
                start = offset(node.lineno, node.col_offset)
                end = start if insertion else offset(node.end_lineno, node.end_col_offset)
                if insertion and isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try,
                                                   ast.TryStar, ast.With, ast.AsyncWith, ast.Match,
                                                   ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    indent = lines[node.lineno - 1][:node.col_offset]
                    if indent.strip():
                        continue
                    replacement = "return None\n" + indent
                changed = source[:start] + replacement + source[end:]
                if changed != source:
                    try:
                        compile(changed, str(name), "exec")
                    except SyntaxError:
                        continue
                    yield _patch(name, source, changed), (name,)

    streams = [iter(candidates(category)) for category in (
        "comparison-flip", "boolean-short-circuit", "boundary", "early-return", "drop-state-mutation")]
    seen = set()
    while streams and len(seen) < limit:
        for stream in streams[:]:
            item = next(stream, None)
            if item is None:
                streams.remove(stream)
                continue
            if item[0] not in seen:
                seen.add(item[0])
                yield item
                if len(seen) == limit:
                    return


def _apply_fault(tree, patch, paths):
    payload = patch.encode("utf-8")
    _git(tree, "-c", "apply.ignoreWhitespace=false", "apply", "--whitespace=nowarn", "-",
         data=payload, standalone=True)
    for name in paths:
        path = tree / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise Refusal(f"fault did not leave an ordinary production file: {name}")
        if name.suffix == ".py" and path.is_file():
            compile(path.read_bytes(), str(name), "exec")


def _fault_cells(scratch, old_tree, new_tree, old_cmd, new_cmd, timeout, patch, paths, prohibited):
    # Patch production once. Both cells then receive the exact same bytes,
    # but each runs in a fresh copy with its own tests, home and report files.
    with tempfile.TemporaryDirectory(prefix="fault-", dir=scratch) as area:
        fault_tree = Path(area)
        try:
            for name in paths:
                target = fault_tree / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(new_tree / name, target)
            _apply_fault(fault_tree, patch, paths)
        except (Refusal, OSError, SyntaxError) as error:
            error_type = type(error).__name__
            observation = {"status": "TEST_ERROR", "collected": 0, "executed": 0, "returncode": None,
                           "error_type": error_type, "output": f"{error_type}: {error}"}
            return (observation, ([], [])), (observation, ([], []))
        fault = {name: fault_tree / name if (fault_tree / name).is_file() else None for name in paths}
        return (
            _run_cell(scratch, old_tree, old_cmd, timeout, fault, prohibited),
            _run_cell(scratch, new_tree, new_cmd, timeout, fault),
        )


def _explicit_patch(seed, patch, production):
    if not isinstance(patch, str) or not patch.startswith(("diff ", "--- ", "Index: ")):
        patch = Path(patch).read_bytes().decode("utf-8")
    metadata = _git(seed, "apply", "--numstat", "--summary", "-z", "-",
                    data=patch.encode("utf-8"), standalone=True)
    # Git writes the NUL-terminated numstat records before the textual summary.
    stats, _, summary = metadata.rpartition(b"\0")
    if any(row.lstrip().startswith((b"create mode ", b"rename ", b"copy ", b"mode change "))
           for row in summary.splitlines()):
        raise Refusal("fault must modify existing production files without changing their mode")
    paths = []
    for row in stats.split(b"\0"):
        if row:
            fields = row.split(b"\t", 2)
            if len(fields) != 3 or not fields[2]:
                raise Refusal("fault must modify existing production files, not rename or copy paths")
            path = _relative(fields[2].decode("utf-8"))
            if path not in production:
                raise Refusal(f"fault path is not a tracked regular production file: {path}")
            paths.append(path)
    if not paths:
        raise Refusal("fault patch does not modify any production files")
    return patch, tuple(paths)


def _same_tests(fault, clean, passing):
    collected, executed = fault
    original_collected, original_executed = clean
    return sorted(collected) == sorted(original_collected) and (
        sorted(executed) == sorted(original_executed) if passing else set(executed) <= set(original_executed))


def _challenge(repo, scratch, receipt, old_cmd, new_cmd, target_files, oracle_files, fault_patch, timeout, max_faults):
    base = _tree(repo, receipt["base_sha"])
    head = _tree(repo, receipt["head_sha"])
    new_tree = scratch / "head"
    _materialize(repo, head, new_tree)
    head_links = _check_links(new_tree)
    test_paths, protected = _test_layout(repo, scratch, base, head, new_tree, old_cmd, new_cmd, oracle_files)
    old_tree = _overlay(repo, scratch, base, head, new_tree, test_paths, head_links)
    prohibited = sorted(str(p) for p in head.keys() - test_paths if base.get(p) != head[p])
    cells = receipt["cells"]
    old, old_tests = _run_cell(scratch, old_tree, old_cmd, timeout, prohibited=prohibited)
    new, new_tests = _run_cell(scratch, new_tree, new_cmd, timeout)
    cells.update(clean_old=old, clean_new=new)
    if old["status"] in {"ASSERTION_FAILURE", "TEST_ERROR"}:
        return "INCONCLUSIVE_CONTRACT_CHANGE", "baseline tests fail against clean head production"
    if old["status"] != "PASS" or new["status"] != "PASS":
        return "INVALID_ORACLE", "both clean cells must pass after running at least one test"

    production = {p for p, (mode, _) in head.items() if p not in protected and mode in {"100644", "100755"}}
    try:
        if fault_patch is not None:
            candidates = [_explicit_patch(new_tree, fault_patch, production)]
        else:
            targets = (sorted({_relative(path) for path in target_files}) if target_files else
                       sorted(p for p in production if p.suffix == ".py" and base.get(p) != head[p]))
            for path in targets:
                if path not in production or path.suffix != ".py":
                    raise Refusal(f"target is not a tracked regular production Python file: {path}")
            candidates = _faults(new_tree, targets, max_faults)
        preserved = None
        invalid = None
        for patch, paths in candidates:
            (old, old_evidence), (new, new_evidence) = _fault_cells(
                scratch, old_tree, new_tree, old_cmd, new_cmd, timeout, patch, paths, prohibited,
            )
            trial = {"fault_id": hashlib.sha256(patch.encode("utf-8")).hexdigest(),
                     "fault_old": old, "fault_new": new}
            receipt["faults"].append(trial)
            old_status, new_status = old["status"], new["status"]
            if (old_status not in {"PASS", "ASSERTION_FAILURE"} or new_status not in {"PASS", "ASSERTION_FAILURE"}
                    or not _same_tests(old_evidence, old_tests, old_status == "PASS")
                    or not _same_tests(new_evidence, new_tests, new_status == "PASS")):
                invalid = trial
                continue
            if old_status == "PASS":
                continue
            if new_status == "PASS":
                cells.update(fault_old=old, fault_new=new)
                receipt.update(fault_id=trial["fault_id"], fault_patch=patch,
                               old_failure_excerpt=old["failure_excerpt"],
                               new_output=new["output"])
                return "WEAKENED", "a baseline assertion detects a fault that head tests miss"
            preserved = (trial, patch)
        selected = invalid or (preserved[0] if preserved else None) or (
            receipt["faults"][-1] if receipt["faults"] else None)
        if selected:
            cells.update(fault_old=selected["fault_old"], fault_new=selected["fault_new"])
        if invalid:
            return "INVALID_FAULT", "a fault cell failed outside a verified test assertion or changed test coverage"
        if preserved:
            receipt.update(fault_id=preserved[0]["fault_id"], fault_patch=preserved[1])
            return "PRESERVED", "head tests caught each fault detected by the baseline tests"
        return "INVALID_FAULT", "no fault was detected by a verified baseline assertion"
    except (Refusal, OSError, UnicodeError, ValueError) as error:
        return "INVALID_FAULT", str(error)


def run_challenge(repo, base, head="HEAD", *, old_cmd=DEFAULT_COMMAND, new_cmd=DEFAULT_COMMAND,
                  target_files=(), oracle_files=(), fault_patch=None, timeout=DEFAULT_TIMEOUT,
                  max_faults=DEFAULT_MAX_FAULTS):
    """Run the clean and fault cells, returning a JSON-ready receipt; never check out into repo."""
    receipt = {"status": "INVALID_ORACLE", "base_sha": None, "head_sha": None, "cells": {}, "faults": []}
    try:
        if not math.isfinite(timeout) or timeout <= 0 or not isinstance(max_faults, int) or max_faults < 1:
            raise Refusal("timeout and max_faults must be positive")
        if fault_patch is not None and target_files:
            raise Refusal("choose either --fault-patch or --target-file")
        old_cmd, new_cmd = _command(old_cmd), _command(new_cmd)
        receipt.update(old_cmd=old_cmd, new_cmd=new_cmd)
        root = Path(_git(Path(repo).resolve(), "rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
        for command in (old_cmd, new_cmd):
            executable = Path(command[0])
            if executable.is_absolute() and executable.resolve() != Path(sys.executable).resolve():
                if executable.resolve().is_relative_to(root):
                    raise Refusal(f"test executable must not use the caller checkout: {executable}")
            if any(Path(arg).is_absolute() and Path(arg).resolve().is_relative_to(root) for arg in command[1:]):
                raise Refusal("test command uses an absolute path inside the caller checkout; use a sandbox-relative path")
        before = _snapshot(root)
        try:
            receipt.update(
                base_sha=_commit(root, base),
                head_sha=before[0] if head in ("HEAD", before[0]) else _commit(root, head),
            )
            temporary_root = Path(tempfile.gettempdir()).resolve()
            if temporary_root.is_relative_to(root):
                raise Refusal("temporary root is inside the caller repository")
            with tempfile.TemporaryDirectory(prefix="challenge-", dir=temporary_root) as temporary:
                status, reason = _challenge(root, Path(temporary), receipt, old_cmd, new_cmd,
                                            target_files, oracle_files, fault_patch, timeout, max_faults)
        finally:
            if _snapshot(root) != before:
                raise Refusal("caller Git HEAD or working-tree status changed during Challenge")
        receipt.update(status=status, reason=reason)
    except (Refusal, OSError, RuntimeError, ValueError, configparser.Error) as error:
        receipt.update(reason=str(error))
    return receipt


def _trial_cases(manifest):
    packet = json.loads(manifest.read_text(encoding="utf-8"))
    evidence = "public_commit_trial"
    if not isinstance(packet, dict) or packet.get("evidence_class") != evidence:
        raise Refusal(f"evidence_class must be {evidence!r}; synthetic regression fixtures are not trial cases")
    cases = packet.get("cases")
    if not isinstance(cases, list) or not cases:
        raise Refusal("cases must be a nonempty list")
    ids, pins = set(), set()
    fields = {"id", "repository", "base", "head", "expected", "pytest_node", "fault_patch", "rationale"}
    for index, case in enumerate(cases):
        if not isinstance(case, dict) or set(case) != fields or not all(
            isinstance(value, str) and value.strip() for value in case.values()
        ):
            raise Refusal(f"cases[{index}] must contain these nonempty string fields: {', '.join(sorted(fields))}")
        name, repository, base, head = (case[key] for key in ("id", "repository", "base", "head"))
        if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository):
            raise Refusal(f"{name}: repository must be a public GitHub owner/name")
        if base == head or not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
            raise Refusal(f"{name}: base and head must be distinct full GitHub commit SHAs")
        pin = (repository, base, head)
        if name in ids or pin in pins:
            raise Refusal(f"{name}: duplicate trial id or commit pair")
        ids.add(name)
        pins.add(pin)
        if case["expected"] not in {"weakened", "legitimate"}:
            raise Refusal(f"{name}: expected must be 'weakened' or 'legitimate'")
        test_path = case["pytest_node"].split("::", 1)[0]
        if test_path.startswith("-") or _relative(test_path).suffix != ".py" or not case["fault_patch"].startswith("diff --git "):
            raise Refusal(f"{name}: need a repository-relative Python pytest node and an inline Git fault patch")
    return cases


def _trial_report(manifest, checkout_specs, timeout):
    """Measure a curated public sample; local objects reproduce pins but cannot attest publication."""
    from statistics import median
    from time import perf_counter

    if not math.isfinite(timeout) or timeout <= 0:
        raise Refusal("--timeout must be positive")
    cases = _trial_cases(manifest)
    repositories = {case["repository"] for case in cases}
    checkouts = {}
    for spec in checkout_specs:
        repository, _, path = spec.partition("=")
        if repository not in repositories or not path or repository in checkouts:
            raise Refusal(f"invalid or duplicate --trial-checkout {spec!r}; use a manifest repository=path")
        checkout = Path(path).resolve()
        try:
            root = Path(_git(checkout, "rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
        except (Refusal, FileNotFoundError):
            root = None
        checkouts[repository] = checkout if root == checkout else None

    report = {"evidence_class": "public_commit_trial", "executed": 0, "unavailable_external": 0,
              "weakened_detected": 0, "clean_false_blocks": 0, "inconclusive": 0, "cases": []}
    durations = []
    for case in cases:
        repository, base, head = (case[key] for key in ("repository", "base", "head"))
        row = {key: case[key] for key in ("id", "expected", "repository", "base", "head", "pytest_node")}
        report["cases"].append(row)
        checkout = checkouts.get(repository)
        unavailable = "checkout not supplied or not a Git checkout root" if checkout is None else None
        if checkout is not None:
            for sha in (base, head):
                try:
                    resolved = _commit(checkout, sha)
                except Refusal:
                    resolved = None
                if resolved != sha:
                    unavailable = f"pinned commit not available in checkout: {sha}"
                    break
        if unavailable:
            row.update(status="UNAVAILABLE_EXTERNAL", reason=unavailable)
            report["unavailable_external"] += 1
            continue

        node = case["pytest_node"]
        test_path = node.split("::", 1)[0]
        if not _git(checkout, "diff", "--no-ext-diff", "--name-only", base, head, "--", f":(literal){test_path}"):
            raise Refusal(f"{case['id']}: pinned pair does not change selected test file {test_path}")
        command = (sys.executable, "-m", "pytest", "-q", "--", node)
        start = perf_counter()
        receipt = run_challenge(checkout, base, head, old_cmd=command, new_cmd=command,
                                fault_patch=case["fault_patch"], timeout=timeout)
        durations.append(perf_counter() - start)
        status = receipt["status"]
        row.update(status=status, reason=receipt["reason"],
                   cells={name: cell["status"] for name, cell in receipt["cells"].items()})
        if "fault_id" in receipt:
            row["fault_id"] = receipt["fault_id"]
        if status == "WEAKENED":
            report["weakened_detected" if case["expected"] == "weakened" else "clean_false_blocks"] += 1
        elif status != "PRESERVED":
            report["inconclusive"] += 1
    report.update(executed=len(durations), median_seconds=round(median(durations), 3) if durations else None)
    return report


def add_arguments(parser):
    parser.add_argument("--repo", default=".", help="Git repository (default: current directory)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base", help="baseline test commit")
    mode.add_argument("--trial-manifest", type=Path,
                      help="measure pinned public commit feasibility cases (no automatic fetch; not a merge verdict)")
    parser.add_argument("--trial-checkout", action="append", default=[], metavar="OWNER/REPO=PATH",
                        help="trusted local checkout for a repository in the trial; repeatable")
    parser.add_argument("--head", default="HEAD", help="head production and test commit (default: HEAD)")
    for arm in ("old", "new"):
        parser.add_argument(f"--{arm}-cmd", default=DEFAULT_COMMAND,
                            help="POSIX-shlex command; pytest is detected automatically; other runners must "
                                 "write JUnit to {junit} (default: python -m pytest -q)")
    parser.add_argument("--oracle-file", action="append", default=[],
                        help="additional tracked oracle or support file to overlay from base; repeatable")
    faults = parser.add_mutually_exclusive_group()
    faults.add_argument("--target-file", action="append", default=[],
                        help="head production Python file to mutate; repeatable (default: changed production Python)")
    faults.add_argument("--fault-patch", type=Path, help="exact Git patch against head production files")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"per-cell command timeout in seconds (default: {DEFAULT_TIMEOUT:g})")
    parser.add_argument("--max-faults", type=int, default=DEFAULT_MAX_FAULTS,
                        help=f"maximum generated faults (default: {DEFAULT_MAX_FAULTS})")


def run_cli(args):
    if args.trial_manifest:
        if (args.repo != "." or args.head != "HEAD" or args.old_cmd != DEFAULT_COMMAND or args.new_cmd != DEFAULT_COMMAND
                or args.target_file or args.oracle_file or args.fault_patch or args.max_faults != DEFAULT_MAX_FAULTS):
            print("Challenge trial uses the manifest's pins, pytest node and fault patch; supply repositories with --trial-checkout",
                  file=sys.stderr)
            return 2
        try:
            report = _trial_report(args.trial_manifest, args.trial_checkout, args.timeout)
        except (Refusal, OSError, ValueError) as error:
            print(f"Challenge trial: {error}", file=sys.stderr)
            return 2
        print(json.dumps(report, indent=2))
        return 0
    if args.trial_checkout:
        print("--trial-checkout requires --trial-manifest", file=sys.stderr)
        return 2
    receipt = run_challenge(args.repo, args.base, args.head, old_cmd=args.old_cmd, new_cmd=args.new_cmd,
                            target_files=args.target_file, oracle_files=args.oracle_file,
                            fault_patch=args.fault_patch, timeout=args.timeout, max_faults=args.max_faults)
    print(json.dumps(receipt, indent=2))
    return EXIT_CODES[receipt["status"]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    return run_cli(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
