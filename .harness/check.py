"""HOA harness runner: single entrypoint for static gates, secret scan, and test suites."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import typing
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

HARNESS_DIR = Path(os.path.realpath(__file__)).parent
REPO_ROOT = HARNESS_DIR.parent
if __name__ == "__main__":
    # The checkers are imported here, before `main` starts. A `.pyc` that still matches an edited
    # source's size and modification second would run the old checker and store its pass under the
    # new bytes, so this process compiles every module it imports from now on afresh.
    _BYTECODE = tempfile.TemporaryDirectory(
        prefix="hoa-pyc-", ignore_cleanup_errors=True
    )
    sys.pycache_prefix = _BYTECODE.name
for _p in (HARNESS_DIR, HARNESS_DIR / "lib", HARNESS_DIR / "checks", REPO_ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_index  # noqa: E402
import generate_manifests  # noqa: E402
import vendor_shared  # noqa: E402
from checks import (  # noqa: E402
    check_contract_graph,
    check_doc_hygiene,
    check_external_skills,
    check_file_size,
    check_frontmatter,
    check_pep723_imports,
    check_public_privacy,
    check_secrets,
    check_skill_hygiene,
    check_skill_links,
    check_type_hint_debt,
)
from hoa_cli.harness.git_evidence import (  # noqa: E402
    GitEvidenceError,
    IndexEol,
    read_index_entries,
)
from hoa_cli.harness.lockfiles import LockfileScanError, scan_repo_lockfiles  # noqa: E402
from lib.proc import (  # noqa: E402
    DEFAULT_CMD_TIMEOUT_SECS,
    MAX_LINES_PER_CHECK,
    WAIT_POLL_INTERVAL_SECS,
    CmdOutcome,
    _read_temp_output,
    creation_flags as _creation_flags,
    failure_lines as _failure_lines,
    normalize_lines as _normalize_lines,
    run_cmd as _run_cmd,
    terminate_process_tree as _terminate_process_tree,
)
from lib.result import (  # noqa: E402
    CheckContext,
    CheckResult,
    CheckSpec,
    ExecutedCheck,
    Status,
    in_ci,
    on_pull_request,
    outcome_to_result as _outcome_to_result,
)
from lib.fastgate import Fast, fresh_bytecode  # noqa: E402

SCHEMA_VERSION = 1
MAX_TOTAL_FAILURE_LINES = 120
PYTEST_CMD_TIMEOUT_SECS = 1200.0

RUFF_TARGETS: tuple[str, ...] = (
    ".harness",
    "evals",
    "skills",
    "src",
    "tests",
)
RUFF_FORMAT_TARGETS: tuple[str, ...] = (
    ".harness/check.py",
    ".harness/lib/catalog.py",
    ".harness/lib/generated.py",
    ".harness/lib/markdown_doc.py",
    ".harness/lib/proc.py",
    ".harness/lib/result.py",
    ".harness/lib/worktree.py",
    ".harness/checks/check_file_size.py",
    ".harness/checks/check_secrets.py",
    ".harness/checks/check_skill_hygiene.py",
    ".harness/tests/test_check_file_size.py",
    ".harness/tests/test_check_runner.py",
    ".harness/tests/test_check_skill_hygiene.py",
    ".harness/tests/test_ci_parity.py",
    ".harness/tests/test_wheel_packaging.py",
    "src/hoa_cli/personal",
    "src/hoa_cli/mirror",
    "src/hoa_cli/reflex",
    "src/hoa_cli/decisions",
    "src/hoa_cli/deps/commands.py",
    "src/hoa_cli/history",
    "src/hoa_cli/rubrics",
    "src/hoa_cli/spec/commands.py",
    # The harness directory also contains generated vendor copies.
    "src/hoa_cli/harness/__init__.py",
    "src/hoa_cli/harness/commands.py",
    "src/hoa_cli/harness/git_evidence.py",
    "src/hoa_cli/harness/loc_scan.py",
    "src/hoa_cli/harness/lockfiles.py",
    "src/hoa_cli/io.py",
    "src/hoa_cli/markdown.py",
    "src/hoa_cli/proposal_record.py",
    "src/hoa_cli/skill_rules.py",
    "src/hoa_cli/_cli_dispatch.py",
    "src/hoa_cli/cli.py",
    "evals/next_change_eval.py",
    "evals/comprehension_eval.py",
    "evals/_change_evidence.py",
    "evals/three_way_eval.py",
    "evals/ablation_eval.py",
    "evals/challenge_eval.py",
    "tests/hoa_cli/test_cli_dispatch_and_json.py",
    "tests/history",
    "tests/hoa_cli/test_learn_reflex_interop.py",
)
GDD_RUNNER_PYTEST_TARGETS: tuple[str, ...] = (
    "skills/change-delivery/gdd/scripts/tests/test_agent_run.py",
    "skills/change-delivery/gdd/scripts/tests/test_agent_run_mechanics.py",
    "skills/change-delivery/gdd/scripts/tests/test_detach_supervisors.py",
    "skills/change-delivery/gdd/scripts/tests/test_gdd.py",
    "skills/change-delivery/gdd/scripts/tests/test_gdd_config_and_omp_skills.py",
    "skills/change-delivery/gdd/scripts/tests/test_gdd_resume.py",
    "skills/change-delivery/gdd/scripts/tests/test_no_window.py",
    "skills/change-delivery/gdd/scripts/tests/test_paseo_run_python.py",
    "skills/change-delivery/gdd/scripts/tests/test_orca_run_python.py",
    "skills/change-delivery/gdd-pr-land/scripts/tests/test_watch_pr_checks.py",
    "skills/change-delivery/gdd/scripts/tests/test_route_loading.py",
    "skills/change-delivery/gdd/scripts/tests/test_claude_route.py",
    "skills/change-delivery/gdd/scripts/tests/test_codex_route.py",
    "skills/change-delivery/gdd/scripts/tests/test_copilot_route.py",
    "skills/change-delivery/gdd/scripts/tests/test_dsh_route.py",
    "skills/change-delivery/gdd/scripts/tests/test_omo_route.py",
    "skills/change-delivery/gdd/scripts/tests/test_omp_route.py",
    "skills/change-delivery/gdd/scripts/tests/test_opencode_route.py",
    "skills/change-delivery/gdd/scripts/tests/test_pi_route.py",
    "skills/repo-engineering/gdd-consolidate/scripts/tests/test_batch_audit.py",
    "tests/test_gdd_gate_evidence.py",
)
GDD_OBSERVER_DIR = "paseo-plugins/gdd-observer"
VERDICT_MATRIX = (
    "skills/change-delivery/gdd-pr-land/scripts/tests/test_verdict_matrix.py"
)
MUTATION_HARNESS = (
    "skills/change-delivery/gdd-pr-land/scripts/tests/mutate_verdict_matrix.py"
)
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
    if not on_pull_request(ctx):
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


TY_BASELINE = ".harness/ty-baseline.json"


def _check_type_check(ctx: CheckContext) -> CheckResult:
    """Run ty against its baseline; a fixed error must also leave the baseline."""
    committed = ctx.root / TY_BASELINE
    try:
        before = committed.read_bytes()
    except OSError as error:
        return CheckResult("FAIL", f"{TY_BASELINE}: {error}")
    ty = [sys.executable, "-m", "ty", "check", "--python", sys.prefix]
    outcome = _run_cmd(ty, cwd=ctx.root)
    if outcome.returncode != 0:
        return _outcome_to_result(outcome, ok_fallback="ty check clean", tail=True)
    # The check passed, so the baseline holds every current error. Pruning it shows any it lists
    # that no longer occur.
    with tempfile.TemporaryDirectory(prefix="hoa-ty-") as tmp:
        pruned = Path(tmp) / "baseline.json"
        pruned.write_bytes(before)
        update = _run_cmd(
            [*ty, "--baseline", str(pruned), "--update-baseline"], cwd=ctx.root
        )
        if update.returncode != 0:
            return _outcome_to_result(
                update, ok_fallback="ty baseline update", tail=True
            )
        after = pruned.read_bytes()
    if json.loads(after) != json.loads(before):
        return CheckResult(
            "FAIL",
            f"{TY_BASELINE} lists errors that are fixed",
            (
                "Remove them: uv run --locked python -m ty check --update-baseline",
                "(that rewrites the baseline; review that it only lost entries)",
            ),
        )
    return CheckResult("PASS", "ty check clean against its baseline")


def _pytest(
    targets: Sequence[str],
    *,
    timeout: float = PYTEST_CMD_TIMEOUT_SECS,
    parallel: bool = True,
) -> Callable[[CheckContext], CheckResult]:
    """A pytest run over `targets`; `ctx.only` narrows it to the fast gate's affected test files."""

    def _runner(ctx: CheckContext) -> CheckResult:
        selected = targets if ctx.only is None else ctx.only
        if not selected:
            return CheckResult("PASS", "no affected test files")
        workers = "4" if sys.platform == "win32" else "auto"
        # A full run always spreads across workers (`evals` is a single directory); a narrowed run
        # of one file stays in one process, where worker start-up costs more than it saves.
        spread = (
            ["-n", workers, "--dist", "load"]
            if parallel and (ctx.only is None or len(selected) > 1)
            else []
        )
        outcome = _run_cmd(
            [sys.executable, "-m", "pytest", "-q", *spread, *selected],
            cwd=ctx.root,
            timeout=timeout,
        )
        if ctx.only is not None and outcome.returncode == 5:
            # pytest found no cases: the affected files define none (the verdict matrix is a script
            # its own check runs), and a full run passes them the same way.
            return CheckResult("PASS", "no test cases in the affected test files")
        return _outcome_to_result(outcome, ok_fallback="pytest passed", tail=True)

    return _runner


