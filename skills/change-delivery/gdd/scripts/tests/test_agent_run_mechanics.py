"""Mechanics, smoke, and interpreter tests for agent_run.py."""
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_run
import gdd_process
from gdd_test_support import check_processes, finalized, own_identity, route_fixture
from runner_cases import IS_WINDOWS, RESULT_SCHEMA, RUNNER, STAGE_RESULT, STUB, RunnerCase, write
from test_agent_run import different_identity


class RunnerMechanicsTests(unittest.TestCase):
    def test_stub_identity_matches_runner(self):
        stub_identity = own_identity()
        self.assertTrue(stub_identity)
        self.assertEqual(stub_identity, agent_run.identity(os.getpid()))

    def test_child_env_drops_the_uv_script_venv_only(self):
        with tempfile.TemporaryDirectory() as venv:
            bindir = os.path.join(venv, "Scripts" if IS_WINDOWS else "bin")
            caller = os.pathsep.join([bindir, "/usr/bin"])
            uv = {"VIRTUAL_ENV": venv, "UV_RUN_RECURSION_DEPTH": "1", "PATH": caller, "KEEP": "1",
                  "DROP": "1"}
            with mock.patch.dict(os.environ, uv, clear=True), mock.patch.object(sys, "prefix", venv):
                env = agent_run.child_env({"DROP"})
            self.assertEqual(env, {"PATH": "/usr/bin", "KEEP": "1"})
            # A venv the caller activated (not uv run's) is theirs: keep it.
            own = {"VIRTUAL_ENV": venv, "PATH": caller}
            with mock.patch.dict(os.environ, own, clear=True), mock.patch.object(sys, "prefix", venv):
                self.assertEqual(agent_run.child_env(set()), own)

    def test_each_host_reports_the_model_and_provider_that_answered(self) -> None:
        events = {
            "claude": {"type": "system", "subtype": "init", "session_id": "s1"},
            "codex": {"type": "thread.started", "thread_id": "t1"},
            "copilot": {"type": "session.start", "data": {"sessionId": "c1", "model": "m1", "provider": "p1"}},
            "dsh": {"type": "session", "sessionId": "d1"},
            "opencode": {"type": "step_finish", "part": {"reason": "stop", "modelID": "m1", "providerID": "p1"}},
        }
        for route, event in events.items():
            with self.subTest(route=route):
                if route in ("claude", "codex", "dsh"):
                    event = {**event, "model": "m1", "provider": "p1"}
                acc = agent_run.new_acc()
                agent_run.load_route(route).fold(acc, event)
                self.assertEqual((acc["observed_model"], acc["observed_provider"]), ("m1", "p1"))
        # The run keeps the requested model beside the observed one and marks what the Host reported.
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            agent_run.write_json(run / "state.json", {"state": "running", "model": "requested"})
            acc = agent_run.new_acc()
            acc["observed_model"], acc["observed_provider"] = "m1", "p1"
            final = agent_run.finalize(run, 0, acc)
            self.assertEqual(
                {key: final[key] for key in ("model", "observed_model", "model_observed", "provider_observed")},
                {"model": "requested", "observed_model": "m1", "model_observed": True, "provider_observed": True},
            )

    def test_finalize_keeps_first_terminal_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            agent_run.write_json(run / "state.json", {"state": "running"})
            first = agent_run.finalize(run, 0)
            self.assertEqual((first["state"], first["exit"]), ("done", 0))
            self.assertEqual(agent_run.finalize(run, 2), first)
            self.assertEqual(agent_run.read_state(run), first)
            self.assertEqual((run / "exit.code").read_text(encoding="utf-8").strip(), "0")
            self.assertTrue(finalized(run, first))

    def test_terminate_stops_when_pid_is_reused_after_first_signal(self):
        pid = 12345
        recorded = current = "win:1" if IS_WINDOWS else "linux:1"

        def replaced(*args, **kwargs):
            nonlocal current
            current = different_identity(recorded)

        signal_target, method = (gdd_process, "run") if IS_WINDOWS else (os, "killpg")
        with mock.patch.object(agent_run, "identity", side_effect=lambda _: current), \
                mock.patch.object(agent_run, "pid_alive", return_value=True), \
                mock.patch.object(signal_target, method, side_effect=replaced) as send:
            self.assertTrue(agent_run.terminate(pid, recorded=recorded))
        send.assert_called_once()

    def test_detach_modes(self):
        for platform, available, response, expected in (
            ("linux", True, "running", "systemd"), ("linux", True, "degraded", "systemd"),
            ("linux", True, "offline", "setsid"), ("linux", False, "", "setsid"),
            ("darwin", True, "", "launchd"), ("darwin", False, "", "launchd"),
            ("freebsd14", True, "", "setsid"), ("win32", True, "", "windows"),
        ):
            with self.subTest(platform=platform, available=available, response=response), \
                    mock.patch.object(agent_run.sys, "platform", platform), \
                    mock.patch.object(agent_run, "IS_WINDOWS", platform == "win32"), \
                    mock.patch.object(agent_run.shutil, "which", side_effect=lambda name: name if available else None), \
                    mock.patch.object(agent_run.subprocess, "run",
                                      return_value=subprocess.CompletedProcess([], int(response != "running"), response)) as probe:
                plain = "windows" if platform == "win32" else "setsid"
                self.assertEqual(agent_run.select_detach(plain), (plain, None))
                probe.assert_not_called()
                tool = {"systemd": "systemd-run", "launchd": "launchctl"}.get(expected) if available else None
                self.assertEqual(agent_run.select_detach("auto"), (expected, tool))
                if expected == "systemd":
                    self.assertEqual(agent_run.select_detach("systemd"), ("systemd", "systemd-run"))
                else:
                    with self.assertRaises(ValueError):
                        agent_run.select_detach("systemd")
        with mock.patch.object(agent_run.sys, "platform", "linux"), \
                mock.patch.object(agent_run, "IS_WINDOWS", False), \
                mock.patch.object(agent_run.shutil, "which", side_effect=lambda name: name), \
                mock.patch.object(agent_run.subprocess, "run",
                                  side_effect=subprocess.TimeoutExpired("systemctl", 1)) as probe:
            self.assertEqual(agent_run.select_detach("auto"), ("setsid", None))
            self.assertEqual(probe.call_args.kwargs["timeout"], 1)

    def test_windows_detach_retries_without_breakaway_on_access_denied(self):
        error = PermissionError("job denies breakaway")
        error.winerror = 5
        process = mock.Mock(pid=1234)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gdd_process, "IS_WINDOWS", True), \
                mock.patch.object(subprocess, "Popen", side_effect=[error, process]) as spawn:
            self.assertEqual(agent_run.spawn_detached(["python", "runner.py"], tmp, tmp, {},
                                                       {"name": "demo"}, "windows"), (1234, 0x08000200))
            self.assertEqual([call.kwargs["creationflags"] for call in spawn.call_args_list],
                             [0x09000200, 0x08000200])

    def test_systemd_argv_and_private_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            state = {"name": "demo.slug"}

            def submit(argv, **kwargs):
                self.assertRegex(state["unit"], r"^gdd-demo\.slug-[0-9a-f]{12}$")
                self.assertNotEqual(state["unit"], agent_run.unit_name(state["name"]))
                self.assertEqual(argv, [
                    "systemd-run", "--user", "--collect", "--unit", state["unit"], "--service-type=exec",
                    "--no-ask-password", "--working-directory=/work/with spaces", "--property=UMask=0027",
                    f"--property=StandardOutput=append:{run / 'runner.log'}", "--property=StandardError=inherit",
                    "--", "/python", "-B", "/runner.py", "_run", "--run-dir", "/runs/$$literal", "--restore-env",
                ])
                with mock.patch.dict(os.environ, {"MANAGER_ONLY": "unused"}, clear=True):
                    agent_run.restore_detached_env(run)
                    self.assertEqual(dict(os.environ), {"SECRET": "value with \n and $"})
                return subprocess.CompletedProcess(argv, 0, "", "")

            with mock.patch.object(agent_run, "supervisor_call", side_effect=submit), \
                    mock.patch.object(os, "umask", return_value=0o027) as umask:
                agent_run.spawn_detached(["/python", "-B", "/runner.py", "_run", "--run-dir", "/runs/$literal"],
                                         run, "/work/with spaces", {"SECRET": "value with \n and $"},
                                         state, "systemd", "systemd-run")
            self.assertEqual(umask.call_args_list, [mock.call(0o777), mock.call(0o027)])
            self.assertFalse((run / ".runner-env").exists())

    def test_progress_tick_waits_out_windows_reader_before_replacing(self):
        error = PermissionError("locked by a reader")
        error.winerror = 5
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            replace = os.replace
            waited = 0.0

            def sleep(seconds):
                nonlocal waited
                waited += seconds

            def replace_when_released(source, dest):
                if waited < 0.5:
                    raise error
                return replace(source, dest)

            with mock.patch.object(os, "replace", side_effect=replace_when_released) as attempt, \
                    mock.patch.object(agent_run.time, "sleep", side_effect=sleep):
                agent_run.write_json(path, {"turns": 2}, progress_tick=True)
            self.assertGreater(attempt.call_count, 3)
            self.assertGreaterEqual(waited, 0.5)
            self.assertLessEqual(waited, 1.0)
            self.assertEqual(agent_run.read_state(tmp), {"turns": 2})

    def test_winerror_5_falls_back_to_in_place_write(self):
        error = PermissionError("locked by a reader")
        error.winerror = 5
        stderr = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            original = {"state": "running"}
            agent_run.write_json(path, original)
            with mock.patch.object(agent_run.os, "replace", side_effect=error) as replace, \
                    mock.patch.object(agent_run.time, "sleep"), contextlib.redirect_stderr(stderr):
                agent_run.write_json(path, {"state": "done"})
            self.assertEqual(replace.call_count, 40)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"state": "done"})
            self.assertEqual(list(Path(tmp).iterdir()), [path])
            self.assertEqual(len(stderr.getvalue().splitlines()), 1)

    def test_runner_retries_progress_when_replace_and_in_place_write_fail(self):
        fixture = route_fixture("omp")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            agent_run.write_json(path / "state.json", {"name": "progress", "spawn": {}})
            agent_run.write_json(path / "run.json", {
                "agent": "omp", "argv": [sys.executable, STUB], "cwd": tmp, "prompt": "argv",
            })
            (path / "prompt.md").write_text("finish", encoding="utf-8")
            writes, real_replace, real_write = [], os.replace, agent_run.write_text
            error = PermissionError("locked by a reader")
            error.winerror = 5

            def replace(source, target):
                if writes == [False] and str(target) == str(path / "state.json"):
                    raise error
                return real_replace(source, target)

            def write_text(target, data):
                if str(target) == str(path / "state.json") and writes == [False]:
                    writes.append(True)
                    raise error
                if str(target).endswith(".tmp") and '"turns":' in data and '"ended":' not in data:
                    writes.append(False)
                    if writes == [False, True, False]:
                        (path / "release").touch()
                return real_write(target, data)

            stderr = io.StringIO()
            with mock.patch.object(os, "replace", side_effect=replace), \
                    mock.patch.object(agent_run, "write_text", side_effect=write_text), \
                    mock.patch.object(agent_run, "PROGRESS_SECONDS", 0.05), \
                    mock.patch.dict(os.environ, {"STUB_FIXTURE": fixture,
                                                 "STUB_PROGRESS_RELEASE": str(path / "release")}), \
                    contextlib.redirect_stderr(stderr):
                handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM,
                            getattr(signal, "SIGBREAK" if IS_WINDOWS else "SIGHUP"))}
                try:
                    self.assertEqual(agent_run.main(["_run", "--run-dir", tmp]), 0)
                finally:
                    for sig, handler in handlers.items():
                        signal.signal(sig, handler)
                    state = agent_run.read_state(tmp)
                    if pid := state.get("agent_pid"):
                        check_processes({(pid, state.get("agent_pid_identity")): (path, False)}, 0)
            self.assertEqual(writes[:3], [False, True, False])
            self.assertEqual(len(stderr.getvalue().splitlines()), 1)
            self.assertEqual(agent_run.read_state(tmp)["state"], "done")


    def test_lint_prompt_paths_warns_only_for_missing_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / "present.txt"
            existing.write_text("ok\n", encoding="utf-8")
            missing = Path(tmp) / "does-not-exist.txt"
            prompt = (
                f"Read {existing} and create {missing}.\n"
                f"Also check /tmp/definitely-missing-hoa-test-path and /workspace/nonexistent/file.py.\n"
                f"Ignore https://example.com/home/foo, /single, and relative/path.py.\n"
            ).encode("utf-8")
            found = agent_run.lint_prompt_paths(prompt)
            self.assertNotIn(str(existing), found)
            self.assertIn(str(missing), found)
            self.assertIn("/tmp/definitely-missing-hoa-test-path", found)
            self.assertIn("/workspace/nonexistent/file.py", found)
            self.assertNotIn("/single", found)

    def test_fold_message_events_records_observed_model_receipt(self):
        acc = agent_run.new_acc()
        agent_run.fold_message_events(acc, {"type": "model_change", "provider": "p-init", "modelId": "m-init"})
        self.assertEqual((acc["observed_provider"], acc["observed_model"]), ("p-init", "m-init"))
        agent_run.fold_message_events(acc, {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "provider": "p-live",
                "model": "m-live",
                "api": "openai-completions",
                "stopReason": "stop",
                "content": [{"type": "text", "text": "done"}],
            },
        })
        prog = agent_run.progress(acc)
        self.assertEqual((prog["observed_provider"], prog["observed_model"], prog["observed_api"]),
                         ("p-live", "m-live", "openai-completions"))

