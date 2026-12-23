"""HOA harness runner: single entrypoint for static gates, secret scan, and test suites."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from enum import StrEnum
from pathlib import Path

HARNESS_DIR = Path(os.path.realpath(__file__)).parent
REPO_ROOT = HARNESS_DIR.parent
for _p in (HARNESS_DIR, HARNESS_DIR / "lib", HARNESS_DIR / "checks"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_index  # noqa: E402
import generate_manifests  # noqa: E402
import vendor_shared  # noqa: E402
from checks import (  # noqa: E402
    check_contract_graph,
    check_doc_hygiene,
    check_external_skills,
    check_frontmatter,
    check_pep723_imports,
    check_public_privacy,
    check_secrets,
    check_skill_hygiene,
    check_skill_links,
)
from lib.proc import (  # noqa: E402
    DEFAULT_CMD_TIMEOUT_SECS,
    MAX_LINES_PER_CHECK,
    WAIT_POLL_INTERVAL_SECS,
    CmdOutcome,
    _read_temp_output,
    creation_flags as _creation_flags,
    failure_lines as _failure_lines,
    normalize_lines as _normalize_lines,
    resolve_executable as _resolve_executable,
    run_cmd as _run_cmd,
    terminate_process_tree as _terminate_process_tree,
)
from lib.result import (  # noqa: E402
    CheckContext,
    CheckResult,
    CheckSpec,
    ExecutedCheck,
    Status,
    outcome_to_result as _outcome_to_result,
)

SCHEMA_VERSION = 1
MAX_TOTAL_FAILURE_LINES = 120
PYTEST_CMD_TIMEOUT_SECS = 1200.0

RUFF_TARGETS: tuple[str, ...] = (
    ".harness",
    "evals",
    "extensions",
    "skills",
    "src",
    "tests",
)
RUFF_FORMAT_TARGETS: tuple[str, ...] = (
    ".harness/check.py",
    ".harness/lib/proc.py",
    ".harness/lib/result.py",
    ".harness/lib/worktree.py",
    ".harness/checks/check_secrets.py",
    ".harness/checks/check_skill_hygiene.py",
    ".harness/tests/ci_parity_helpers.py",
    ".harness/tests/test_check_runner.py",
    ".harness/tests/test_check_skill_hygiene.py",
    ".harness/tests/test_ci_parity.py",
    ".harness/tests/test_wheel_packaging.py",
    "src/hoa_cli/personal",
    "src/hoa_cli/mirror",
    "src/hoa_cli/reflex",
    "src/hoa_cli/decisions",
    "src/hoa_cli/history",
    "src/hoa_cli/rubrics",
    # The harness directory also contains generated vendor copies.
    "src/hoa_cli/harness/__init__.py",
    "src/hoa_cli/harness/commands.py",
    "src/hoa_cli/harness/loc_scan.py",
    "src/hoa_cli/harness/lockfiles.py",
    "src/hoa_cli/io.py",
    "src/hoa_cli/cli.py",
    "evals/next_change_eval.py",
    "evals/comprehension_eval.py",
    "evals/_change_evidence.py",
    "evals/three_way_eval.py",
    "evals/ablation_eval.py",
    "evals/challenge_eval.py",
    "tests/hoa_cli/test_history_agy.py",
    "tests/hoa_cli/test_learn_reflex_interop.py",
)
GDD_RUNNER_PYTEST_TARGETS: tuple[str, ...] = (
    "skills/gdd/gdd/scripts/tests/test_agent_run.py",
    "skills/gdd/gdd/scripts/tests/test_agent_run_mechanics.py",
    "skills/gdd/gdd/scripts/tests/test_detach_supervisors.py",
    "skills/gdd/gdd/scripts/tests/test_gdd.py",
    "skills/gdd/gdd/scripts/tests/test_gdd_config_and_omp_skills.py",
    "skills/gdd/gdd/scripts/tests/test_gdd_wave2.py",
    "skills/gdd/gdd/scripts/tests/test_no_window.py",
    "skills/gdd/gdd/scripts/tests/test_paseo_run_python.py",
    "skills/gdd/gdd/scripts/tests/test_orca_run_python.py",
    "skills/gdd/gdd/scripts/tests/test_watch_pr_checks.py",
    "skills/gdd/gdd/scripts/tests/test_route_loading.py",
    "skills/gdd/gdd/scripts/tests/test_claude_route.py",
    "skills/gdd/gdd/scripts/tests/test_codex_route.py",
    "skills/gdd/gdd/scripts/tests/test_copilot_route.py",
    "skills/gdd/gdd/scripts/tests/test_dsh_route.py",
    "skills/gdd/gdd/scripts/tests/test_omo_route.py",
    "skills/gdd/gdd/scripts/tests/test_omp_route.py",
    "skills/gdd/gdd/scripts/tests/test_opencode_route.py",
    "skills/gdd/gdd/scripts/tests/test_pi_route.py",
    "skills/gdd/gdd-consolidate/scripts/tests/test_batch_audit.py",
    "tests/test_gdd_gate_evidence.py",
)
GDD_OBSERVER_DIR = "paseo-plugins/gdd-observer"
DSV41F_ENHANCE_DIR = "extensions/dsv41f-enhance"
DEFAULT_GROUPS: frozenset[str] = frozenset({"core", "evals"})

# Re-export proc/result symbols used by tests and callers.
__all__ = [
    "CheckContext",
    "CheckResult",
    "CheckSpec",
    "CmdOutcome",
    "DEFAULT_CHECKS",
    "DEFAULT_CMD_TIMEOUT_SECS",
    "DEFAULT_GROUPS",
    "ExecutedCheck",
    "GDD_OBSERVER_DIR",
    "GDD_RUNNER_PYTEST_TARGETS",
    "HARNESS_DIR",
    "MAX_LINES_PER_CHECK",
    "MAX_TOTAL_FAILURE_LINES",
    "PYTEST_CMD_TIMEOUT_SECS",
    "REPO_ROOT",
    "RUFF_FORMAT_TARGETS",
    "RUFF_TARGETS",
    "SCHEMA_VERSION",
    "Status",
    "WAIT_POLL_INTERVAL_SECS",
    "_creation_flags",
    "_failure_lines",
    "_normalize_lines",
    "_outcome_to_result",
    "_read_temp_output",
    "_resolve_executable",
    "_run_cmd",
    "_terminate_process_tree",
    "execute_checks",
    "main",
]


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


def _py_script_check(
    rel_path: str,
    args: Sequence[str] = (),
    *,
    ok_fallback: str = "ok",
    tail: bool = False,
    timeout: float = DEFAULT_CMD_TIMEOUT_SECS,
) -> Callable[[CheckContext], CheckResult]:
    def _runner(ctx: CheckContext) -> CheckResult:
        return _run_py_script(
            ctx.root,
            rel_path,
            args,
            ok_fallback=ok_fallback,
            tail=tail,
            timeout=timeout,
        )

    return _runner


def _check_skill_revisions(ctx: CheckContext) -> CheckResult:
    if os.environ.get("GITHUB_EVENT_NAME", "").strip() != "pull_request":
        return CheckResult("SKIP", "not a pull_request event")
    return _run_py_script(
        ctx.root,
        ".harness/version.py",
        ("check-revisions",),
        ok_fallback="skill revisions clean",
    )


def _check_ruff_lint(ctx: CheckContext) -> CheckResult:
    outcome = _run_cmd(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--config",
            str(ctx.root / "ruff.toml"),
            "--force-exclude",
            *RUFF_TARGETS,
        ],
        cwd=ctx.root,
    )
    return _outcome_to_result(outcome, ok_fallback="ruff check clean")


def _check_ruff_format(ctx: CheckContext) -> CheckResult:
    outcome = _run_cmd(
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            "--check",
            "--config",
            str(ctx.root / "ruff.toml"),
            *RUFF_FORMAT_TARGETS,
        ],
        cwd=ctx.root,
    )
    return _outcome_to_result(outcome, ok_fallback="ruff format clean")


def _check_pytest_core(ctx: CheckContext) -> CheckResult:
    # Run non-eval pytest suites in parallel (evals/ tests live in --group evals).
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
            "extensions",
            "skills",
            "tests",
        ],
        cwd=ctx.root,
        timeout=PYTEST_CMD_TIMEOUT_SECS,
    )
    return _outcome_to_result(outcome, ok_fallback="pytest core passed", tail=True)


class _IndexEol(StrEnum):
    NO_DATA = ""
    BINARY = "-text"
    NO_LINE_ENDING = "none"
    LF = "lf"
    CRLF = "crlf"
    MIXED = "mixed"


def _parse_index_eol(stdout: str) -> tuple[int, list[tuple[str, _IndexEol]]]:
    # Git -z terminates each record; %x00 separates the fields.
    fields = stdout.split("\0")
    if fields.pop() or len(fields) % 4:
        raise ValueError("incomplete NUL-delimited index record")
    offenders: list[tuple[str, _IndexEol]] = []
    entries = iter(fields)
    for object_mode, stage, raw_eol, path in zip(entries, entries, entries, entries):
        if not path:
            raise ValueError("index record has an empty path")
        if stage in {"1", "2", "3"}:
            raise ValueError(f"{path!r}: unmerged Git index entry (stage {stage})")
        if stage != "0":
            raise ValueError(f"{path!r}: unknown Git index stage {stage!r}")
        if object_mode in {"100644", "100755"}:
            is_regular = True
        elif object_mode in {"120000", "160000"}:
            is_regular = False
        else:
            raise ValueError(f"{path!r}: unknown Git index mode {object_mode!r}")
        try:
            eol = _IndexEol(raw_eol)
        except ValueError:
            raise ValueError(f"{path!r}: unknown index EOL value {raw_eol!r}") from None
        if is_regular and eol is _IndexEol.NO_DATA:
            raise ValueError(f"{path!r}: missing EOL evidence for a regular file")
        if not is_regular and eol is not _IndexEol.NO_DATA:
            raise ValueError(
                f"{path!r}: unexpected EOL evidence for a non-regular file"
            )
        if eol in {_IndexEol.CRLF, _IndexEol.MIXED}:
            offenders.append((path, eol))
    return len(fields) // 4, offenders


def _check_eol(ctx: CheckContext | Path) -> CheckResult:
    root = ctx.root if isinstance(ctx, CheckContext) else ctx
    outcome = _run_cmd(
        [
            "git",
            "ls-files",
            "--cached",
            "-z",
            "--format=%(objectmode)%x00%(stage)%x00%(eolinfo:index)%x00%(path)",
        ],
        cwd=root,
        structured_stdout=True,
    )
    if outcome.setup_error:
        return CheckResult("FAIL", outcome.stderr, setup_error=True)
    if outcome.returncode is None:
        return CheckResult("SKIP", outcome.stderr)
    if outcome.returncode != 0:
        detail = (
            outcome.timeout_detail
            if outcome.timed_out
            else f"git ls-files index EOL query failed (exit {outcome.returncode}; requires Git 2.38+)"
        )
        return CheckResult("FAIL", detail, _failure_lines(outcome))
    try:
        tracked, offenders = _parse_index_eol(outcome.stdout)
    except ValueError as error:
        return CheckResult(
            "FAIL", f"git ls-files index EOL evidence is invalid: {error}"
        )
    if tracked == 0:
        return CheckResult(
            "FAIL",
            "git ls-files index EOL query returned 0 tracked files (empty instrument)",
        )
    if not offenders:
        return CheckResult("PASS", f"{tracked} tracked files LF-clean")
    return CheckResult(
        "FAIL",
        f"{len(offenders)} tracked file(s) with non-LF index EOL",
        tuple(
            f"{path if path.isprintable() else repr(path)}:1: tracked with i/{mode}"
            for path, mode in offenders[:MAX_LINES_PER_CHECK]
        ),
    )


def _check_evals_pytest(ctx: CheckContext) -> CheckResult:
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
            "-q",
            "evals",
        ],
        cwd=ctx.root,
        timeout=DEFAULT_CMD_TIMEOUT_SECS,
    )
    return _outcome_to_result(outcome, ok_fallback="evals pytest passed", tail=True)


def _check_gdd_runner_pytest(ctx: CheckContext) -> CheckResult:
    outcome = _run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            *GDD_RUNNER_PYTEST_TARGETS,
        ],
        cwd=ctx.root,
        timeout=PYTEST_CMD_TIMEOUT_SECS,
    )
    return _outcome_to_result(
        outcome, ok_fallback="gdd-runner pytest passed", tail=True
    )


def _check_cli_harness_pytest(ctx: CheckContext) -> CheckResult:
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
            "-q",
            "tests/hoa_cli",
            ".harness/tests",
        ],
        cwd=ctx.root,
        timeout=PYTEST_CMD_TIMEOUT_SECS,
    )
    return _outcome_to_result(
        outcome, ok_fallback="cli-harness pytest passed", tail=True
    )


def _check_gdd_observer_typecheck(ctx: CheckContext) -> CheckResult:
    observer_dir = ctx.root / GDD_OBSERVER_DIR
    if not observer_dir.is_dir():
        return CheckResult(
            "FAIL", f"missing directory: {GDD_OBSERVER_DIR}", setup_error=True
        )
    tsc_entry = observer_dir / "node_modules" / "typescript" / "bin" / "tsc"
    if not tsc_entry.is_file():
        return CheckResult(
            "FAIL",
            f"missing TypeScript entrypoint: {tsc_entry} (run `pnpm install --frozen-lockfile` in {GDD_OBSERVER_DIR})",
            setup_error=True,
        )
    for tsconfig in ("tsconfig.json", "tsconfig.server.json"):
        outcome = _run_cmd(
            ["node", str(tsc_entry), "--noEmit", "-p", tsconfig],
            cwd=observer_dir,
        )
        result = _outcome_to_result(
            outcome, ok_fallback=f"tsc {tsconfig} clean", tail=True
        )
        if result.status != "PASS":
            return result
    return CheckResult("PASS", "gdd-observer typecheck passed")


def _check_dsv41f_enhance_js(ctx: CheckContext) -> CheckResult:
    pkg_dir = ctx.root / DSV41F_ENHANCE_DIR
    if not pkg_dir.is_dir():
        return CheckResult(
            "FAIL", f"missing directory: {DSV41F_ENHANCE_DIR}", setup_error=True
        )
    ran: list[str] = []
    node_bin = _resolve_executable("node")
    bun_bin = _resolve_executable("bun")
    tsc_entry = (
        ctx.root / GDD_OBSERVER_DIR / "node_modules" / "typescript" / "bin" / "tsc"
    )
    tsc_bin = _resolve_executable("tsc")
    has_tsc = (bool(node_bin) and tsc_entry.is_file()) or bool(tsc_bin)

    if ctx.ci:
        missing: list[str] = []
        if not node_bin:
            missing.append("node")
        if not bun_bin:
            missing.append("bun")
        if not has_tsc:
            missing.append("tsc")
        if missing:
            return CheckResult(
                "FAIL",
                f"missing required CI tool(s) for dsv41f-enhance: {', '.join(missing)}",
                setup_error=True,
            )

    if not node_bin and not bun_bin:
        return CheckResult(
            "FAIL",
            "neither node nor bun found on PATH for dsv41f-enhance JS/TS tests",
            setup_error=True,
        )
    if node_bin:
        outcome = _run_cmd(
            [node_bin, "--test", "tests/node-smoke.test.mjs"], cwd=pkg_dir
        )
        result = _outcome_to_result(outcome, ok_fallback="node tests passed", tail=True)
        if result.status != "PASS":
            return result
        ran.append("node")
    if bun_bin:
        outcome = _run_cmd([bun_bin, "test"], cwd=pkg_dir)
        result = _outcome_to_result(outcome, ok_fallback="bun tests passed", tail=True)
        if result.status != "PASS":
            return result
        ran.append("bun")
    if node_bin and tsc_entry.is_file():
        outcome = _run_cmd(
            [node_bin, str(tsc_entry), "--noEmit", "-p", "tsconfig.json"], cwd=pkg_dir
        )
        result = _outcome_to_result(outcome, ok_fallback="tsc clean", tail=True)
        if result.status != "PASS":
            return result
        ran.append("tsc")
    elif tsc_bin:
        outcome = _run_cmd([tsc_bin, "--noEmit", "-p", "tsconfig.json"], cwd=pkg_dir)
        result = _outcome_to_result(outcome, ok_fallback="tsc clean", tail=True)
        if result.status != "PASS":
            return result
        ran.append("tsc")
    return CheckResult("PASS", f"dsv41f-enhance JS/TS passed ({', '.join(ran)})")


def _check_gdd_observer_test(ctx: CheckContext) -> CheckResult:
    observer_dir = ctx.root / GDD_OBSERVER_DIR
    if not observer_dir.is_dir():
        return CheckResult(
            "FAIL", f"missing directory: {GDD_OBSERVER_DIR}", setup_error=True
        )
    vitest_entry = observer_dir / "node_modules" / "vitest" / "vitest.mjs"
    if not vitest_entry.is_file():
        return CheckResult(
            "FAIL",
            f"missing Vitest entrypoint: {vitest_entry} (run `pnpm install --frozen-lockfile` in {GDD_OBSERVER_DIR})",
            setup_error=True,
        )
    outcome = _run_cmd(["node", str(vitest_entry), "run"], cwd=observer_dir)
    return _outcome_to_result(
        outcome, ok_fallback="gdd-observer tests passed", tail=True
    )


DEFAULT_CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        "public-privacy", "Public privacy scan", "core", check_public_privacy.run
    ),
    CheckSpec(
        "secrets",
        "Secret scan (gitleaks)",
        "core",
        check_secrets.run,
        required=False,
    ),
    CheckSpec("frontmatter", "Skill frontmatter", "core", check_frontmatter.run),
    CheckSpec("contract-graph", "Contract graph", "core", check_contract_graph.run),
    CheckSpec("skill-links", "Skill links", "core", check_skill_links.run),
    CheckSpec(
        "pep723-imports",
        "PEP 723 isolated script imports",
        "core",
        check_pep723_imports.run,
    ),
    CheckSpec(
        "external-skills",
        "External skills manifest",
        "core",
        check_external_skills.run,
    ),
    CheckSpec("skill-hygiene", "Skill hygiene", "core", check_skill_hygiene.run),
    CheckSpec("doc-hygiene", "Document hygiene", "core", check_doc_hygiene.run),
    CheckSpec("catalog-index", "Catalog index drift", "core", generate_index.run),
    CheckSpec(
        "manifests",
        "Plugin manifests and llms.txt drift",
        "core",
        generate_manifests.run,
    ),
    CheckSpec(
        "vendor-shared", "Vendored shared scripts drift", "core", vendor_shared.run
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
        "gdd-verdict-matrix",
        "gdd verdict matrix",
        "core",
        _py_script_check(
            "skills/gdd/gdd/scripts/tests/test_verdict_matrix.py",
            ok_fallback="gdd verdict matrix passed",
            tail=True,
        ),
    ),
    CheckSpec(
        "gdd-mutate-verdict-matrix",
        "gdd merge-gate mutation harness",
        "core",
        _py_script_check(
            "skills/gdd/gdd/scripts/tests/mutate_verdict_matrix.py",
            ok_fallback="gdd mutation harness passed",
            tail=True,
            timeout=300.0,
        ),
    ),
    CheckSpec(
        "trigger-evals",
        "Trigger cases offline gate",
        "evals",
        _py_script_check(
            "evals/run_trigger_evals.py",
            ok_fallback="trigger cases validated",
        ),
    ),
    CheckSpec(
        "pytest-evals", "Evals pytest suite passes", "evals", _check_evals_pytest
    ),
    CheckSpec(
        "gdd-runner-pytest",
        "Shared gdd runner, dispatch, and watcher contracts",
        "gdd-runner",
        _check_gdd_runner_pytest,
    ),
    CheckSpec(
        "gdd-observer-typecheck",
        "Paseo gdd-observer plugin typecheck",
        "gdd-observer",
        _check_gdd_observer_typecheck,
    ),
    CheckSpec(
        "gdd-observer-test",
        "Paseo gdd-observer plugin tests",
        "gdd-observer",
        _check_gdd_observer_test,
    ),
    CheckSpec(
        "cli-harness-pytest",
        "hoa_cli and harness pytest suite",
        "cli-harness",
        _check_cli_harness_pytest,
    ),
    CheckSpec(
        "dsv41f-enhance-js",
        "dsv41f-enhance JS/TS tests & typecheck",
        "dsv41f-enhance",
        _check_dsv41f_enhance_js,
    ),
)


def _known_groups(checks: Sequence[CheckSpec]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(check.group for check in checks))


def _default_groups(checks: Sequence[CheckSpec]) -> tuple[str, ...]:
    known = _known_groups(checks)
    matched = tuple(g for g in known if g in DEFAULT_GROUPS)
    return matched or known


def _parse_args(
    argv: Sequence[str], checks: Sequence[CheckSpec]
) -> tuple[str | None, bool, bool, bool, str | None]:
    group: str | None = None
    list_only = False
    as_json = False
    force_ci = False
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
        elif arg == "--ci":
            force_ci = True
            other_flags = True
        elif arg == "--group":
            if group is not None:
                return None, False, False, False, "duplicate --group argument"
            if idx + 1 >= len(argv):
                return None, False, False, False, "missing value for --group"
            group = argv[idx + 1]
            other_flags = True
            idx += 1
        elif arg.startswith("--group="):
            if group is not None:
                return None, False, False, False, "duplicate --group argument"
            group = arg.split("=", 1)[1]
            other_flags = True
        elif arg in ("-h", "--help"):
            help_requested = True
        else:
            return None, False, False, False, f"unknown argument: {arg}"
        idx += 1
    if help_requested:
        if other_flags:
            return (
                None,
                False,
                False,
                False,
                "--help cannot be combined with other flags",
            )
        return None, False, False, False, "__HELP__"
    groups = _known_groups(checks)
    if group is not None and group not in groups:
        valid = ", ".join(groups) or "(none)"
        return (
            None,
            False,
            False,
            False,
            f"unknown group {group!r}; valid groups: {valid}",
        )
    return group, list_only, as_json, force_ci, None


def _usage() -> str:
    return "usage: check.py [--group <name>] [--list] [--json] [--ci]"


def _ci_from_env() -> bool:
    return os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}


def _is_required(spec: CheckSpec, *, ci: bool | None = None) -> bool:
    if spec.required:
        return True
    if spec.id == "skill-revisions":
        return os.environ.get("GITHUB_EVENT_NAME", "").strip() == "pull_request"
    if spec.id == "secrets":
        return _ci_from_env() if ci is None else ci
    return False


def execute_checks(
    checks: Sequence[CheckSpec], root: Path | CheckContext
) -> tuple[bool, bool, list[str], list[ExecutedCheck]]:
    ctx = root if isinstance(root, CheckContext) else CheckContext(root)
    executed: list[ExecutedCheck] = []
    partial: list[str] = []
    failed = False
    setup_error = False
    ran_count = 0
    for spec in checks:
        t0 = time.perf_counter()
        try:
            raw = spec.run(ctx)
        except OSError as exc:
            raw = CheckResult("FAIL", f"launch error: {exc}", setup_error=True)
        except Exception as exc:
            raw = CheckResult(
                "FAIL",
                f"unexpected error ({type(exc).__name__}): {exc}",
                setup_error=True,
            )
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        status: Status = raw.status
        detail = raw.detail
        if raw.setup_error:
            setup_error = True
            status = "FAIL"
        elif _is_required(spec, ci=ctx.ci) and status != "PASS":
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
        "setup_error": any(item.setup_error for item in executed),
        "partial": list(partial),
        "checks": [
            {
                "id": item.spec.id,
                "status": item.status,
                "detail": item.detail,
                "ms": item.ms,
                "lines": list(item.lines),
                "setup_error": item.setup_error,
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
    group, list_only, as_json, force_ci, err = _parse_args(args, checks)
    if err == "__HELP__":
        print(_usage())
        return 0
    if err is not None:
        print(f"error: {err}\n{_usage()}", file=sys.stderr)
        return 2

    effective_ci = True if force_ci else _ci_from_env()
    default_groups = set(_default_groups(checks))
    selected = [
        c
        for c in checks
        if (c.group in default_groups if group is None else c.group == group)
    ]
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
                        "required": _is_required(c, ci=effective_ci),
                    }
                    for c in selected
                ],
            }
            print(json.dumps(payload, indent=2))
        else:
            for c in selected:
                req = "required" if _is_required(c, ci=effective_ci) else "optional"
                print(f"{c.id}\t{c.group}\t{req}\t{c.title}")
        return 0

    ctx = CheckContext(root, ci=effective_ci)
    ok, setup_error, partial, executed = execute_checks(selected, ctx)
    if as_json:
        print(_render_json(ok, partial, executed))
    else:
        print(_render_human(ok, partial, executed))
    if setup_error:
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