def _check_eol(ctx: CheckContext | Path) -> CheckResult:
    root = ctx.root if isinstance(ctx, CheckContext) else ctx
    try:
        entries = read_index_entries(root, include_eol=True)
    except GitEvidenceError as error:
        return CheckResult("FAIL", str(error), setup_error=error.setup_error)
    if not entries:
        return CheckResult(
            "FAIL",
            "git ls-files index EOL query returned 0 tracked files (empty instrument)",
        )
    offenders = [
        (entry.path, entry.eol)
        for entry in entries
        if entry.eol in (IndexEol.CRLF, IndexEol.MIXED)
    ]
    if not offenders:
        return CheckResult("PASS", f"{len(entries)} tracked files LF-clean")
    return CheckResult(
        "FAIL",
        f"{len(offenders)} tracked file(s) with non-LF index EOL",
        tuple(
            f"{path if path.isprintable() else repr(path)}:1: tracked with i/{mode}"
            for path, mode in offenders[:MAX_LINES_PER_CHECK]
        ),
    )


def _check_lockfiles(ctx: CheckContext) -> CheckResult:
    try:
        report = scan_repo_lockfiles(ctx.root)
    except LockfileScanError as error:
        return CheckResult("FAIL", str(error), setup_error=True)
    if not report.ok:
        return CheckResult(
            "FAIL",
            f"Lockfile and manifest hygiene: {len(report.findings)} finding(s)",
            tuple(
                finding.format_human()
                for finding in report.findings[:MAX_LINES_PER_CHECK]
            ),
        )
    return CheckResult(
        "PASS", f"{report.scanned_files} lockfile(s) and manifest(s) clean"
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


CORE_TESTS = (".harness/tests", "skills", "tests")
EVALS_TESTS = ("evals",)
CLI_HARNESS_TESTS = ("tests/hoa_cli", ".harness/tests")
SECRETS_REASON = (
    "gitleaks over a staged copy of the whole tree; CI requires it on every push and PR, and "
    "the local privacy scan already covers keys, tokens and home paths"
)


# One row per check. `pure` checks read only the working tree and the real index, so the local gate
# reuses a pass for byte-identical inputs; `entry` narrows that key to what the named scripts reach.
DEFAULT_CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        "public-privacy",
        "Public privacy scan",
        "core",
        check_public_privacy.run,
        pure=True,
    ),
    CheckSpec(
        "secrets",
        "Secret scan (gitleaks)",
        "core",
        check_secrets.run,
        required_when=in_ci,
        scope="ci",
        ci_reason=SECRETS_REASON,
    ),
    CheckSpec(
        "frontmatter", "Skill frontmatter", "core", check_frontmatter.run, pure=True
    ),
    CheckSpec(
        "contract-graph", "Contract graph", "core", check_contract_graph.run, pure=True
    ),
    CheckSpec("skill-links", "Skill links", "core", check_skill_links.run, pure=True),
    # Reads the native parser from Cargo's target directory, outside the tree: always runs.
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
        pure=True,
    ),
    CheckSpec(
        "skill-hygiene", "Skill hygiene", "core", check_skill_hygiene.run, pure=True
    ),
    CheckSpec(
        "doc-hygiene", "Document hygiene", "core", check_doc_hygiene.run, pure=True
    ),
    CheckSpec(
        "file-size",
        "Code files within 1000 lines",
        "core",
        check_file_size.run,
        pure=True,
    ),
    CheckSpec(
        "catalog-index", "Catalog index drift", "core", generate_index.run, pure=True
    ),
    CheckSpec(
        "manifests",
        "Plugin manifests and llms.txt drift",
        "core",
        generate_manifests.run,
        pure=True,
    ),
    CheckSpec(
        "vendor-shared",
        "Vendored shared scripts drift",
        "core",
        vendor_shared.run,
        pure=True,
    ),
    # Compares against origin/main (git history): always runs.
    CheckSpec(
        "skill-revisions",
        "PR bumps changed skills' revisions and project.version",
        "core",
        _check_skill_revisions,
        required_when=on_pull_request,
    ),
    CheckSpec("ruff-lint", "Ruff lint passes", "core", _check_ruff_lint, pure=True),
    CheckSpec(
        "type-check",
        "ty type check against its baseline",
        "core",
        _check_type_check,
        pure=True,
    ),
    # Reads ruff.toml at the PR base (git history) on pull requests; pure otherwise via the env key.
    CheckSpec(
        "type-hint-debt",
        "Annotation debt list only shrinks",
        "core",
        check_type_hint_debt.run,
        pure=True,
    ),
    CheckSpec(
        "ruff-format", "Ruff formatting matches", "core", _check_ruff_format, pure=True
    ),
    CheckSpec("eol", "Tracked text files use LF", "core", _check_eol, pure=True),
    CheckSpec(
        "lockfiles",
        "Lockfile and manifest hygiene",
        "core",
        _check_lockfiles,
        pure=True,
    ),
    CheckSpec(
        "pytest-core",
        "Core pytest suite passes",
        "core",
        _pytest(CORE_TESTS),
        tests=CORE_TESTS,
    ),
    CheckSpec(
        "gdd-verdict-matrix",
        "gdd verdict matrix",
        "core",
        _py_script_check(
            VERDICT_MATRIX, ok_fallback="gdd verdict matrix passed", tail=True
        ),
        pure=True,
        entry=(VERDICT_MATRIX,),
    ),
    CheckSpec(
        "gdd-mutate-verdict-matrix",
        "gdd merge-gate mutation harness",
        "core",
        _py_script_check(
            MUTATION_HARNESS,
            ok_fallback="gdd mutation harness passed",
            tail=True,
            timeout=300.0,
        ),
        pure=True,
        entry=(MUTATION_HARNESS,),
    ),
    CheckSpec(
        "trigger-evals",
        "Trigger cases offline gate",
        "evals",
        _py_script_check(
            "evals/run_trigger_evals.py", ok_fallback="trigger cases validated"
        ),
        pure=True,
    ),
    CheckSpec(
        "pytest-evals",
        "Evals pytest suite passes",
        "evals",
        _pytest(EVALS_TESTS, timeout=DEFAULT_CMD_TIMEOUT_SECS),
        tests=EVALS_TESTS,
    ),
    CheckSpec(
        "gdd-runner-pytest",
        "Shared gdd runner, dispatch, and watcher contracts",
        "gdd-runner",
        _pytest(GDD_RUNNER_PYTEST_TARGETS, parallel=False),
        tests=GDD_RUNNER_PYTEST_TARGETS,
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
        _pytest(CLI_HARNESS_TESTS),
        tests=CLI_HARNESS_TESTS,
    ),
)


