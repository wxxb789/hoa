from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Status = Literal["PASS", "FAIL", "SKIP", "BOUNDARY"]

SCHEMA_VERSION = 1
MAX_LINES_PER_CHECK = 25
MAX_TOTAL_FAILURE_LINES = 120
DEFAULT_CMD_TIMEOUT_SECS = 300.0
PYTEST_CMD_TIMEOUT_SECS = 1200.0
WAIT_POLL_INTERVAL_SECS = 0.25
NON_LF_INDEX_MODES = frozenset({"i/crlf", "i/mixed"})

HARNESS_DIR = Path(os.path.realpath(__file__)).parent
REPO_ROOT = HARNESS_DIR.parent

RUFF_TARGETS: tuple[str, ...] = (
    ".harness",
    "evals",
    "skills",
    "hermes-skills",
    "src",
    "tests",
)
RUFF_FORMAT_TARGETS: tuple[str, ...] = (
    ".harness/check.py",
    ".harness/tests/test_check_runner.py",
    ".harness/tests/test_ci_parity.py",
)


@dataclass(frozen=True)
class CheckResult:
    status: Status
    detail: str
    lines: tuple[str, ...] = ()
    setup_error: bool = False


@dataclass(frozen=True)
class CheckSpec:
    id: str
    title: str
    group: str
    run: Callable[[Path], CheckResult]
    required: bool = True


@dataclass(frozen=True)
class ExecutedCheck:
    spec: CheckSpec
    status: Status
    detail: str
    ms: int
    lines: tuple[str, ...] = field(default_factory=tuple)
    setup_error: bool = False


@dataclass(frozen=True)
class CmdOutcome:
    returncode: int | None
    stdout: str
    stderr: str
    setup_error: bool = False
    timed_out: bool = False
    timeout_detail: str = ""


def _creation_flags() -> int:
    if sys.platform != "win32":
        return 0
    return subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def _resolve_executable(name: str) -> str | None:
    if os.path.isabs(name) and os.path.isfile(name):
        # Preserve symlink paths (e.g. POSIX uv venv python symlinks) so child
        # interpreters stay inside the active virtual environment.
        return name
    return shutil.which(name)


