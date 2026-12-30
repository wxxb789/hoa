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
from hoa_cli.harness import git_evidence  # noqa: E402
from lib import proc as harness_proc  # noqa: E402
from lib.result import CheckContext  # noqa: E402


def optional(_ctx: CheckContext) -> bool:
    return False


def _capture_main(
    argv: list[str],
    *,
    checks: tuple[check_runner.CheckSpec, ...] | None = None,
    root: Path = REPO_ROOT,
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    # With the default cache directory, `main` would start a fast session on the real repository
    # (hashing the whole tree) from inside the suite; these cases are about the runner, not the gate.
    with (
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
        mock.patch.dict(os.environ, {"HOA_CHECK_CACHE_DIR": ""}),
    ):
        if checks is None:
            rc = check_runner.main(argv, root=root)
        else:
            rc = check_runner.main(argv, checks=checks, root=root)
    return rc, stdout.getvalue(), stderr.getvalue()


def _seed_index_blob(root: Path, path: bytes, contents: bytes, *, stage: int) -> None:
    subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
    (object_id,) = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        cwd=root,
        input=contents,
        capture_output=True,
        check=True,
    ).stdout.splitlines()
    subprocess.run(
        ["git", "update-index", "-z", "--index-info"],
        cwd=root,
        input=b"100644 %s %d\t%s\0" % (object_id, stage, path),
        check=True,
    )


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
            ],
        )
        ids = [entry["id"] for entry in payload["checks"]]
        self.assertIn("eol", ids)
        self.assertIn("vendor-shared", ids)
        self.assertIn("trigger-evals", ids)
        self.assertNotIn("gdd-runner-pytest", ids)
        self.assertNotIn("gdd-observer-test", ids)
        self.assertNotIn("cli-harness-pytest", ids)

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
            env={**os.environ, "HOA_CHECK_CACHE_DIR": ""},  # as in `_capture_main`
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
                # On Windows without symlink privileges, verify resolve_executable
                # directly does not dereference an absolute path via realpath.
                with mock.patch.object(os.path, "realpath") as realpath_mock:
                    resolved = harness_proc.resolve_executable(sys.executable)
                self.assertEqual(resolved, sys.executable)
                realpath_mock.assert_not_called()
                return

            self.assertEqual(
                harness_proc.resolve_executable(str(link_path)), str(link_path)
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
                required_when=optional,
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
            required_when=rev_spec.required_when,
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

    def test_required_skip_rewrites_to_fail_before_counts(self) -> None:
        specs = (
            check_runner.CheckSpec(
                "req-skip",
                "Required skipped check",
                "core",
                lambda _r: check_runner.CheckResult("SKIP", "missing binary"),
            ),
        )
        rc, out, _ = _capture_main(["--json"], checks=specs)
        self.assertEqual(rc, 1)
        data = json.loads(out)
        self.assertFalse(data["ok"])
        self.assertEqual(data["partial"], [])
        self.assertEqual(data["checks"][0]["status"], "FAIL")
        self.assertIn("required check returned SKIP", data["checks"][0]["detail"])

        rc_h, human, _ = _capture_main([], checks=specs)
        self.assertEqual(rc_h, 1)
        self.assertIn("0 passed, 1 failed, 0 skipped", human)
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

    def test_all_optional_skipped_fails_empty_instrument(self) -> None:
        specs = (
            check_runner.CheckSpec(
                "opt-a",
                "Optional skip",
                "core",
                lambda _r: check_runner.CheckResult("SKIP", "missing tool"),
                required_when=optional,
            ),
            check_runner.CheckSpec(
                "opt-b",
                "Optional skip on another platform",
                "core",
                lambda _r: check_runner.CheckResult("SKIP", "wrong OS"),
                required_when=optional,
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
        oid = b"1" * 40
        for output in (
            b"\0".join((b"100644", oid, b"0", b"valid.txt", b"lf", b"partial")),
            b"\0".join((b"100644", oid, b"0", b"file.txt", b"unknown", b"")),
            b"\0".join((b"100644", oid, b"0", b"file.txt", b"", b"")),
            b"\0".join((b"100644", oid, b"0", b"", b"lf", b"")),
            b"\0".join((b"invalid-mode", oid, b"0", b"file.txt", b"lf", b"")),
            b"\0".join((b"120000", oid, b"0", b"symlink", b"lf", b"")),
            b"\0".join((b"100644", oid, b"unknown-stage", b"file.txt", b"lf", b"")),
            b"\0".join((b"100644", b"invalid-oid", b"0", b"file.txt", b"lf", b"")),
        ):
            with (
                self.subTest(output=output),
                mock.patch.object(
                    git_evidence.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess([], 0, output),
                ),
            ):
                result = check_runner._check_eol(REPO_ROOT)
                self.assertEqual(result.status, "FAIL")
                self.assertIn("evidence is invalid", result.detail)

    def test_eol_check_fails_when_git_cannot_produce_index_evidence(self) -> None:
        for outcome, setup_error in (
            (subprocess.CompletedProcess([], 129, b"", b"private marker"), False),
            (FileNotFoundError("private marker"), True),
        ):
            with (
                self.subTest(outcome=outcome),
                mock.patch.object(
                    git_evidence.subprocess, "run", side_effect=[outcome]
                ),
            ):
                result = check_runner._check_eol(REPO_ROOT)
                self.assertEqual(result.status, "FAIL")
                self.assertEqual(result.setup_error, setup_error)
                self.assertNotIn("private marker", result.detail)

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
            _seed_index_blob(root, b"conflict.txt", b"unmerged\r\n", stage=3)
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
            path = b"bad-\xff\r.txt"
            _seed_index_blob(root, path, b"index\r\n", stage=0)
            result = check_runner._check_eol(root)
            self.assertEqual(result.status, "FAIL")
            self.assertEqual(
                result.lines, (f"{os.fsdecode(path)!r}:1: tracked with i/crlf",)
            )

    def test_eol_check_fails_closed_on_zero_tracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
            result = check_runner._check_eol(root)
        self.assertEqual(result.status, "FAIL")
        self.assertIn("0 tracked files", result.detail)

    def test_lockfile_gate_refuses_non_public_registry_and_passes_clean_manifest(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "package-lock.json"
            source.write_text('{"packages":{}}', encoding="utf-8")
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
            subprocess.run(["git", "add", "--", source.name], cwd=root, check=True)
            [spec] = [
                spec for spec in check_runner.DEFAULT_CHECKS if spec.id == "lockfiles"
            ]
            args = ["--group", "core", "--json"]
            clean_rc, _, _ = _capture_main(args, root=root, checks=(spec,))
            self.assertEqual(clean_rc, 0)
            source.write_text(
                json.dumps(
                    {
                        "packages": {
                            "node_modules/foo": {
                                "resolved": "https://mirror.example.invalid/foo.tgz"
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            rc, stdout, _ = _capture_main(args, root=root, checks=(spec,))
        self.assertEqual(rc, 1)
        [result] = json.loads(stdout)["checks"]
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("non-public-registry", result["lines"][0])

    def test_check_context_caches_tracked_files_and_frontmatter(self) -> None:
        ctx = CheckContext(REPO_ROOT)
        tracked = ctx.tracked_files()
        self.assertIs(tracked, ctx.tracked_files())
        self.assertGreater(len(tracked), 0)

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

    def test_secrets_check_required_only_under_ci(self) -> None:
        sec_spec = next(c for c in check_runner.DEFAULT_CHECKS if c.id == "secrets")
        clean_env = {k: v for k, v in os.environ.items() if k != "CI"}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            _, local, _ = _capture_main(["--list"], checks=(sec_spec,))
            _, forced, _ = _capture_main(["--list", "--ci"], checks=(sec_spec,))
        with mock.patch.dict(os.environ, {"CI": "true"}):
            _, ci_env, _ = _capture_main(["--list"], checks=(sec_spec,))
        self.assertIn("secrets\tcore\toptional\t", local)
        self.assertIn("secrets\tcore\trequired\t", forced)
        self.assertIn("secrets\tcore\trequired\t", ci_env)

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