def _known_groups(checks: Sequence[CheckSpec]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(check.group for check in checks))


def _default_groups(checks: Sequence[CheckSpec]) -> tuple[str, ...]:
    known = _known_groups(checks)
    matched = tuple(g for g in known if g in DEFAULT_GROUPS)
    return matched or known


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> typing.NoReturn:
        raise _UsageError(
            "missing value for --group"
            if "expected one argument" in message
            else message
        )


def _parse_args(argv: Sequence[str], checks: Sequence[CheckSpec]) -> argparse.Namespace:
    parser = _Parser(prog="check.py", add_help=False, allow_abbrev=False)
    parser.add_argument("--group", action="append", default=[])
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--ci", action="store_true")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        raise _UsageError(f"unknown argument: {unknown[0]}")
    if args.help and len(argv) > 1:
        raise _UsageError("--help cannot be combined with other flags")
    if len(args.group) > 1:
        raise _UsageError("duplicate --group argument")
    args.group = args.group[0] if args.group else None
    groups = _known_groups(checks)
    if args.group is not None and args.group not in groups:
        raise _UsageError(
            f"unknown group {args.group!r}; valid groups: {', '.join(groups) or '(none)'}"
        )
    return args


def _usage() -> str:
    return "usage: check.py [--group <name>] [--list] [--json] [--ci] [--full]"