def _normalize_lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return [line for line in normalized.split("\n") if line.strip()]


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        taskkill = shutil.which("taskkill")
        if taskkill is not None:
            try:
                _ = subprocess.run(
                    [taskkill, "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            proc.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        _ = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _read_temp_output(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _wait_for_process(
    proc: subprocess.Popen[bytes],
    cmd: Sequence[str],
    timeout: float,
) -> int:
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            rc = proc.poll()
            if rc is not None:
                return rc
            raise subprocess.TimeoutExpired(cmd, timeout)
        # Poll in bounded slices so Windows CPython wakes promptly for Ctrl-C.
        try:
            return proc.wait(timeout=min(WAIT_POLL_INTERVAL_SECS, remaining))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(cmd, timeout) from None


def _run_cmd(
    argv: Sequence[str],
    cwd: Path,
    *,
    timeout: float = DEFAULT_CMD_TIMEOUT_SECS,
) -> CmdOutcome:
    executable = _resolve_executable(argv[0])
    if executable is None:
        return CmdOutcome(None, "", f"executable not found on PATH: {argv[0]}")

    # Spawn native executables directly without a shell; refuse Windows .cmd/.bat shims.
    if sys.platform == "win32" and Path(executable).suffix.lower() in (".cmd", ".bat"):
        return CmdOutcome(
            None,
            "",
            f"refusing Windows batch shim without shell: {executable}",
            setup_error=True,
        )

    cmd = [executable, *argv[1:]]
    real_cwd = os.path.realpath(cwd)
    with tempfile.TemporaryDirectory(
        prefix="hoa-check-", ignore_cleanup_errors=True
    ) as tmpdir:
        out_path = Path(tmpdir) / "stdout.txt"
        err_path = Path(tmpdir) / "stderr.txt"
        timed_out = False
        timeout_msg = ""
        rc: int | None = None
        try:
            with out_path.open("wb") as out_f, err_path.open("wb") as err_f:
                if sys.platform == "win32":
                    proc = subprocess.Popen(
                        cmd,
                        cwd=real_cwd,
                        stdin=subprocess.DEVNULL,
                        stdout=out_f,
                        stderr=err_f,
                        creationflags=_creation_flags(),
                    )
                else:
                    proc = subprocess.Popen(
                        cmd,
                        cwd=real_cwd,
                        stdin=subprocess.DEVNULL,
                        stdout=out_f,
                        stderr=err_f,
                        start_new_session=True,
                    )
                try:
                    rc = _wait_for_process(proc, cmd, timeout)
                except subprocess.TimeoutExpired:
                    _terminate_process_tree(proc)
                    timed_out = True
                    timeout_msg = f"command timed out after {timeout:g}s: {argv[0]}"
                    rc = -1
                except KeyboardInterrupt:
                    _terminate_process_tree(proc)
                    raise
        except OSError as exc:
            return CmdOutcome(
                None, "", f"failed to launch {argv[0]}: {exc}", setup_error=True
            )
        try:
            stdout = _read_temp_output(out_path)
            stderr = _read_temp_output(err_path)
        except OSError as exc:
            detail = f"failed to read captured output for {argv[0]}: {exc}"
            if timed_out:
                detail = f"{timeout_msg}\n{detail}"
            return CmdOutcome(
                None,
                "",
                detail,
                setup_error=True,
                timed_out=timed_out,
                timeout_detail=timeout_msg,
            )
        if timed_out:
            combined_err = f"{timeout_msg}\n{stderr}".strip()
            return CmdOutcome(
                -1,
                stdout,
                combined_err,
                timed_out=True,
                timeout_detail=timeout_msg,
            )
        return CmdOutcome(rc, stdout, stderr)


def _failure_lines(outcome: CmdOutcome, *, tail: bool = False) -> tuple[str, ...]:
    lines = _normalize_lines(f"{outcome.stdout}\n{outcome.stderr}")
    if outcome.timed_out:
        rest = [line for line in lines if line != outcome.timeout_detail]
        budget = MAX_LINES_PER_CHECK - 1
        trimmed = rest[-budget:] if tail else rest[:budget]
        return (outcome.timeout_detail, *trimmed)
    return tuple(lines[-MAX_LINES_PER_CHECK:] if tail else lines[:MAX_LINES_PER_CHECK])


def _outcome_to_result(
    outcome: CmdOutcome, *, ok_fallback: str, tail: bool = False
) -> CheckResult:
    if outcome.setup_error:
        return CheckResult(
            "FAIL", outcome.stderr, _failure_lines(outcome, tail=tail), setup_error=True
        )
    if outcome.returncode is None:
        return CheckResult("SKIP", outcome.stderr)
    if outcome.returncode == 0:
        lines = _normalize_lines(f"{outcome.stdout}\n{outcome.stderr}")
        summary = lines[-1] if lines else ok_fallback
        return CheckResult("PASS", summary)
    detail = (
        outcome.timeout_detail if outcome.timed_out else f"exit {outcome.returncode}"
    )
    return CheckResult("FAIL", detail, _failure_lines(outcome, tail=tail))


def _run_py_script(
    root: Path,
    rel_path: str,
    args: Sequence[str] = (),
    *,
    ok_fallback: str = "ok",
    tail: bool = False,
    timeout: float = DEFAULT_CMD_TIMEOUT_SECS,
) -> CheckResult:
    script = root / rel_path
    if not script.is_file():
        return CheckResult("FAIL", f"missing script: {rel_path}", setup_error=True)
    outcome = _run_cmd([sys.executable, str(script), *args], cwd=root, timeout=timeout)
    return _outcome_to_result(outcome, ok_fallback=ok_fallback, tail=tail)


def _check_unfettered(root: Path) -> CheckResult:
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    args = ("--event",) if event_name else ()
    return _run_py_script(
        root,
        ".harness/checks/check_unfettered.py",
        args,
        ok_fallback="unfettered landing zone clean",
    )


def _check_public_privacy(root: Path) -> CheckResult:
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    pr_base = os.environ.get("PR_BASE_SHA", "").strip()
    args = ("--base", pr_base) if event_name == "pull_request" and pr_base else ()
    return _run_py_script(
        root,
        ".harness/checks/check_public_privacy.py",
        args,
        ok_fallback="public privacy clean",
    )


def _check_frontmatter(root: Path) -> CheckResult:
    return _run_py_script(
        root, ".harness/checks/check_frontmatter.py", ok_fallback="frontmatter clean"
    )


def _check_contract_graph(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        ".harness/checks/check_contract_graph.py",
        ok_fallback="contract graph clean",
    )


def _check_skill_links(root: Path) -> CheckResult:
    return _run_py_script(
        root, ".harness/checks/check_skill_links.py", ok_fallback="skill links clean"
    )


def _check_pep723_imports(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        ".harness/checks/check_pep723_imports.py",
        ok_fallback="PEP 723 imports clean",
    )


def _check_external_skills(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        ".harness/checks/check_external_skills.py",
        ok_fallback="external skills manifest clean",
    )


def _check_skill_hygiene(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        ".harness/checks/check_skill_hygiene.py",
        ok_fallback="skill hygiene clean",
    )


def _check_doc_hygiene(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        ".harness/checks/check_doc_hygiene.py",
        ("--repo", str(root)),
        ok_fallback="doc hygiene clean",
    )


def _check_catalog_index(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        ".harness/generate_index.py",
        ("--check",),
        ok_fallback="catalog indexes up to date",
    )


def _check_vendor_shared(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        ".harness/vendor_shared.py",
        ("--check",),
        ok_fallback="vendored shared files up to date",
    )


def _check_skill_revisions(root: Path) -> CheckResult:
    if os.environ.get("GITHUB_EVENT_NAME", "").strip() != "pull_request":
        return CheckResult("SKIP", "not a pull_request event")
    return _run_py_script(
        root,
        ".harness/version.py",
        ("check-revisions",),
        ok_fallback="skill revisions clean",
    )


def _check_ruff_lint(root: Path) -> CheckResult:
    outcome = _run_cmd(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--config",
            str(root / "ruff.toml"),
            "--force-exclude",
            *RUFF_TARGETS,
        ],
        cwd=root,
    )
    return _outcome_to_result(outcome, ok_fallback="ruff check clean")


