from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

import yaml

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import check as check_runner  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]

EXPECTED_GATE_PREFIX = ["uv", "run", "--locked", "python", ".harness/check.py"]
EXPECTED_MATRIX_OSES = ["ubuntu-latest", "windows-latest"]
EXPECTED_OBSERVER_RUNS = [
    ["pnpm", "install", "--frozen-lockfile"],
    ["pnpm", "run", "typecheck"],
    ["pnpm", "test"],
]
EXPECTED_GDD_RUNNER_PYTEST_PREFIX = ["uv", "run", "--locked", "python", "-m", "pytest"]
EXPECTED_GDD_RUNNER_SUITES = frozenset(
    {
        "skills/engineering/gdd/scripts/tests/test_agent_run.py",
        "skills/engineering/gdd/scripts/tests/test_detach_supervisors.py",
        "skills/engineering/gdd/scripts/tests/test_gdd.py",
        "skills/engineering/gdd/scripts/tests/test_no_window.py",
        "skills/engineering/gdd/scripts/tests/test_paseo_run_python.py",
        "skills/engineering/gdd/scripts/tests/test_orca_run_python.py",
        "skills/engineering/gdd/scripts/tests/test_watch_pr_checks.py",
        "skills/engineering/gdd/scripts/tests/test_route_loading.py",
        "skills/engineering/gdd-route-cc/scripts/tests",
        "skills/engineering/gdd-route-codex/scripts/tests",
        "skills/engineering/gdd-route-copilot/scripts/tests",
        "skills/engineering/gdd-route-dsh/scripts/tests",
        "skills/engineering/gdd-route-omo/scripts/tests",
        "skills/engineering/gdd-route-omp/scripts/tests",
        "skills/engineering/gdd-route-opencode/scripts/tests",
        "skills/engineering/gdd-route-pi/scripts/tests",
    }
)


def _capture_main(
    argv: list[str],
    *,
    checks: tuple[check_runner.CheckSpec, ...] | None = None,
    root: Path = REPO_ROOT,
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        if checks is None:
            rc = check_runner.main(argv, root=root)
        else:
            rc = check_runner.main(argv, checks=checks, root=root)
    return rc, stdout.getvalue(), stderr.getvalue()


def _is_continue_on_error_enabled(value: object) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str) and value.strip().lower() == "false":
        return False
    return True


def _is_disabled_if(value: object) -> bool:
    if value is False:
        return True
    if not isinstance(value, str):
        return False
    cleaned = value.strip().lower()
    if cleaned == "false":
        return True
    if cleaned.startswith("${{") and cleaned.endswith("}}"):
        if cleaned[3:-2].strip() == "false":
            return True
    return False