def _run_one(spec: CheckSpec, ctx: CheckContext) -> tuple[CheckResult, int]:
    t0 = time.perf_counter()
    try:
        raw = spec.run(ctx)
    except OSError as exc:
        raw = CheckResult("FAIL", f"launch error: {exc}", setup_error=True)
    except Exception as exc:
        raw = CheckResult(
            "FAIL", f"unexpected error ({type(exc).__name__}): {exc}", setup_error=True
        )
    return raw, int(round((time.perf_counter() - t0) * 1000))


def _fast_run(spec: CheckSpec, ctx: CheckContext, fast: Fast) -> CheckResult:
    """One check on the fast path: reuse a pass for identical inputs, test only stale files."""
    if spec.tests:
        stale, total = fast.stale_tests(spec.tests)
        if not stale:
            return CheckResult(
                "PASS", f"{total} test file(s) unchanged since they passed"
            )
        narrowed = CheckContext(ctx.root, ci=ctx.ci, event=ctx.event)
        narrowed.only = tuple(stale)
        raw = spec.run(narrowed)
        # Only a run that passed ran every case of every file. A failing run can stop early (`-x`),
        # and its report credits an inherited case to the file that defines the method, not the
        # file that ran it, so it stores no pass at all.
        if raw.status != "PASS" or raw.setup_error:
            return raw
        fast.passed_tests(stale)
        return replace(
            raw, detail=f"{raw.detail} ({len(stale)} of {total} test files affected)"
        )
    if not spec.pure:
        return spec.run(ctx)
    key = fast.check_key(spec.id, spec.entry)
    cached = fast.lookup(key, spec.id)
    if cached is not None:
        return CheckResult("PASS", f"{cached} (unchanged inputs)")
    raw = spec.run(ctx)
    if raw.status == "PASS" and not raw.setup_error:
        fast.passed(key, raw.detail)
    return raw