@unittest.skipUnless(os.environ.get("GDD_SMOKE_AGENTS"), "set GDD_SMOKE_AGENTS=omp,... to run real CLIs")
class SmokeTests(RunnerCase):
    def test_real_agents(self):
        """A new session, then a resume of it, per agent; each must end done with a valid stage result."""
        gdd_process.run(["git", "init", "-q", self.work], check=True)  # codex refuses a non-repo cwd
        write(self.prompt, f"Change nothing. Reply with one line saying done, then exactly this block:\n"
                           f"```json\n{json.dumps(STAGE_RESULT)}\n```\n")
        for agent in os.environ["GDD_SMOKE_AGENTS"].split(","):
            env, resume = {f"{agent.upper()}_BIN": os.environ.get(f"{agent.upper()}_BIN") or agent}, ()
            model = os.environ.get(f"GDD_SMOKE_{agent.upper()}_MODEL")
            for name in (f"smoke-{agent}", f"smoke-{agent}-resume"):
                with self.subTest(run=name):
                    proc = self.cli("start", "--name", name, "--prompt", self.prompt, "--agent", agent, "--cwd",
                                    self.work, "--schema", RESULT_SCHEMA, *resume,
                                    *(("--model", model) if model else ()), env=env)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    state = self.finished(name, 300)
                    print(f"smoke {name}: state={state['state']} exit={state['exit']} turns={state['turns']} "
                          f"result={state.get('result')} session={state['session_id']}")
                    self.assertEqual((state["state"], state.get("result")), ("done", "valid"), state)
                    resume = ("--resume", state["session_id"])