def _check_ruff_format(root: Path) -> CheckResult:
    outcome = _run_cmd(
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--check",
            "--config",
            str(root / "ruff.toml"),
            *RUFF_FORMAT_TARGETS,
        ],
        cwd=root,
    )
    return _outcome_to_result(outcome, ok_fallback="ruff format clean")


def _check_pytest_core(root: Path) -> CheckResult:
    # Run non-eval pytest suites (evals/ tests live in --group evals).
    workers = "4" if sys.platform == "win32" else "auto"
    outcome = _run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "-n",
            workers,
            "--dist",
            "load",
            ".harness/tests",
            "skills",
            "hermes-skills",
            "tests",
        ],
        cwd=root,
        timeout=PYTEST_CMD_TIMEOUT_SECS,
    )
    return _outcome_to_result(outcome, ok_fallback="pytest core passed", tail=True)


def _check_hermes_routing_inventory(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        "hermes-skills/hermes-models/scripts/tests/test-routing-inventory.py",
        ok_fallback="hermes routing inventory passed",
        tail=True,
    )


def _check_hermes_provider_metadata(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        "hermes-skills/hermes-models/scripts/tests/test-provider-metadata.py",
        ok_fallback="hermes provider metadata passed",
        tail=True,
    )


def _check_gdd_verdict_matrix(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        "skills/engineering/gdd/scripts/tests/test_verdict_matrix.py",
        ok_fallback="gdd verdict matrix passed",
        tail=True,
    )


