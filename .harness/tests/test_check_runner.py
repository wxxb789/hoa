from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import check as check_runner  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
from checks import check_secrets  # noqa: E402
from lib import proc as harness_proc  # noqa: E402
from lib.result import CheckContext  # noqa: E402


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
        self.assertEqual(
            payload["groups"],
            [
                "core",
                "evals",
                "gdd-runner",
                "gdd-observer",
                "cli-harness",
                "dsv41f-enhance",
            ],
        )
        ids = [entry["id"] for entry in payload["checks"]]
        self.assertIn("eol", ids)
        self.assertIn("vendor-shared", ids)
        self.assertIn("trigger-evals", ids)
        self.assertNotIn("gdd-runner-pytest", ids)
        self.assertNotIn("gdd-observer-test", ids)
        self.assertNotIn("cli-harness-pytest", ids)
        self.assertNotIn("dsv41f-enhance-js", ids)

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

        def boom(_ctx: CheckContext) -> check_runner.CheckResult:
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
            self.assertEqual(
                set(entry.keys()),
                {"id", "status", "detail", "ms", "lines", "setup_error"},
            )
            self.assertIsInstance(entry["ms"], int)
            self.assertIsInstance(entry["lines"], list)
            self.assertIsInstance(entry["setup_error"], bool)
        self.assertFalse(data["setup_error"])

        rc_human, human, _ = _capture_main([], checks=specs)
        self.assertEqual(rc_human, 0)
        self.assertIn("GATE: PASS (partial: opt-skip)", human)
        self.assertIn("Timing (slowest first):", human)

    def test_skill_revisions_list_and_verdict_share_event_requiredness(self) -> None:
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
            rc_l, out_l, _ = _capture_main(["--list"], checks=(ok_spec, rev_spec))
            self.assertEqual(rc_l, 0)
            self.assertIn("skill-revisions\tcore\toptional\t", out_l)

            rc_lj, out_lj, _ = _capture_main(
                ["--list", "--json"], checks=(ok_spec, rev_spec)
            )
            self.assertEqual(rc_lj, 0)
            self.assertFalse(json.loads(out_lj)["checks"][1]["required"])

            rc, out, _ = _capture_main(["--json"], checks=(ok_spec, rev_spec))
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["partial"], ["skill-revisions"])
        self.assertEqual(data["checks"][1]["status"], "SKIP")

        # On a pull_request event, --list reports required and a SKIP rewrites to FAIL.
        forced_skip = check_runner.CheckSpec(
            "skill-revisions",
            rev_spec.title,
            "core",
            lambda _r: check_runner.CheckResult("SKIP", "unexpected skip"),
            required=rev_spec.required,
        )
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request"}):
            rc_pl, out_pl, _ = _capture_main(["--list"], checks=(ok_spec, rev_spec))
            self.assertEqual(rc_pl, 0)
            self.assertIn("skill-revisions\tcore\trequired\t", out_pl)

            rc_plj, out_plj, _ = _capture_main(
                ["--list", "--json"], checks=(ok_spec, rev_spec)
            )
            self.assertEqual(rc_plj, 0)
            self.assertTrue(json.loads(out_plj)["checks"][1]["required"])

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
        def failing_fixture(ctx: CheckContext) -> check_runner.CheckResult:
            outcome = check_runner._run_cmd(
                [
                    sys.executable,
                    "-c",
                    "import sys; print('\\n'.join(f'err-{i}' for i in range(40))); sys.exit(1)",
                ],
                cwd=ctx.root,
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
        def timed_out_unreadable(ctx: CheckContext) -> check_runner.CheckResult:
            with mock.patch.object(
                harness_proc,
                "_read_temp_output",
                side_effect=OSError("temp capture unreadable"),
            ):
                outcome = check_runner._run_cmd(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    cwd=ctx.root,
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
            mock.patch.object(harness_proc.subprocess, "Popen", return_value=fake_proc),
            mock.patch.object(harness_proc, "terminate_process_tree") as kill_tree,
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
            harness_proc,
            "_read_temp_output",
            side_effect=OSError("capture file unreadable"),
        ):
            outcome = check_runner._run_cmd([sys.executable, "-V"], cwd=REPO_ROOT)
        self.assertTrue(outcome.setup_error)
        self.assertIsNone(outcome.returncode)
        self.assertIn("failed to read captured output", outcome.stderr)

    def test_windows_batch_shim_is_refused_with_setup_error(self) -> None:
        with (
            mock.patch.object(harness_proc.sys, "platform", "win32"),
            mock.patch.object(
                harness_proc,
                "resolve_executable",
                return_value=r"C:\Program Files\Tool\shim.cmd",
            ),
        ):
            outcome = check_runner._run_cmd(["shim", "--version"], cwd=REPO_ROOT)
        self.assertTrue(outcome.setup_error)
        self.assertIsNone(outcome.returncode)
        self.assertIn("refusing Windows batch shim", outcome.stderr)

    def test_eol_check_uses_git_index_not_worktree_or_path_spelling(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args: str) -> None:
                subprocess.run(
                    ["git", *args], cwd=root, check=True, capture_output=True
                )

            git("init", "--quiet")
            (root / ".gitattributes").write_bytes(b"* -text\n")
            (root / "mentions i-crlf.txt").write_bytes(b"i/crlf\ni/mixed\n")
            (root / "binary.dat").write_bytes(b"\0\r\n")
            (root / "empty.txt").touch()
            git("add", "--", ".")
            git("update-index", "--chmod=+x", "mentions i-crlf.txt")
            (root / "mentions i-crlf.txt").write_bytes(b"worktree only\r\n")
            self.assertEqual(check_runner._check_eol(root).status, "PASS")

            (root / "crlf.txt").write_bytes(b"index\r\n")
            (root / "mixed.txt").write_bytes(b"index\r\nand\n")
            git("add", "--", "crlf.txt", "mixed.txt")
            (root / "crlf.txt").write_bytes(b"clean worktree\n")
            result = check_runner._check_eol(root)
            self.assertEqual(result.status, "FAIL")
            self.assertEqual(
                result.lines,
                (
                    "crlf.txt:1: tracked with i/crlf",
                    "mixed.txt:1: tracked with i/mixed",
                ),
            )

    def test_eol_check_fails_closed_on_malformed_index_records(self) -> None:
        for fields in (
            ("100644", "0", "lf", "valid.txt", "partial"),
            ("100644", "0", "unknown", "file.txt", ""),
            ("100644", "0", "", "file.txt", ""),
            ("100644", "0", "lf", "", ""),
            ("invalid-mode", "0", "lf", "file.txt", ""),
            ("120000", "0", "lf", "symlink", ""),
            ("100644", "unknown-stage", "lf", "file.txt", ""),
        ):
            output = "\0".join(fields)
            with (
                self.subTest(output=output),
                mock.patch.object(
                    check_runner,
                    "_run_cmd",
                    return_value=check_runner.CmdOutcome(0, output, ""),
                ),
            ):
                result = check_runner._check_eol(REPO_ROOT)
                self.assertEqual(result.status, "FAIL")
                self.assertIn("evidence is invalid", result.detail)

    def test_eol_check_fails_when_git_cannot_produce_index_evidence(self) -> None:
        for outcome in (
            check_runner.CmdOutcome(129, "", "Git exited before emitting evidence"),
            check_runner.CmdOutcome(None, "", "capture unavailable", setup_error=True),
        ):
            with (
                self.subTest(outcome=outcome),
                mock.patch.object(check_runner, "_run_cmd", return_value=outcome),
            ):
                result = check_runner._check_eol(REPO_ROOT)
            self.assertEqual(result.status, "FAIL")
            self.assertEqual(result.setup_error, outcome.setup_error)

    def test_structured_stdout_is_reversible_and_cannot_be_truncated(
        self,
    ) -> None:
        command = [
            sys.executable,
            "-c",
            r"import sys; sys.stdout.buffer.write(b'a\x00b\r\n\xff')",
        ]
        result = harness_proc.run_cmd(command, REPO_ROOT, structured_stdout=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            result.stdout.encode("utf-8", "surrogateescape"), b"a\0b\r\n\xff"
        )
        with mock.patch.object(harness_proc, "MAX_CAPTURE_BYTES", 4):
            result = harness_proc.run_cmd(command, REPO_ROOT, structured_stdout=True)
        self.assertTrue(result.setup_error)
        self.assertIn("structured stdout exceeds 4 bytes", result.stderr)

    def test_eol_check_rejects_unmerged_git_index_entries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
            blob = subprocess.run(
                ["git", "hash-object", "-w", "--stdin"],
                cwd=root,
                input=b"unmerged\r\n",
                capture_output=True,
                check=True,
            ).stdout.strip()
            subprocess.run(
                ["git", "update-index", "--index-info"],
                cwd=root,
                input=b"100644 " + blob + b" 3\tconflict.txt\n",
                check=True,
            )
            result = check_runner._check_eol(root)
            self.assertEqual(result.status, "FAIL")
            self.assertIn(
                "'conflict.txt': unmerged Git index entry (stage 3)", result.detail
            )

    @unittest.skipIf(
        os.name == "nt", "Git on Windows does not use raw POSIX path bytes"
    )
    def test_eol_check_reports_index_path_with_non_utf8_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            filename = os.fsdecode(b"bad-\xff\r.txt")
            (root / filename).write_bytes(b"index\r\n")
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
            subprocess.run(
                ["git", "-c", "core.autocrlf=false", "add", "--", filename],
                cwd=root,
                check=True,
            )
            result = check_runner._check_eol(root)
            self.assertEqual(result.status, "FAIL")
            self.assertEqual(result.lines, (f"{filename!r}:1: tracked with i/crlf",))

    def test_eol_check_fails_closed_on_zero_tracked_files(self) -> None:
        empty_outcome = check_runner.CmdOutcome(0, "", "")
        with mock.patch.object(check_runner, "_run_cmd", return_value=empty_outcome):
            result = check_runner._check_eol(REPO_ROOT)
        self.assertEqual(result.status, "FAIL")
        self.assertIn("0 tracked files", result.detail)

    def test_check_context_caches_tracked_files_and_frontmatter(self) -> None:
        ctx = CheckContext(REPO_ROOT)
        with mock.patch("lib.result.run_cmd", wraps=check_runner._run_cmd) as spy:
            first = ctx.tracked_files()
            second = ctx.tracked_files()
        self.assertIs(first, second)
        self.assertGreater(len(first), 0)
        self.assertEqual(spy.call_count, 1)

        skills_a = ctx.skill_dirs()
        skills_b = ctx.skill_dirs()
        self.assertIs(skills_a, skills_b)
        self.assertGreater(len(skills_a), 0)

        fm_a = ctx.parsed_frontmatter()
        fm_b = ctx.parsed_frontmatter()
        self.assertIs(fm_a, fm_b)
        self.assertGreater(len(fm_a), 0)

    def test_secrets_check_missing_config_fails_closed_setup_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-no-gitleaks-cfg-") as tmp:
            result = check_secrets.run(CheckContext(Path(tmp), ci=False))
        self.assertEqual(result.status, "FAIL")
        self.assertTrue(result.setup_error)
        self.assertIn("missing committed gitleaks config", result.detail)

    def test_secrets_check_missing_binary_skips_locally_and_fails_in_ci(self) -> None:
        with mock.patch.object(check_secrets, "resolve_executable", return_value=None):
            local_res = check_secrets.run(CheckContext(REPO_ROOT, ci=False))
            ci_res = check_secrets.run(CheckContext(REPO_ROOT, ci=True))
        self.assertEqual(local_res.status, "SKIP")
        self.assertIn("gitleaks not found", local_res.detail)
        self.assertEqual(ci_res.status, "FAIL")
        self.assertIn("CI=true", ci_res.detail)

    def test_secrets_check_required_only_under_ci_env(self) -> None:
        sec_spec = next(c for c in check_runner.DEFAULT_CHECKS if c.id == "secrets")
        clean_env = {k: v for k, v in os.environ.items() if k != "CI"}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            self.assertFalse(check_runner._is_required(sec_spec))
        with mock.patch.dict(os.environ, {"CI": "true"}):
            self.assertTrue(check_runner._is_required(sec_spec))

    def test_dsv41f_enhance_js_fails_in_ci_when_bun_or_tsc_missing(self) -> None:
        with (
            mock.patch.object(
                check_runner,
                "_resolve_executable",
                side_effect=lambda name: "/usr/bin/node" if name == "node" else None,
            ),
            mock.patch.object(Path, "is_file", return_value=False),
        ):
            ci_res = check_runner._check_dsv41f_enhance_js(
                CheckContext(REPO_ROOT, ci=True)
            )
        self.assertEqual(ci_res.status, "FAIL")
        self.assertTrue(ci_res.setup_error)
        self.assertIn("bun", ci_res.detail)
        self.assertIn("tsc", ci_res.detail)

        # Missing only tsc under CI must still fail closed.
        with (
            mock.patch.object(
                check_runner,
                "_resolve_executable",
                side_effect=lambda name: (
                    f"/usr/bin/{name}" if name in ("node", "bun") else None
                ),
            ),
            mock.patch.object(Path, "is_file", return_value=False),
        ):
            ci_missing_tsc = check_runner._check_dsv41f_enhance_js(
                CheckContext(REPO_ROOT, ci=True)
            )
        self.assertEqual(ci_missing_tsc.status, "FAIL")
        self.assertTrue(ci_missing_tsc.setup_error)
        self.assertIn("tsc", ci_missing_tsc.detail)

        # Locally (ci=False), running with node alone passes when bun/tsc are absent.
        ok_outcome = check_runner.CmdOutcome(0, "ok", "")
        with (
            mock.patch.object(
                check_runner,
                "_resolve_executable",
                side_effect=lambda name: "/usr/bin/node" if name == "node" else None,
            ),
            mock.patch.object(Path, "is_file", return_value=False),
            mock.patch.object(check_runner, "_run_cmd", return_value=ok_outcome),
        ):
            local_res = check_runner._check_dsv41f_enhance_js(
                CheckContext(REPO_ROOT, ci=False)
            )
        self.assertEqual(local_res.status, "PASS")
        self.assertIn("(node)", local_res.detail)

    def test_unexpected_exception_and_failure_lines_surfaced_in_json(self) -> None:
        def boom(_ctx: CheckContext) -> check_runner.CheckResult:
            raise ValueError("corrupt state")

        specs = (
            check_runner.CheckSpec("boom", "Boom", "core", boom),
            check_runner.CheckSpec(
                "with-lines",
                "With lines",
                "core",
                lambda _c: check_runner.CheckResult(
                    "FAIL", "2 errors", ("line a", "line b")
                ),
            ),
        )
        rc, out, _ = _capture_main(["--json"], checks=specs)
        self.assertEqual(rc, 2)
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertTrue(data["setup_error"])
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertTrue(data["checks"][0]["setup_error"])
        self.assertIn("ValueError", data["checks"][0]["detail"])
        self.assertEqual(data["checks"][1]["lines"], ["line a", "line b"])
        self.assertFalse(data["checks"][1]["setup_error"])


if __name__ == "__main__":
    unittest.main()