def execute_checks(
    checks: Sequence[CheckSpec], root: Path | CheckContext, *, fast: Fast | None = None
) -> tuple[bool, bool, list[str], list[ExecutedCheck]]:
    """Run `checks` concurrently (each is I/O- or subprocess-bound) and report them in order."""
    ctx = root if isinstance(root, CheckContext) else CheckContext(root)
    if ctx.ci and fast is not None:
        raise ValueError("the fast gate never runs in CI")

    def run(spec: CheckSpec) -> tuple[CheckResult, int]:
        if fast is None:
            return _run_one(spec, ctx)
        return _run_one(replace(spec, run=lambda c: _fast_run(spec, c, fast)), ctx)

    # Warm the shared per-run caches once before the checks read them from several threads.
    if checks:
        try:
            ctx.tracked_files()
            ctx.parsed_frontmatter()
        except Exception:  # each check reports its own failure to read the tree
            pass
    # Static checks run concurrently. Test checks run one at a time after them, as before: each is
    # already parallel inside pytest, and two xdist pools at once starve timing-sensitive tests.
    static = [spec for spec in checks if not spec.tests]
    workers = max(1, min(len(static), os.cpu_count() or 1, 16))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        done = dict(zip(map(id, static), pool.map(run, static)))
    for spec in checks:
        if spec.tests:
            done[id(spec)] = run(spec)
    results = [done[id(spec)] for spec in checks]
    executed: list[ExecutedCheck] = []
    partial: list[str] = []
    failed = setup_error = False
    ran_count = 0
    for spec, (raw, elapsed_ms) in zip(checks, results, strict=True):
        status: Status = raw.status
        detail = raw.detail
        if raw.setup_error:
            setup_error = True
            status = "FAIL"
        elif spec.required_when(ctx) and status != "PASS":
            if status == "SKIP":
                detail = f"required check returned SKIP: {detail}"
            status = "FAIL"
        if status in ("PASS", "FAIL"):
            ran_count += 1
        if status == "FAIL":
            failed = True
        elif status == "SKIP":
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
    skipped_n = sum(1 for item in executed if item.status == "SKIP")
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
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = _parse_args(raw_argv, checks)
    except _UsageError as error:
        print(f"error: {error}\n{_usage()}", file=sys.stderr)
        return 2
    if args.help:
        print(_usage())
        return 0

    ctx = CheckContext(root, ci=True if args.ci else None)
    full = args.full or ctx.ci
    default_groups = set(_default_groups(checks))
    in_group = [
        c
        for c in checks
        if (c.group in default_groups if args.group is None else c.group == args.group)
    ]
    selected = [c for c in in_group if full or c.scope == "all"]
    deferred = [c for c in in_group if c not in selected]
    if args.list:
        if args.json:
            payload = {
                "schema_version": SCHEMA_VERSION,
                "groups": list(_known_groups(checks)),
                "checks": [
                    {
                        "id": c.id,
                        "group": c.group,
                        "title": c.title,
                        "required": c.required_when(ctx),
                        "scope": c.scope,
                    }
                    for c in in_group
                ],
            }
            print(json.dumps(payload, indent=2))
        else:
            for c in in_group:
                req = "required" if c.required_when(ctx) else "optional"
                print(f"{c.id}\t{c.group}\t{req}\t{c.title}")
        return 0

    with fresh_bytecode():
        fast = None if full else Fast.start(ctx.root)
        ok, setup_error, partial, executed = execute_checks(selected, ctx, fast=fast)
        # Each stored pass stands on its own inputs, so one failing check does not hold back the rest.
        stored = fast.commit() if fast is not None else None
    if args.json:
        print(_render_json(ok, partial, executed))
    else:
        print(_render_human(ok, partial, executed))
        for c in deferred:
            print(f"CI-only: {c.id} ({c.ci_reason}); run with --full to include it")
        if fast is not None:
            note = (
                ""
                if stored is not False
                else "; the tree changed during the run, so nothing was stored"
            )
            print(
                f"fast gate: {len(fast.reused)} result(s) reused from identical inputs{note}"
            )
    if setup_error:
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