def _check_gdd_mutate_verdict_matrix(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        "skills/engineering/gdd/scripts/tests/mutate_verdict_matrix.py",
        ok_fallback="gdd mutation harness passed",
        tail=True,
        timeout=300.0,
    )


def _parse_non_lf_paths(stdout: str) -> list[tuple[str, str]]:
    offenders: list[tuple[str, str]] = []
    for raw in stdout.replace("\r\n", "\n").split("\n"):
        if not raw:
            continue
        meta, sep, path = raw.partition("\t")
        if not sep:
            continue
        for token in meta.split():
            if token in NON_LF_INDEX_MODES:
                offenders.append((path, token))
                break
    return offenders


def _check_eol(root: Path) -> CheckResult:
    outcome = _run_cmd(["git", "ls-files", "--eol"], cwd=root)
    if outcome.setup_error:
        return CheckResult("FAIL", outcome.stderr, setup_error=True)
    if outcome.returncode is None:
        return CheckResult("SKIP", outcome.stderr)
    if outcome.returncode != 0:
        detail = (
            outcome.timeout_detail
            if outcome.timed_out
            else f"git ls-files --eol failed (exit {outcome.returncode})"
        )
        return CheckResult("FAIL", detail, _failure_lines(outcome))
    tracked = sum(1 for line in outcome.stdout.splitlines() if "\t" in line)
    if tracked == 0:
        return CheckResult(
            "FAIL", "git ls-files --eol returned 0 tracked files (empty instrument)"
        )
    offenders = _parse_non_lf_paths(outcome.stdout)
    if not offenders:
        return CheckResult("PASS", f"{tracked} tracked files LF-clean")
    return CheckResult(
        "FAIL",
        f"{len(offenders)} tracked file(s) with non-LF index EOL",
        tuple(
            f"{path}:1: tracked with {mode}"
            for path, mode in offenders[:MAX_LINES_PER_CHECK]
        ),
    )


def _check_trigger_evals(root: Path) -> CheckResult:
    return _run_py_script(
        root,
        "evals/run_trigger_evals.py",
        ok_fallback="trigger cases validated",
    )


def _check_evals_pytest(root: Path) -> CheckResult:
    outcome = _run_cmd(
        [sys.executable, "-m", "pytest", "-q", "evals"],
        cwd=root,
        timeout=DEFAULT_CMD_TIMEOUT_SECS,
    )
    return _outcome_to_result(outcome, ok_fallback="evals pytest passed", tail=True)