class InterpreterTests(unittest.TestCase):
    def test_runner_pid_is_the_running_interpreter_inside_a_venv(self):
        # Supervisors record the runner's Popen pid. A Windows venv python.exe is a launcher that
        # re-spawns the base interpreter, so its pid would not name the process that runs. Build a
        # venv here: CI may run pytest from a base interpreter, which would hide the launcher.
        with tempfile.TemporaryDirectory() as tmp:
            venv = Path(tmp) / "v"
            made = gdd_process.run([sys.executable, "-m", "venv", "--without-pip", str(venv)],
                                   capture_output=True, text=True, timeout=120)
            self.assertEqual(made.returncode, 0, made.stderr)
            python = venv / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
            probe = ("import sys, subprocess; sys.path.insert(0, sys.argv[1]); import agent_run, gdd_process;"
                     "c = gdd_process.popen([agent_run.runner_interpreter(), '-c', 'import os; print(os.getpid())'],"
                     " stdout=subprocess.PIPE, text=True); out, _ = c.communicate(timeout=60);"
                     "print(int(out) == c.pid, int(out), c.pid)")
            result = gdd_process.run([str(python), "-c", probe, os.path.dirname(RUNNER)], capture_output=True,
                                     text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout.startswith("True"), result.stdout)


if __name__ == "__main__":
    unittest.main()
