from __future__ import annotations

import contextlib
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
        inner = cleaned[3:-2].strip()
        if inner == "false":
            return True
    return False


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

    expected_prefix = ["uv", "run", "--locked", "python", ".harness/check.py"]
    covered_groups: set[str] = set()
    gate_invocations = 0

    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            problems.append(f"job {job_name!r} is not a mapping")
            continue
        if _is_continue_on_error_enabled(job.get("continue-on-error")):
            problems.append(f"job {job_name!r} sets continue-on-error")
        if _is_disabled_if(job.get("if")):
            problems.append(f"job {job_name!r} is disabled via if: {job.get('if')!r}")
        steps = job.get("steps")
        if not isinstance(steps, list):
            problems.append(f"job {job_name!r} has no steps list")
            continue

        if job_name == "test":
            job_uncovered = _is_continue_on_error_enabled(
                job.get("continue-on-error")
            ) or _is_disabled_if(job.get("if"))
            if job.get("if") is not None and not _is_disabled_if(job.get("if")):
                problems.append(f"job 'test' has disallowed if: {job.get('if')!r}")
                job_uncovered = True
            for idx, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                run_cmd = step.get("run")
                if not isinstance(run_cmd, str):
                    continue
                cleaned = run_cmd.strip()
                if step.get("if") is not None:
                    problems.append(
                        f"test.steps[{idx}] has conditional if: {step.get('if')!r}"
                    )
                    continue
                if _is_continue_on_error_enabled(step.get("continue-on-error")):
                    problems.append(f"test.steps[{idx}] sets continue-on-error")
                    continue
                tokens = shlex.split(cleaned)
                if tokens[: len(expected_prefix)] != expected_prefix:
                    problems.append(
                        f"test.steps[{idx}] runs non-gate command: {cleaned!r}"
                    )
                    continue
                extra = tokens[len(expected_prefix) :]
                if job_uncovered:
                    continue
                gate_invocations += 1
                if not extra:
                    covered_groups.update(registry_groups)
                elif len(extra) == 2 and extra[0] == "--group":
                    group = extra[1]
                    if group not in registry_groups:
                        problems.append(
                            f"test.steps[{idx}] targets unknown group {group!r}"
                        )
                    else:
                        covered_groups.add(group)
                elif len(extra) == 1 and extra[0].startswith("--group="):
                    group = extra[0].split("=", 1)[1]
                    if group not in registry_groups:
                        problems.append(
                            f"test.steps[{idx}] targets unknown group {group!r}"
                        )
                    else:
                        covered_groups.add(group)
                else:
                    problems.append(
                        f"test.steps[{idx}] passes unexpected check.py args: {extra!r}"
                    )
        elif job_name == "gdd-observer":
            matrix = (
                (job.get("strategy") or {}).get("matrix")
                if isinstance(job.get("strategy"), dict)
                else None
            )
            os_list = matrix.get("os") if isinstance(matrix, dict) else None
            if os_list != ["ubuntu-latest", "windows-latest"]:
                problems.append(
                    f"gdd-observer matrix os must be ['ubuntu-latest', 'windows-latest'], got {os_list!r}"
                )
            run_cmds: list[str] = []
            for idx, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                if _is_continue_on_error_enabled(step.get("continue-on-error")):
                    problems.append(f"gdd-observer.steps[{idx}] sets continue-on-error")
                if _is_disabled_if(step.get("if")):
                    problems.append(f"gdd-observer.steps[{idx}] is disabled via if")
                if isinstance(step.get("run"), str):
                    run_cmds.append(step["run"].strip())
            if not any("pnpm run typecheck" in cmd for cmd in run_cmds):
                problems.append("gdd-observer missing 'pnpm run typecheck' step")
            if not any("pnpm test" in cmd for cmd in run_cmds):
                problems.append("gdd-observer missing 'pnpm test' step")
        elif job_name == "gdd-runner":
            matrix = (
                (job.get("strategy") or {}).get("matrix")
                if isinstance(job.get("strategy"), dict)
                else None
            )
            os_list = matrix.get("os") if isinstance(matrix, dict) else None
            if os_list != ["ubuntu-latest", "windows-latest"]:
                problems.append(
                    f"gdd-runner matrix os must be ['ubuntu-latest', 'windows-latest'], got {os_list!r}"
                )
            saw_pytest = False
            for idx, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                if _is_continue_on_error_enabled(step.get("continue-on-error")):
                    problems.append(f"gdd-runner.steps[{idx}] sets continue-on-error")
                if _is_disabled_if(step.get("if")):
                    problems.append(f"gdd-runner.steps[{idx}] is disabled via if")
                run_cmd = step.get("run")
                if isinstance(run_cmd, str):
                    if "requirements.txt" in run_cmd:
                        problems.append(
                            f"gdd-runner.steps[{idx}] still references legacy requirements.txt"
                        )
                    if "uv run --locked python -m pytest" in run_cmd:
                        saw_pytest = True
            if not saw_pytest:
                problems.append(
                    "gdd-runner missing 'uv run --locked python -m pytest' step"
                )
        else:
            problems.append(f"unexpected CI job {job_name!r}")

    if gate_invocations == 0:
        problems.append("no active 'test' job step invokes .harness/check.py")
    missing_groups = [g for g in registry_groups if g not in covered_groups]
    if missing_groups:
        problems.append(f"registry groups missing from CI: {missing_groups}")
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

    def test_list_human_and_group_filter(self) -> None:
        rc, out, err = _capture_main(["--list", "--group", "evals"])
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        lines = [line for line in out.strip().splitlines() if line]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("trigger-evals\tevals\trequired\t"))
        self.assertTrue(lines[1].startswith("pytest-evals\tevals\trequired\t"))

    def test_unknown_group_and_unknown_flag_exit_2(self) -> None:
        ran = False

        def boom(_root: Path) -> check_runner.CheckResult:
            nonlocal ran
            ran = True
            return check_runner.CheckResult("PASS", "should not run")

        specs = (check_runner.CheckSpec("only", "Only", "core", boom),)
        rc, out, err = _capture_main(["--group", "missing"], checks=specs)
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("unknown group", err)
        self.assertFalse(ran)

        rc2, _, err2 = _capture_main(["--bogus"], checks=specs)
        self.assertEqual(rc2, 2)
        self.assertIn("unknown argument", err2)
        self.assertFalse(ran)

        rc3, _, err3 = _capture_main(["--group"], checks=specs)
        self.assertEqual(rc3, 2)
        self.assertIn("missing value", err3)
        self.assertFalse(ran)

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

    def test_ci_workflow_parity_and_negative_mutations(self) -> None:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertIsInstance(workflow, dict)
        groups = check_runner._known_groups(check_runner.DEFAULT_CHECKS)
        self.assertEqual(_validate_ci_workflow(workflow, groups), [])

        gate_cmd = "uv run --locked python .harness/check.py"
        base_jobs = {
            "gdd-observer": {
                "strategy": {"matrix": {"os": ["ubuntu-latest", "windows-latest"]}},
                "steps": [
                    {"run": "pnpm install --frozen-lockfile"},
                    {"run": "pnpm run typecheck"},
                    {"run": "pnpm test"},
                ],
            },
            "gdd-runner": {
                "strategy": {"matrix": {"os": ["ubuntu-latest", "windows-latest"]}},
                "steps": [
                    {
                        "run": "uv run --locked python -m pytest -q skills/engineering/gdd/scripts/tests/test_gdd.py"
                    },
                ],
            },
        }

        # Restated inline check step inside `test` must fail.
        restated = {
            "jobs": {
                "test": {
                    "steps": [
                        {"run": gate_cmd},
                        {"run": "python .harness/checks/check_frontmatter.py"},
                    ]
                },
                **base_jobs,
            }
        }
        self.assertTrue(
            any(
                "non-gate command" in p for p in _validate_ci_workflow(restated, groups)
            )
        )

        # Disabled step (`if: false` and `if: ${{ false }}`) must fail.
        for bad_if in (False, "false", "${{ false }}"):
            disabled_step = {
                "jobs": {
                    "test": {"steps": [{"if": bad_if, "run": gate_cmd}]},
                    **base_jobs,
                }
            }
            problems = _validate_ci_workflow(disabled_step, groups)
            self.assertTrue(any("conditional if" in p for p in problems), problems)

        # Disabled job must fail.
        for bad_if in (False, "false", "${{ false }}"):
            disabled_job = {
                "jobs": {
                    "test": {"if": bad_if, "steps": [{"run": gate_cmd}]},
                    **base_jobs,
                }
            }
            problems = _validate_ci_workflow(disabled_job, groups)
            self.assertTrue(any("disabled via if" in p for p in problems), problems)
            self.assertTrue(any("missing from CI" in p for p in problems), problems)

        # Job-level and step-level continue-on-error must fail.
        job_coe = {
            "jobs": {
                "test": {"continue-on-error": True, "steps": [{"run": gate_cmd}]},
                **base_jobs,
            }
        }
        self.assertTrue(
            any(
                "continue-on-error" in p for p in _validate_ci_workflow(job_coe, groups)
            )
        )

        step_coe = {
            "jobs": {
                "test": {
                    "steps": [{"continue-on-error": "true", "run": gate_cmd}],
                },
                **base_jobs,
            }
        }
        self.assertTrue(
            any(
                "continue-on-error" in p
                for p in _validate_ci_workflow(step_coe, groups)
            )
        )

        # Partial group coverage (only `--group core`, missing `evals`) must fail.
        partial_only = {
            "jobs": {
                "test": {"steps": [{"run": f"{gate_cmd} --group core"}]},
                **base_jobs,
            }
        }
        self.assertTrue(
            any(
                "missing from CI" in p
                for p in _validate_ci_workflow(partial_only, groups)
            )
        )

        # Explicit split (`--group core` + `--group evals`) must pass.
        explicit_split = {
            "jobs": {
                "test": {
                    "steps": [
                        {"run": f"{gate_cmd} --group core"},
                        {"run": f"{gate_cmd} --group evals"},
                    ]
                },
                **base_jobs,
            }
        }
        self.assertEqual(_validate_ci_workflow(explicit_split, groups), [])


if __name__ == "__main__":
    unittest.main()