DEFAULT_CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec("unfettered", "Unfettered landing zone", "core", _check_unfettered),
    CheckSpec("public-privacy", "Public privacy scan", "core", _check_public_privacy),
    CheckSpec("frontmatter", "Skill frontmatter", "core", _check_frontmatter),
    CheckSpec("contract-graph", "Contract graph", "core", _check_contract_graph),
    CheckSpec("skill-links", "Skill links", "core", _check_skill_links),
    CheckSpec(
        "pep723-imports",
        "PEP 723 isolated script imports",
        "core",
        _check_pep723_imports,
    ),
    CheckSpec(
        "external-skills",
        "External skills manifest",
        "core",
        _check_external_skills,
    ),
    CheckSpec("skill-hygiene", "Skill hygiene", "core", _check_skill_hygiene),
    CheckSpec("doc-hygiene", "Document hygiene", "core", _check_doc_hygiene),
    CheckSpec("catalog-index", "Catalog index drift", "core", _check_catalog_index),
    CheckSpec(
        "vendor-shared", "Vendored shared scripts drift", "core", _check_vendor_shared
    ),
    CheckSpec(
        "skill-revisions",
        "PR bumps changed skills revision",
        "core",
        _check_skill_revisions,
        required=False,
    ),
    CheckSpec("ruff-lint", "Ruff lint passes", "core", _check_ruff_lint),
    CheckSpec("ruff-format", "Ruff formatting matches", "core", _check_ruff_format),
    CheckSpec("eol", "Tracked text files use LF", "core", _check_eol),
    CheckSpec("pytest-core", "Core pytest suite passes", "core", _check_pytest_core),
    CheckSpec(
        "hermes-routing-inventory",
        "hermes-models routing inventory",
        "core",
        _check_hermes_routing_inventory,
    ),
    CheckSpec(
        "hermes-provider-metadata",
        "hermes-models provider metadata",
        "core",
        _check_hermes_provider_metadata,
    ),
    CheckSpec(
        "gdd-verdict-matrix",
        "gdd verdict matrix",
        "core",
        _check_gdd_verdict_matrix,
    ),
    CheckSpec(
        "gdd-mutate-verdict-matrix",
        "gdd merge-gate mutation harness",
        "core",
        _check_gdd_mutate_verdict_matrix,
    ),
    CheckSpec(
        "trigger-evals", "Trigger cases offline gate", "evals", _check_trigger_evals
    ),
    CheckSpec(
        "pytest-evals", "Evals pytest suite passes", "evals", _check_evals_pytest
    ),
)


def _known_groups(checks: Sequence[CheckSpec]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(check.group for check in checks))


def _parse_args(
    argv: Sequence[str], checks: Sequence[CheckSpec]
) -> tuple[str | None, bool, bool, str | None]:
    group: str | None = None
    list_only = False
    as_json = False
    help_requested = False
    other_flags = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--list":
            list_only = True
            other_flags = True
        elif arg == "--json":
            as_json = True
            other_flags = True
        elif arg == "--group":
            if group is not None:
                return None, False, False, "duplicate --group argument"
            if idx + 1 >= len(argv):
                return None, False, False, "missing value for --group"
            group = argv[idx + 1]
            other_flags = True
            idx += 1
        elif arg.startswith("--group="):
            if group is not None:
                return None, False, False, "duplicate --group argument"
            group = arg.split("=", 1)[1]
            other_flags = True
        elif arg in ("-h", "--help"):
            help_requested = True
        else:
            return None, False, False, f"unknown argument: {arg}"
        idx += 1
    if help_requested:
        if other_flags:
            return None, False, False, "--help cannot be combined with other flags"
        return None, False, False, "__HELP__"
    groups = _known_groups(checks)
    if group is not None and group not in groups:
        valid = ", ".join(groups) or "(none)"
        return None, False, False, f"unknown group {group!r}; valid groups: {valid}"
    return group, list_only, as_json, None


def _usage() -> str:
    return "usage: check.py [--group <name>] [--list] [--json]"


def _is_required(spec: CheckSpec) -> bool:
    if spec.required:
        return True
    return (
        spec.id == "skill-revisions"
        and os.environ.get("GITHUB_EVENT_NAME", "").strip() == "pull_request"
    )


def execute_checks(
    checks: Sequence[CheckSpec], root: Path
) -> tuple[bool, bool, list[str], list[ExecutedCheck]]:
    executed: list[ExecutedCheck] = []
    partial: list[str] = []
    failed = False
    setup_error = False
    ran_count = 0
    for spec in checks:
        t0 = time.perf_counter()
        try:
            raw = spec.run(root)
        except OSError as exc:
            raw = CheckResult("FAIL", f"launch error: {exc}", setup_error=True)
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        status: Status = raw.status
        detail = raw.detail
        if raw.setup_error:
            setup_error = True
            status = "FAIL"
        elif _is_required(spec) and status != "PASS":
            if status in ("SKIP", "BOUNDARY"):
                detail = f"required check returned {status}: {detail}"
            status = "FAIL"
        if status in ("PASS", "FAIL"):
            ran_count += 1
        if status == "FAIL":
            failed = True
        elif status in ("SKIP", "BOUNDARY"):
            partial.append(spec.id)
        executed.append(
            ExecutedCheck(spec, status, detail, elapsed_ms, raw.lines, raw.setup_error)
        )
    if ran_count == 0:
        return False, setup_error, partial, executed
    return not failed, setup_error, partial, executed