def _effective_matrix_oses(job: Mapping[str, object]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    strategy = job.get("strategy")
    if not isinstance(strategy, dict):
        return [], ["missing strategy mapping"]
    matrix = strategy.get("matrix")
    if not isinstance(matrix, dict):
        return [], ["missing strategy.matrix mapping"]
    raw_os = matrix.get("os")
    if not isinstance(raw_os, list) or not all(
        isinstance(item, str) for item in raw_os
    ):
        return [], [f"strategy.matrix.os must be a list of strings, got {raw_os!r}"]
    effective: list[dict[str, object]] = [{"os": name} for name in raw_os]
    excludes = matrix.get("exclude")
    if excludes is not None:
        if not isinstance(excludes, list):
            errors.append("strategy.matrix.exclude must be a list")
        else:
            for rule in excludes:
                if not isinstance(rule, dict):
                    errors.append(f"matrix exclude entry is not a mapping: {rule!r}")
                    continue
                effective = [
                    row
                    for row in effective
                    if not all(row.get(k) == v for k, v in rule.items())
                ]
    includes = matrix.get("include")
    if includes is not None:
        if not isinstance(includes, list):
            errors.append("strategy.matrix.include must be a list")
        else:
            for rule in includes:
                if not isinstance(rule, dict):
                    errors.append(f"matrix include entry is not a mapping: {rule!r}")
                    continue
                os_val = rule.get("os")
                if isinstance(os_val, str) and all(
                    row.get("os") != os_val for row in effective
                ):
                    effective.append(dict(rule))
    return [str(row["os"]) for row in effective], errors


def _check_required_setup_steps(
    job_name: str,
    steps: list[object],
    required_uses: tuple[str, ...],
) -> list[str]:
    problems: list[str] = []
    seen_prefixes: set[str] = set()
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            problems.append(f"{job_name}.steps[{idx}] is not a mapping")
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            problems.append(f"{job_name}.steps[{idx}] sets continue-on-error")
        if _is_disabled_if(step.get("if")):
            problems.append(
                f"{job_name}.steps[{idx}] is disabled via if: {step.get('if')!r}"
            )
        uses = step.get("uses")
        if isinstance(uses, str):
            for prefix in required_uses:
                if uses.startswith(prefix):
                    if step.get("if") is not None:
                        problems.append(
                            f"{job_name}.steps[{idx}] ({prefix}) has conditional if: {step.get('if')!r}"
                        )
                    elif not _is_continue_on_error_enabled(
                        step.get("continue-on-error")
                    ):
                        seen_prefixes.add(prefix)
    for prefix in required_uses:
        if prefix not in seen_prefixes:
            problems.append(f"{job_name} missing active step using {prefix!r}")
    return problems


def _validate_test_job(
    job: Mapping[str, object],
    steps: list[object],
    registry_groups: tuple[str, ...],
) -> list[str]:
    problems = _check_required_setup_steps(
        "test", steps, ("actions/checkout@", "astral-sh/setup-uv@")
    )
    job_uncovered = _is_continue_on_error_enabled(job.get("continue-on-error"))
    if job.get("if") is not None:
        problems.append(f"job 'test' has disallowed if: {job.get('if')!r}")
        job_uncovered = True

    covered_groups: set[str] = set()
    seen_invocations: list[tuple[str, ...]] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        run_cmd = step.get("run")
        if not isinstance(run_cmd, str):
            continue
        cleaned = run_cmd.strip()
        if step.get("if") is not None:
            problems.append(f"test.steps[{idx}] has conditional if: {step.get('if')!r}")
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            continue
        tokens = shlex.split(cleaned)
        if tokens[: len(EXPECTED_GATE_PREFIX)] != EXPECTED_GATE_PREFIX:
            problems.append(f"test.steps[{idx}] runs non-gate command: {cleaned!r}")
            continue
        extra = tokens[len(EXPECTED_GATE_PREFIX) :]
        if job_uncovered:
            continue
        if not extra:
            seen_invocations.append(tuple(registry_groups))
            covered_groups.update(registry_groups)
        elif len(extra) == 2 and extra[0] == "--group":
            group = extra[1]
            if group not in registry_groups:
                problems.append(f"test.steps[{idx}] targets unknown group {group!r}")
            else:
                seen_invocations.append((group,))
                covered_groups.add(group)
        elif len(extra) == 1 and extra[0].startswith("--group="):
            group = extra[0].split("=", 1)[1]
            if group not in registry_groups:
                problems.append(f"test.steps[{idx}] targets unknown group {group!r}")
            else:
                seen_invocations.append((group,))
                covered_groups.add(group)
        else:
            problems.append(
                f"test.steps[{idx}] passes unexpected check.py args: {extra!r}"
            )

    if not seen_invocations:
        problems.append("no active 'test' job step invokes .harness/check.py")
    else:
        seen_group_hits: set[str] = set()
        for group_tuple in seen_invocations:
            overlap = seen_group_hits.intersection(group_tuple)
            if overlap:
                problems.append(
                    f"duplicate check.py invocation covers group(s) more than once: {sorted(overlap)}"
                )
            seen_group_hits.update(group_tuple)
    missing_groups = [g for g in registry_groups if g not in covered_groups]
    if missing_groups:
        problems.append(f"registry groups missing from CI: {missing_groups}")
    return problems


def _validate_observer_job(job: Mapping[str, object], steps: list[object]) -> list[str]:
    problems = _check_required_setup_steps(
        "gdd-observer",
        steps,
        ("actions/checkout@", "pnpm/action-setup@", "actions/setup-node@"),
    )
    if job.get("if") is not None:
        problems.append(f"job 'gdd-observer' has disallowed if: {job.get('if')!r}")
    if job.get("runs-on") != "${{ matrix.os }}":
        problems.append(
            f"gdd-observer runs-on must be '${{{{ matrix.os }}}}', got {job.get('runs-on')!r}"
        )
    oses, matrix_errs = _effective_matrix_oses(job)
    problems.extend(f"gdd-observer: {e}" for e in matrix_errs)
    if oses != EXPECTED_MATRIX_OSES:
        problems.append(
            f"gdd-observer effective matrix os must be {EXPECTED_MATRIX_OSES!r}, got {oses!r}"
        )
    defaults = job.get("defaults")
    wd = (
        defaults.get("run", {}).get("working-directory")
        if isinstance(defaults, dict) and isinstance(defaults.get("run"), dict)
        else None
    )
    if wd != "paseo-plugins/gdd-observer":
        problems.append(
            f"gdd-observer working-directory must be 'paseo-plugins/gdd-observer', got {wd!r}"
        )
    run_tokens_list: list[list[str]] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        run_cmd = step.get("run")
        if not isinstance(run_cmd, str):
            continue
        if step.get("if") is not None:
            problems.append(
                f"gdd-observer.steps[{idx}] has conditional if: {step.get('if')!r}"
            )
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            continue
        tokens = shlex.split(run_cmd.strip())
        run_tokens_list.append(tokens)
    if run_tokens_list != EXPECTED_OBSERVER_RUNS:
        problems.append(
            f"gdd-observer run steps must be exactly {EXPECTED_OBSERVER_RUNS!r}, got {run_tokens_list!r}"
        )
    return problems


def _validate_gdd_runner_job(
    job: Mapping[str, object], steps: list[object]
) -> list[str]:
    problems = _check_required_setup_steps(
        "gdd-runner", steps, ("actions/checkout@", "astral-sh/setup-uv@")
    )
    if job.get("if") is not None:
        problems.append(f"job 'gdd-runner' has disallowed if: {job.get('if')!r}")
    if job.get("runs-on") != "${{ matrix.os }}":
        problems.append(
            f"gdd-runner runs-on must be '${{{{ matrix.os }}}}', got {job.get('runs-on')!r}"
        )
    oses, matrix_errs = _effective_matrix_oses(job)
    problems.extend(f"gdd-runner: {e}" for e in matrix_errs)
    if oses != EXPECTED_MATRIX_OSES:
        problems.append(
            f"gdd-runner effective matrix os must be {EXPECTED_MATRIX_OSES!r}, got {oses!r}"
        )
    pytest_runs = 0
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        run_cmd = step.get("run")
        if not isinstance(run_cmd, str):
            continue
        cleaned = run_cmd.strip()
        if "requirements.txt" in cleaned:
            problems.append(
                f"gdd-runner.steps[{idx}] still references legacy requirements.txt"
            )
        step_if = step.get("if")
        if step_if == "runner.os == 'Linux'":
            if "apt-get install" not in cleaned or "tmux" not in cleaned:
                problems.append(
                    f"gdd-runner.steps[{idx}] unexpected Linux-only command: {cleaned!r}"
                )
            continue
        if step_if is not None:
            problems.append(
                f"gdd-runner.steps[{idx}] has disallowed conditional if: {step_if!r}"
            )
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            continue
        tokens = shlex.split(cleaned)
        if tokens[: len(EXPECTED_GDD_RUNNER_PYTEST_PREFIX)] != (
            EXPECTED_GDD_RUNNER_PYTEST_PREFIX
        ):
            problems.append(
                f"gdd-runner.steps[{idx}] runs unexpected command: {cleaned!r}"
            )
            continue
        pytest_runs += 1
        suite_args = {
            tok
            for tok in tokens[len(EXPECTED_GDD_RUNNER_PYTEST_PREFIX) :]
            if not tok.startswith("-")
        }
        missing_suites = sorted(EXPECTED_GDD_RUNNER_SUITES - suite_args)
        if missing_suites:
            problems.append(
                f"gdd-runner.steps[{idx}] missing required test suite(s): {missing_suites}"
            )
    if pytest_runs != 1:
        problems.append(
            f"gdd-runner must have exactly 1 active pytest step, got {pytest_runs}"
        )
    return problems


def _validate_ci_workflow(
    workflow: Mapping[str, object],
    registry_groups: tuple[str, ...],
) -> list[str]:
    problems: list[str] = []
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return ["workflow defines no jobs"]

    expected_jobs = {"test", "gdd-observer", "gdd-runner"}
    missing_jobs = sorted(expected_jobs - set(jobs))
    if missing_jobs:
        problems.append(f"missing expected CI jobs: {missing_jobs}")

    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            problems.append(f"job {job_name!r} is not a mapping")
            continue
        if _is_continue_on_error_enabled(job.get("continue-on-error")):
            problems.append(f"job {job_name!r} sets continue-on-error")
        steps = job.get("steps")
        if not isinstance(steps, list):
            problems.append(f"job {job_name!r} has no steps list")
            continue
        if job_name == "test":
            problems.extend(_validate_test_job(job, steps, registry_groups))
        elif job_name == "gdd-observer":
            problems.extend(_validate_observer_job(job, steps))
        elif job_name == "gdd-runner":
            problems.extend(_validate_gdd_runner_job(job, steps))
        else:
            problems.append(f"unexpected CI job {job_name!r}")
    return problems


class CheckRunnerTests(unittest.TestCase):
    def test_cwd_independence_from_temp_directory_runs_real_check(self) -> None:
        script = REPO_ROOT / ".harness" / "check.py"
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        list_run = subprocess.run(
            [sys.executable, str(script), "--list", "--json"],
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            creationflags=creationflags,
        )
        self.assertEqual(list_run.returncode, 0, list_run.stderr)
        payload = json.loads(list_run.stdout)
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["groups"], ["core", "evals"])
        ids = [entry["id"] for entry in payload["checks"]]
        self.assertIn("eol", ids)
        self.assertIn("vendor-shared", ids)
        self.assertIn("trigger-evals", ids)

        # Exercise an actual check execution from $TEMP to verify __file__ root resolution.
        real_run = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; sys.path.insert(0, sys.argv[1]); import check; "
                    "eol = next(c for c in check.DEFAULT_CHECKS if c.id == 'eol'); "
                    "raise SystemExit(check.main(['--json'], checks=(eol,)))"
                ),
                str(HARNESS_DIR),
            ],
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            creationflags=creationflags,
        )
        self.assertEqual(real_run.returncode, 0, real_run.stderr)
        real_payload = json.loads(real_run.stdout)
        self.assertTrue(real_payload["ok"])
        self.assertEqual(real_payload["checks"][0]["id"], "eol")
        self.assertEqual(real_payload["checks"][0]["status"], "PASS")
        self.assertIn("LF-clean", real_payload["checks"][0]["detail"])

    def test_resolve_executable_preserves_symlinked_venv_python(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-venv-symlink-") as tmp:
            venv_dir = Path(tmp) / "fake-venv"
            bin_dir = venv_dir / ("Scripts" if sys.platform == "win32" else "bin")
            bin_dir.mkdir(parents=True)
            (venv_dir / "pyvenv.cfg").write_text(
                f"home = {Path(sys.base_prefix)}\n"
                "include-system-site-packages = false\n",
                encoding="utf-8",
            )
            link_path = bin_dir / Path(sys.executable).name
            try:
                os.symlink(sys.executable, link_path)
            except OSError:
                # On Windows without symlink privileges, verify _resolve_executable
                # directly does not dereference an absolute path via realpath.
                with mock.patch.object(
                    check_runner.os.path, "realpath"
                ) as realpath_mock:
                    resolved = check_runner._resolve_executable(sys.executable)
                self.assertEqual(resolved, sys.executable)
                realpath_mock.assert_not_called()
                return

            self.assertEqual(
                check_runner._resolve_executable(str(link_path)), str(link_path)
            )
            outcome = check_runner._run_cmd(
                [str(link_path), "-c", "import sys; print(sys.prefix)"],
                cwd=REPO_ROOT,
            )
            self.assertEqual(outcome.returncode, 0, outcome.stderr)
            self.assertEqual(
                os.path.realpath(outcome.stdout.strip()),
                os.path.realpath(venv_dir),
            )

    def test_list_human_and_group_filter(self) -> None:
        rc, out, err = _capture_main(["--list", "--group", "evals"])
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        lines = [line for line in out.strip().splitlines() if line]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("trigger-evals\tevals\trequired\t"))
        self.assertTrue(lines[1].startswith("pytest-evals\tevals\trequired\t"))

    def test_bad_args_duplicate_group_and_help_combinations_exit_2(self) -> None:
        ran = False

        def boom(_root: Path) -> check_runner.CheckResult:
            nonlocal ran
            ran = True
            return check_runner.CheckResult("PASS", "should not run")

        specs = (
            check_runner.CheckSpec("a", "A", "core", boom),
            check_runner.CheckSpec("b", "B", "evals", boom),
        )
        for bad_argv, expected_err in (
            (["--group", "missing"], "unknown group"),
            (["--bogus"], "unknown argument"),
            (["--group"], "missing value"),
            (["--group", "core", "--group", "evals"], "duplicate --group"),
            (["--group=core", "--group", "evals"], "duplicate --group"),
            (["--group", "core", "--group=core"], "duplicate --group"),
            (["--help", "--bogus"], "unknown argument"),
            (["--help", "--list"], "--help cannot be combined"),
            (["--json", "--help"], "--help cannot be combined"),
            (["--group", "core", "-h"], "--help cannot be combined"),
        ):
            rc, out, err = _capture_main(bad_argv, checks=specs)
            self.assertEqual(rc, 2, (bad_argv, out, err))
            self.assertEqual(out, "")
            self.assertIn(expected_err, err, (bad_argv, err))
            self.assertFalse(ran)

        rc_help, out_help, err_help = _capture_main(["--help"], checks=specs)
        self.assertEqual(rc_help, 0)
        self.assertIn("usage: check.py", out_help)
        self.assertEqual(err_help, "")
        self.assertFalse(ran)

        rc_lj, out_lj, err_lj = _capture_main(["--list", "--json"], checks=specs)
        self.assertEqual(rc_lj, 0)
        self.assertEqual(err_lj, "")
        self.assertEqual(json.loads(out_lj)["groups"], ["core", "evals"])

    def test_json_schema_and_slowest_first_human_output(self) -> None:
        specs = (
            check_runner.CheckSpec(
                "fast",
                "Fast check",
                "core",
                lambda _r: check_runner.CheckResult("PASS", "ok"),
            ),
            check_runner.CheckSpec(
                "opt-skip",
                "Optional skipped",
                "core",
                lambda _r: check_runner.CheckResult("SKIP", "tool absent"),
                required=False,
            ),
        )
        rc, out, err = _capture_main(["--json"], checks=specs)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertEqual(data["schema_version"], 1)
        self.assertTrue(data["ok"])
        self.assertEqual(data["partial"], ["opt-skip"])
        self.assertEqual(len(data["checks"]), 2)
        for entry in data["checks"]:
            self.assertEqual(set(entry.keys()), {"id", "status", "detail", "ms"})
            self.assertIsInstance(entry["ms"], int)

        rc_human, human, _ = _capture_main([], checks=specs)
        self.assertEqual(rc_human, 0)
        self.assertIn("GATE: PASS (partial: opt-skip)", human)
        self.assertIn("Timing (slowest first):", human)

    def test_skill_revisions_honest_skip_on_non_pr_and_required_on_pr(self) -> None:
        rev_spec = next(
            c for c in check_runner.DEFAULT_CHECKS if c.id == "skill-revisions"
        )
        ok_spec = check_runner.CheckSpec(
            "ok",
            "OK",
            "core",
            lambda _r: check_runner.CheckResult("PASS", "ok"),
        )
        clean_env = {k: v for k, v in os.environ.items() if k != "GITHUB_EVENT_NAME"}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            rc, out, _ = _capture_main(["--json"], checks=(ok_spec, rev_spec))
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["partial"], ["skill-revisions"])
        self.assertEqual(data["checks"][1]["status"], "SKIP")

        # On a pull_request event, a SKIP from skill-revisions must rewrite to FAIL.
        forced_skip = check_runner.CheckSpec(
            "skill-revisions",
            rev_spec.title,
            "core",
            lambda _r: check_runner.CheckResult("SKIP", "unexpected skip"),
            required=rev_spec.required,
        )
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request"}):
            rc_pr, out_pr, _ = _capture_main(["--json"], checks=(ok_spec, forced_skip))
        self.assertEqual(rc_pr, 1)
        pr_data = json.loads(out_pr)
        self.assertFalse(pr_data["ok"])
        self.assertEqual(pr_data["checks"][1]["status"], "FAIL")
        self.assertIn("required check returned SKIP", pr_data["checks"][1]["detail"])

    def test_required_skip_and_boundary_rewrite_to_fail_before_counts(self) -> None:
        specs = (
            check_runner.CheckSpec(
                "req-skip",
                "Required skipped check",
                "core",
                lambda _r: check_runner.CheckResult("SKIP", "missing binary"),
                required=True,
            ),
            check_runner.CheckSpec(
                "req-boundary",
                "Required boundary check",
                "core",
                lambda _r: check_runner.CheckResult("BOUNDARY", "wrong platform"),
                required=True,
            ),
        )
        rc, out, _ = _capture_main(["--json"], checks=specs)
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertEqual(data["partial"], [])
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertIn("required check returned SKIP", data["checks"][0]["detail"])
        self.assertEqual(data["checks"][1]["status"], "FAIL")
        self.assertIn("required check returned BOUNDARY", data["checks"][1]["detail"])

        rc_h, human, _ = _capture_main([], checks=specs)
        self.assertEqual(rc_h, 1)
        self.assertIn("0 passed, 2 failed, 0 skipped", human)
        self.assertIn("GATE: FAIL", human)

    def test_empty_check_registry_fails_closed(self) -> None:
        rc, out, _ = _capture_main([], checks=())
        self.assertEqual(rc, 1)
        self.assertIn("GATE: FAIL (no checks executed)", out)

        rc_json, out_json, _ = _capture_main(["--json"], checks=())
        self.assertEqual(rc_json, 1)
        data = json.loads(out_json)
        self.assertEqual(data["schema_version"], 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["checks"], [])

    def test_all_optional_skipped_or_boundary_fails_empty_instrument(self) -> None:
        specs = (
            check_runner.CheckSpec(
                "opt-a",
                "Optional skip",
                "core",
                lambda _r: check_runner.CheckResult("SKIP", "missing tool"),
                required=False,
            ),
            check_runner.CheckSpec(
                "opt-b",
                "Optional boundary",
                "core",
                lambda _r: check_runner.CheckResult("BOUNDARY", "wrong OS"),
                required=False,
            ),
        )
        rc, human, _ = _capture_main([], checks=specs)
        self.assertEqual(rc, 1)
        self.assertIn("GATE: FAIL (no checks executed)", human)

        rc_json, out_json, _ = _capture_main(["--json"], checks=specs)
        self.assertEqual(rc_json, 1)
        data = json.loads(out_json)
        self.assertFalse(data["ok"])
        self.assertEqual(data["partial"], ["opt-a", "opt-b"])

    def test_must_fail_negative_fixture_propagates_bounded_failure(self) -> None:
        def failing_fixture(root: Path) -> check_runner.CheckResult:
            outcome = check_runner._run_cmd(
                [
                    sys.executable,
                    "-c",
                    "import sys; print('\\n'.join(f'err-{i}' for i in range(40))); sys.exit(1)",
                ],
                cwd=root,
            )
            return check_runner._outcome_to_result(outcome, ok_fallback="never")

        specs = (
            check_runner.CheckSpec(
                "neg-fixture", "Negative fixture", "core", failing_fixture
            ),
        )
        rc, human, _ = _capture_main([], checks=specs)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL  Negative fixture (exit 1)", human)
        self.assertIn("err-0", human)
        self.assertNotIn("err-39", human)
        self.assertIn("GATE: FAIL", human)

    def test_subprocess_timeout_preserves_reason_even_with_stdout(self) -> None:
        outcome = check_runner._run_cmd(
            [
                sys.executable,
                "-c",
                "import sys, time; print('child stdout noise', flush=True); time.sleep(30)",
            ],
            cwd=REPO_ROOT,
            timeout=0.3,
        )
        self.assertFalse(outcome.setup_error)
        self.assertTrue(outcome.timed_out)
        self.assertEqual(outcome.returncode, -1)
        self.assertIn("command timed out", outcome.timeout_detail)
        self.assertIn("child stdout noise", outcome.stdout)
        lines = check_runner._failure_lines(outcome, tail=True)
        self.assertEqual(lines[0], outcome.timeout_detail)
        self.assertIn("child stdout noise", lines)

    def test_capture_read_failure_after_timeout_fails_closed_exit_2(self) -> None:
        def timed_out_unreadable(root: Path) -> check_runner.CheckResult:
            with mock.patch.object(
                check_runner,
                "_read_temp_output",
                side_effect=OSError("temp capture unreadable"),
            ):
                outcome = check_runner._run_cmd(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    cwd=root,
                    timeout=0.2,
                )
            self.assertTrue(outcome.setup_error)
            self.assertTrue(outcome.timed_out)
            self.assertIn("command timed out", outcome.stderr)
            self.assertIn("failed to read captured output", outcome.stderr)
            return check_runner._outcome_to_result(outcome, ok_fallback="never")

        specs = (
            check_runner.CheckSpec(
                "timeout-read-fail",
                "Timeout capture failure",
                "core",
                timed_out_unreadable,
            ),
        )
        rc, out, _ = _capture_main(["--json"], checks=specs)
        self.assertEqual(rc, 2)
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertIn("command timed out", data["checks"][0]["detail"])
        self.assertIn("failed to read captured output", data["checks"][0]["detail"])

    def test_wait_polls_in_bounded_slices_and_kills_tree_on_keyboard_interrupt(
        self,
    ) -> None:
        fake_proc = mock.MagicMock()
        seen_slices: list[float] = []

        def wait_side_effect(*, timeout: float) -> int:
            seen_slices.append(timeout)
            if len(seen_slices) == 1:
                raise subprocess.TimeoutExpired(["python"], timeout)
            raise KeyboardInterrupt()

        fake_proc.wait.side_effect = wait_side_effect
        with (
            mock.patch.object(check_runner.subprocess, "Popen", return_value=fake_proc),
            mock.patch.object(check_runner, "_terminate_process_tree") as kill_tree,
        ):
            with self.assertRaises(KeyboardInterrupt):
                check_runner._run_cmd(
                    [sys.executable, "-V"], cwd=REPO_ROOT, timeout=300.0
                )
        self.assertEqual(len(seen_slices), 2)
        self.assertTrue(
            all(0 < s <= check_runner.WAIT_POLL_INTERVAL_SECS for s in seen_slices),
            f"wait slices must be bounded for Ctrl-C delivery: {seen_slices}",
        )
        kill_tree.assert_called_once_with(fake_proc)

    def test_unreadable_capture_fails_closed_with_exit_2(self) -> None:
        with mock.patch.object(
            check_runner,
            "_read_temp_output",
            side_effect=OSError("capture file unreadable"),
        ):
            outcome = check_runner._run_cmd([sys.executable, "-V"], cwd=REPO_ROOT)
        self.assertTrue(outcome.setup_error)
        self.assertIsNone(outcome.returncode)
        self.assertIn("failed to read captured output", outcome.stderr)

    def test_windows_batch_shim_is_refused_with_setup_error(self) -> None:
        with (
            mock.patch.object(check_runner.sys, "platform", "win32"),
            mock.patch.object(
                check_runner,
                "_resolve_executable",
                return_value=r"C:\Program Files\Tool\shim.cmd",
            ),
        ):
            outcome = check_runner._run_cmd(["shim", "--version"], cwd=REPO_ROOT)
        self.assertTrue(outcome.setup_error)
        self.assertIsNone(outcome.returncode)
        self.assertIn("refusing Windows batch shim", outcome.stderr)

    def test_eol_parser_flags_crlf_and_mixed_and_ignores_lf(self) -> None:
        sample = (
            "i/lf    w/lf    attr/text=auto eol=lf\tAGENTS.md\n"
            "i/crlf  w/crlf  attr/\tbad/crlf.py\n"
            "i/mixed w/mixed attr/\tbad/mixed.md\n"
            "i/-text w/-text attr/\tassets/logo.png\n"
        )
        self.assertEqual(
            check_runner._parse_non_lf_paths(sample),
            [("bad/crlf.py", "i/crlf"), ("bad/mixed.md", "i/mixed")],
        )

    def test_eol_check_fails_closed_on_zero_tracked_files(self) -> None:
        empty_outcome = check_runner.CmdOutcome(0, "", "")
        with mock.patch.object(check_runner, "_run_cmd", return_value=empty_outcome):
            result = check_runner._check_eol(REPO_ROOT)
        self.assertEqual(result.status, "FAIL")
        self.assertIn("0 tracked files", result.detail)

    def test_ci_workflow_parity_and_real_yaml_negative_mutations(self) -> None:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        real_wf = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertIsInstance(real_wf, dict)
        groups = check_runner._known_groups(check_runner.DEFAULT_CHECKS)
        self.assertEqual(_validate_ci_workflow(real_wf, groups), [])

        # 1. Duplicate gate invocation in `test` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"].append(
            {"run": "uv run --locked python .harness/check.py"}
        )
        self.assertTrue(
            any("duplicate check.py" in p for p in _validate_ci_workflow(wf, groups))
        )

        # 2. Disabled checkout step in `test` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][0]["if"] = "${{ false }}"
        self.assertTrue(
            any("actions/checkout@" in p for p in _validate_ci_workflow(wf, groups))
        )

        # 3. Restated inline check step inside `test` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"].append(
            {"run": "python .harness/checks/check_frontmatter.py"}
        )
        self.assertTrue(
            any("non-gate command" in p for p in _validate_ci_workflow(wf, groups))
        )

        # 4. Restated harness check inside `gdd-observer` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-observer"]["steps"].append(
            {"run": "python .harness/checks/check_frontmatter.py"}
        )
        self.assertTrue(
            any(
                "gdd-observer run steps must be exactly" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # 5. Echo replacing `pnpm test` in `gdd-observer` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-observer"]["steps"][-1]["run"] = "echo pnpm test"
        self.assertTrue(
            any(
                "gdd-observer run steps must be exactly" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # 6. Echo replacing pytest in `gdd-runner` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["run"] = (
            "echo uv run --locked python -m pytest"
        )
        self.assertTrue(
            any(
                "runs unexpected command" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # 7. Matrix `exclude` removing Windows from `gdd-runner` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["exclude"] = [
            {"os": "windows-latest"}
        ]
        self.assertTrue(
            any("effective matrix os" in p for p in _validate_ci_workflow(wf, groups))
        )

        # 8. Platform-conditional skip on `gdd-runner` pytest step must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["if"] = "runner.os == 'Linux'"
        self.assertTrue(
            any(
                "unexpected Linux-only" in p or "must have exactly 1 active pytest" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # 9. Disabled job / step (`if: false`, `if: ${{ false }}`) and continue-on-error must fail.
        for bad_if in (False, "false", "${{ false }}"):
            wf = copy.deepcopy(real_wf)
            wf["jobs"]["test"]["steps"][-1]["if"] = bad_if
            self.assertTrue(
                any("conditional if" in p for p in _validate_ci_workflow(wf, groups))
            )
            wf = copy.deepcopy(real_wf)
            wf["jobs"]["test"]["if"] = bad_if
            probs = _validate_ci_workflow(wf, groups)
            self.assertTrue(any("disallowed if" in p for p in probs), probs)
            self.assertTrue(any("missing from CI" in p for p in probs), probs)

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["continue-on-error"] = True
        self.assertTrue(
            any("continue-on-error" in p for p in _validate_ci_workflow(wf, groups))
        )

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][-1]["continue-on-error"] = "true"
        self.assertTrue(
            any("continue-on-error" in p for p in _validate_ci_workflow(wf, groups))
        )

        # 10. Partial group coverage fails; clean split (`--group core` + `--group evals`) passes.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][-1]["run"] = (
            "uv run --locked python .harness/check.py --group core"
        )
        self.assertTrue(
            any("missing from CI" in p for p in _validate_ci_workflow(wf, groups))
        )
        wf["jobs"]["test"]["steps"].append(
            {"run": "uv run --locked python .harness/check.py --group evals"}
        )
        self.assertEqual(_validate_ci_workflow(wf, groups), [])


if __name__ == "__main__":
    unittest.main()