def _render_human(
    ok: bool, partial: Sequence[str], executed: Sequence[ExecutedCheck]
) -> str:
    out: list[str] = []
    remaining_budget = MAX_TOTAL_FAILURE_LINES
    for item in executed:
        out.append(f"== {item.spec.title}")
        secs = item.ms / 1000.0
        out.append(f"{item.status:<4}  {item.spec.title} ({item.detail}) [{secs:.2f}s]")
        if item.status == "FAIL" and item.lines and remaining_budget > 0:
            shown = item.lines[: min(MAX_LINES_PER_CHECK, remaining_budget)]
            for line in shown:
                out.append(f"  {line}")
            remaining_budget -= len(shown)
            hidden = len(item.lines) - len(shown)
            if hidden > 0:
                out.append(f"  ... ({hidden} more line(s) truncated)")
    out.append("")
    if executed:
        out.append("Timing (slowest first):")
        for item in sorted(executed, key=lambda c: c.ms, reverse=True):
            out.append(f"  {item.ms / 1000.0:6.2f}s  {item.spec.id}")
    passed_n = sum(1 for item in executed if item.status == "PASS")
    failed_n = sum(1 for item in executed if item.status == "FAIL")
    skipped_n = sum(1 for item in executed if item.status in ("SKIP", "BOUNDARY"))
    out.append(f"{passed_n} passed, {failed_n} failed, {skipped_n} skipped")
    if passed_n + failed_n == 0:
        out.append("GATE: FAIL (no checks executed)")
    elif not ok:
        out.append("GATE: FAIL")
    elif partial:
        out.append(f"GATE: PASS (partial: {', '.join(partial)})")
    else:
        out.append("GATE: PASS")
    return "\n".join(out)


def _render_json(
    ok: bool, partial: Sequence[str], executed: Sequence[ExecutedCheck]
) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "ok": ok,
        "partial": list(partial),
        "checks": [
            {
                "id": item.spec.id,
                "status": item.status,
                "detail": item.detail,
                "ms": item.ms,
            }
            for item in executed
        ],
    }
    return json.dumps(payload, indent=2)


def main(
    argv: Sequence[str] | None = None,
    *,
    checks: Sequence[CheckSpec] = DEFAULT_CHECKS,
    root: Path = REPO_ROOT,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    group, list_only, as_json, err = _parse_args(args, checks)
    if err == "__HELP__":
        print(_usage())
        return 0
    if err is not None:
        print(f"error: {err}\n{_usage()}", file=sys.stderr)
        return 2

    selected = [c for c in checks if group is None or c.group == group]
    if list_only:
        if as_json:
            payload = {
                "schema_version": SCHEMA_VERSION,
                "groups": list(_known_groups(checks)),
                "checks": [
                    {
                        "id": c.id,
                        "group": c.group,
                        "title": c.title,
                        "required": _is_required(c),
                    }
                    for c in selected
                ],
            }
            print(json.dumps(payload, indent=2))
        else:
            for c in selected:
                req = "required" if _is_required(c) else "optional"
                print(f"{c.id}\t{c.group}\t{req}\t{c.title}")
        return 0

    ok, setup_error, partial, executed = execute_checks(selected, root)
    if as_json:
        print(_render_json(ok, partial, executed))
    else:
        print(_render_human(ok, partial, executed))
    if setup_error:
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
