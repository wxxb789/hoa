"""Portable native Orca launcher contract tests with a stub orca binary on PATH."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_run
import gdd_process
from gdd_test_support import (check_locks, check_processes, cleanup_child, finalized, publish_json,
                              remove_tree, retry_windows, run_python_cli, wait_for_json)

ADAPTER = Path(__file__).resolve().parents[1] / "adapters" / "orca-run.py"
STUB = '''import json, os, sys, time
from pathlib import Path
sys.path[:0] = [os.environ["STUB_TESTS"], os.environ["STUB_SCRIPTS"]]
from gdd_test_support import own_identity, publish_json
args = sys.argv[1:]
root = Path(os.environ["STUB_HOME"])
pid = os.getpid()
publish_json(root / "children" / f"{pid}.json", [pid, own_identity()])
with (root / "argv.ndjson").open("a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
deadline = time.monotonic() + 2
while True:
    try:
        config = json.loads((root / "fixture.json").read_text(encoding="utf-8"))
        break
    except PermissionError:
        if time.monotonic() >= deadline:
            raise
        time.sleep(0.025)
verb = args[1] if len(args) > 1 and args[0] == "orchestration" else ""
if config.get("offline"):
    print("daemon unavailable", file=sys.stderr)
    sys.exit(1)
def emit(result, ok=True, code=0):
    print(json.dumps({"ok": ok, "result": result}))
    sys.exit(code)
def fail(code, message):
    print(json.dumps({"ok": False, "error": {"code": code, "message": message}}))
    print("error: " + message, file=sys.stderr)
    sys.exit(1)
if verb == "worker-start":
    if config.get("start_refused"):
        fail("runtime_unavailable", "No Orca runtime is reachable.")
    if config.get("start_refused_result"):
        print(json.dumps({"ok": False, "error": {"code": "selector_not_found", "message": "no worktree"},
                          "result": {}}))
        sys.exit(1)
    if config.get("start_crash"):
        sys.exit(2)
    if config.get("start_bad_json"):
        print("not json")
        sys.exit(1)
    (root / "start-env.json").write_text(json.dumps({key: os.environ[key] for key in os.environ
        if key.startswith(("HOA_ORCA_", "ORCA_", "PASEO_"))}), encoding="utf-8")
    state = config.get("start_state", "ready")
    result = {"dispatchId": config.get("start_id") or config["id"], "taskId": config["task"],
              "runId": config["run"], "state": state, "terminal": "term-1",
              "workspace": config.get("workspace") or ("repo::" + os.getcwd()),
              "failedStage": config.get("failed_stage"), "lastError": config.get("last_error")}
    emit(result, ok=state != "failed", code=config.get("start_code", 0 if state in ("ready", "starting") else 1))
elif verb == "worker-show":
    if config.get("missing"):
        fail("dispatch_not_found", "Worker Dispatch not found.")
    shown = {"dispatchId": config.get("show_id") or config["id"], "state": config["status"],
             "liveness": config.get("liveness", "live"),
             "waitingOnHuman": config.get("waitingOnHuman", "unknown")}
    if config.get("workspace") != "absent":
        shown["workspace"] = config.get("workspace") or ("repo::" + os.getcwd())
    emit(shown)
elif verb == "worker-read":
    if config.get("read_failed"):
        fail("read_unavailable", "read refused")
    answer = config.get("answer", "STAGE OK")
    if config.get("read_source") == "terminal":
        emit({"source": "terminal", "terminal": {"tail": answer.splitlines()}})
    messages = [{"role": "user", "blocks": [{"type": "text", "text": "prompt"}]},
                {"role": "assistant", "blocks": [{"type": "text", "text": answer}]}]
    if config.get("trailing_tool"):
        messages.append({"role": "assistant", "blocks": [{"type": "tool-call", "name": "read", "input": {}}]})
    emit({"source": "transcript", "transcript": {"messages": messages}})
elif verb == "worker-stop":
    state = config.get("stop_state", "stopped")
    result = {"dispatchId": config["id"], "state": state,
              "processAction": config.get("stop_process_action", "closed_agent_terminal"),
              "lastError": config.get("stop_error")}
    emit(result, ok=state != "stop_unknown", code=0 if state != "stop_unknown" else 1)
else:
    sys.exit(2)
'''


class OrcaLauncherTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="orca-run-test."))
        self.addCleanup(remove_tree, self.home)
        self.addCleanup(check_locks, self.home)
        self.addCleanup(self.stop_stub_children)
        self.monitors = {}
        self.addCleanup(self.stop_monitors)
        self.children = []
        self.addCleanup(cleanup_child, self.children)
        (self.home / "children").mkdir()
        self.bin = self.home / "bin with spaces"
        self.bin.mkdir()
        source = self.bin / "orca.py"
        source.write_text(STUB, encoding="utf-8")
        if os.name == "nt":
            (self.bin / "orca.cmd").write_text(
                f'@echo off\r\n"{sys.executable}" "{source}" %*\r\n', encoding="utf-8")
        else:
            executable = self.bin / "orca"
            executable.write_text(f"#!{sys.executable}\n" + STUB, encoding="utf-8")
            executable.chmod(0o755)
        self.root = self.home / "runs"
        self.prompt = self.home / "prompt.md"
        self.prompt.write_text("Reply with STAGE OK", encoding="utf-8")
        self.fixture = {"id": "dsp_" + uuid.uuid4().hex, "task": "task_" + uuid.uuid4().hex,
                        "run": "run_" + uuid.uuid4().hex, "status": "ready", "answer": "STAGE OK"}
        self.save_fixture()
        self.env = dict(os.environ)
        for key in list(self.env):
            if key.startswith(("HOA_ORCA_", "ORCA_", "PASEO_", "GDD_MODEL", "GDD_THINKING")) \
                    or key in ("GDD_AGENT", "ORCA_BIN"):
                self.env.pop(key, None)
        # A detached auto-GC child cannot be joined, and it writes into the root while teardown deletes it.
        config = self.home / "config"
        config.mkdir()
        self.env.update(GDD_RUN_MAX_MB="off", GDD_RUN_ROOT=str(self.root), STUB_HOME=str(self.home),
                        XDG_CONFIG_HOME=str(config), STUB_TESTS=str(Path(__file__).resolve().parent),
                        STUB_SCRIPTS=str(ADAPTER.parents[1]),
                        GDD_RUN_DETACH="windows" if os.name == "nt" else "setsid",
                        PATH=str(self.bin) + os.pathsep + os.environ.get("PATH", ""))

    def save_fixture(self, **fields):
        self.fixture.update(fields)
        publish_json(self.home / "fixture.json", self.fixture)

    def stop_monitors(self):
        if not self.monitors:
            return
        try:
            self.save_fixture(status="succeeded", offline=False, missing=False)
        finally:
            check_processes(self.monitors, 10)

    def stop_stub_children(self):
        owned = {}
        issues = []
        for path in (self.home / "children").glob("*.json"):
            try:
                pid, recorded = wait_for_json(path, lambda row: len(row) == 2, time.monotonic() + 3)
                owned[pid, recorded] = (path, True)
            except (OSError, AssertionError) as exc:
                issues.append(str(exc))
        check_processes(owned, 5)
        if issues:
            self.fail("\n".join(issues))

    def run_adapter(self, *args, env=None, external=False):
        environment = self.env if env is None else env
        try:
            if external:
                return gdd_process.run([sys.executable, "-B", str(ADAPTER), *args], env=environment,
                                       capture_output=True, text=True, timeout=30)
            return run_python_cli(ADAPTER, *args, env=environment)
        finally:
            if args[0] == "start":
                issues = []
                for path in self.root.glob("*/*/state.json"):
                    try:
                        state = wait_for_json(path, bool, time.monotonic() + 3)
                        if pid := state.get("pid"):
                            self.monitors[pid, state.get("pid_identity")] = (path, False)
                    except (OSError, AssertionError) as exc:
                        issues.append(str(exc))
                if issues:
                    self.fail("\n".join(issues))

    def start(self, *flags, name="stage", env=None, expect=0, external=False):
        result = self.run_adapter("start", "--name", name, "--prompt", str(self.prompt),
                                  "--cwd", str(self.home), *flags, env=env, external=external)
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        return result

    def run_dir(self, name="stage"):
        return Path(agent_run.newest_first([str(path) for path in self.root.glob(f"*/{name}")])[0])

    def state(self, name="stage"):
        return wait_for_json(self.run_dir(name) / "state.json", bool, time.monotonic() + 5)

    def calls(self):
        path = self.home / "argv.ndjson"
        if not path.exists():
            return []
        text = retry_windows(lambda: path.read_text(encoding="utf-8"), time.monotonic() + 2)
        return [json.loads(line) for line in text.splitlines()]

    def status(self, name="stage", *, external=False):
        result = self.run_adapter("status", name, external=external)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def wait_state(self, word, name="stage"):
        run_dir = self.run_dir(name)
        return wait_for_json(run_dir / "state.json",
                             lambda s: s.get("state") == word and finalized(run_dir, s),
                             time.monotonic() + 15)

    def craft(self, name, state, date="2000-01-01"):
        run_dir = self.root / date / name
        run_dir.mkdir(parents=True)
        publish_json(run_dir / "state.json", state)
        (run_dir / "refresh").touch()
        return run_dir

    def dispatch_calls(self, verb):
        return [row for row in self.calls() if row[:2] == ["orchestration", verb]]

    def test_start_argv_identity_and_artifacts(self):
        env = dict(self.env, GDD_MODEL="environment-model", GDD_THINKING="deliberate",
                   HOA_ORCA_ITEM="7", HOA_ORCA_RUN="run_configured", HOA_ORCA_KEEP_OPEN="1")
        result = self.start("--model", "stub-model", name="Stage V1", env=env)
        self.assertIn("started: stage-v1", result.stdout.splitlines())
        run_dir = self.run_dir("stage-v1")
        expected = ["orchestration", "worker-start", "--environment", "local",
                    "--spec-file", str(run_dir / "prompt.md"), "--worktree", f"path:{self.home}",
                    "--agent", "omp", "--model", "stub-model", "--effort", "deliberate",
                    "--task-title", "stage-v1", "--item", "7", "--run", "run_configured", "--keep-open", "--json"]
        self.assertEqual(self.dispatch_calls("worker-start")[0], expected)
        state = self.status("stage-v1")
        self.assertEqual((state["dispatch_id"], state["task_id"], state["run_id"], state["backend"],
                          state["execution_owner"]),
                         (self.fixture["id"], self.fixture["task"], self.fixture["run"], "orca", "external"))
        self.assertIsInstance(state["pid"], int)
        if os.name == "nt":
            self.assertTrue(state["spawn"]["creationflags"] & gdd_process.NO_WINDOW, state["spawn"])
        for filename in ("prompt.md", "run.json", "stderr.log", "cli.ndjson"):
            self.assertTrue((run_dir / filename).exists(), filename)
        self.assertEqual(state["cwd"], str(self.home))
        self.assertEqual(state["environment"], "local")

    def test_environment_override_and_effort_requires_model(self):
        env = dict(self.env, HOA_ORCA_ENVIRONMENT="lab", GDD_THINKING="deliberate")
        warned = self.start(name="no-model", env=env)
        self.assertIn("--thinking ignored without --model", warned.stderr)
        argv = self.dispatch_calls("worker-start")[0]
        self.assertEqual(argv[argv.index("--environment") + 1], "lab")
        self.assertFalse({"--model", "--effort"} & set(argv))
        self.start("--model", "picked", name="with-model", env=env)
        argv = self.dispatch_calls("worker-start")[1]
        self.assertEqual(argv[argv.index("--model"):argv.index("--model") + 4],
                         ["--model", "picked", "--effort", "deliberate"])

    def test_settings_resolve_through_the_operator_config_file(self):
        stub = str(self.bin / ("orca.cmd" if os.name == "nt" else "orca"))
        config = self.home / "config" / "hoa" / "skills.toml"
        config.parent.mkdir(parents=True)
        def save_config(binary):
            config.write_text("\n".join([
                "[gdd]",
                f"HOA_ORCA_BIN = {json.dumps(binary)}",
                'HOA_ORCA_ENVIRONMENT = "lab-config"',
                'HOA_ORCA_AGENT = "cursor"',
                'HOA_ORCA_ITEM = "12"',
                "HOA_ORCA_KEEP_OPEN = true",
            ]) + "\n", encoding="utf-8")

        save_config(str(self.home / "absent-orca"))
        self.start(name="environment-wins", env=dict(self.env, PATH=str(self.home / "empty-bin"),
                                                    ORCA_BIN=stub))
        save_config(stub)
        self.start(name="configured", env=dict(self.env, PATH=str(self.home / "empty-bin")))
        argv = self.dispatch_calls("worker-start")[1]
        self.assertEqual(argv[argv.index("--environment") + 1], "lab-config")
        self.assertEqual(argv[argv.index("--agent") + 1], "cursor")
        self.assertEqual(argv[argv.index("--item") + 1], "12")
        self.assertIn("--keep-open", argv)
        self.start(name="dispatched-agent", env=dict(self.env, PATH=str(self.home / "empty-bin"),
                                                     GDD_AGENT="omp-dispatched"))
        dispatched = self.dispatch_calls("worker-start")[2]
        self.assertEqual(dispatched[dispatched.index("--agent") + 1], "omp-dispatched",
                         "an explicit dispatcher selection beats the adapter default")

    def test_each_orca_worker_state(self):
        # Complete worker_dispatches.state enum, not inferred aliases.
        for native, expected in (("starting", "running"), ("ready", "running"), ("stopping", "running"),
                                 ("succeeded", "done"), ("failed", "failed"), ("stopped", "killed"),
                                 ("abandoned", "killed"), ("start_unknown", "unknown"),
                                 ("stop_unknown", "unknown")):
            with self.subTest(native=native):
                name = "state-" + native
                self.save_fixture(status=native, waitingOnHuman="unknown")
                self.start(name=name)
                state = self.status(name)
                self.assertEqual(state["state"], expected, state)
                self.assertEqual(state["orca_state"], native)

    def test_waiting_on_human_is_healthy_running(self):
        self.save_fixture(status="ready", waitingOnHuman="permission prompt (via hook)")
        self.start()
        state = self.status()
        self.assertEqual((state["state"], state["waiting_on_human"]),
                         ("running", "permission prompt (via hook)"))
        self.assertFalse((self.run_dir() / "finalized").exists())
        self.save_fixture(waitingOnHuman=None)
        self.assertNotIn("waiting_on_human", self.status())

    def test_unreachable_missing_and_unconfirmed_are_never_success(self):
        self.start()
        for changes in ({"offline": True}, {"offline": False, "missing": True},
                        {"missing": False, "status": "future-state"},
                        {"status": "ready", "liveness": "exited"}):
            with self.subTest(changes=changes):
                self.save_fixture(**changes)
                state = self.status()
                self.assertEqual(state["state"], "unknown", state)
                self.assertIsNone(state["exit"])
                self.assertFalse((self.run_dir() / "finalized").exists())

    def test_missing_identity_stays_unknown_without_retry(self):
        run_dir = self.craft("orphan", {"name": "orphan", "backend": "orca",
                                        "execution_owner": "external", "state": "running",
                                        "run_dir": str(self.root / "2000-01-01" / "orphan"),
                                        "cwd": str(self.home)})
        result = self.run_adapter("status", "orphan")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual(state["state"], "unknown")
        self.assertIn("dispatch identity", state["error"])
        self.assertFalse((run_dir / "finalized").exists())
        self.assertEqual(self.dispatch_calls("worker-start"), [])

    def test_cwd_mismatch_stays_unknown_until_verified(self):
        self.save_fixture(workspace="repo::" + str(self.home / "not-the-stage"))
        result = self.start(expect=1)
        self.assertIn("different cwd", result.stderr)
        recorded = self.state()
        self.assertEqual((recorded["state"], recorded["dispatch_id"]), ("unknown", self.fixture["id"]))
        for command in ("status", "result", "list"):
            result = self.run_adapter(command, *([] if command == "list" else ["stage"]))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(self.state()["state"], "unknown")
            for name in ("finalized", "exit.code", "answer.md"):
                self.assertFalse((self.run_dir() / name).exists(), name)
        self.save_fixture(workspace="absent", status="succeeded")
        self.assertEqual(self.status()["state"], "unknown",
                         "a prior cwd mismatch is not cleared by a response that omits the workspace")
        self.save_fixture(workspace="repo::" + str(self.home), status="succeeded")
        verified = self.status()
        self.assertEqual((verified["state"], verified["exit"]), ("done", 0))
        self.assertTrue(verified["cwd_verified"])
        self.assertEqual(self.wait_state("done")["exit"], 0)

    def test_answer_result_and_schema(self):
        schema = ADAPTER.parent.parent.parent / "references" / "stage-result.schema.json"
        result = {"stage": "review", "verdict": "APPROVE", "summary": "ok", "changed_files": [], "gates": [],
                  "findings": [], "unmet_criteria": []}
        self.start("--schema", str(schema))
        self.save_fixture(status="succeeded", trailing_tool=True,
                          answer=f"Report.\n```json\n{json.dumps(result)}\n```")
        state = self.wait_state("done")
        answer = (self.run_dir() / "answer.md").read_text(encoding="utf-8")
        self.assertTrue(answer.startswith("Report."), answer)
        self.assertNotIn("[tool", answer)
        self.assertEqual(state["result"], "valid", state)
        self.assertEqual(json.loads((self.run_dir() / "result.json").read_text(encoding="utf-8")), result)
        printed = self.run_adapter("answer", "stage")
        self.assertEqual(printed.returncode, 0, printed.stderr)
        self.assertEqual(printed.stdout, answer)
        refused = self.run_adapter("start", "--name", "noschema", "--prompt", str(self.prompt),
                                   "--cwd", str(self.home), "--schema", str(self.home / "nope.json"))
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("is not a readable JSON object", refused.stderr)
        self.assertEqual(list(self.run_dir().parent.glob("noschema*")), [])

    def test_answer_recovery_clears_a_stale_result_error(self):
        schema = ADAPTER.parent.parent.parent / "references" / "stage-result.schema.json"
        valid = {"stage": "review", "verdict": "APPROVE", "summary": "ok", "changed_files": [], "gates": [],
                 "findings": [], "unmet_criteria": []}
        self.save_fixture(status="succeeded", answer='{"stage": "review"}')
        self.start("--schema", str(schema))
        state = self.wait_state("done")
        self.assertEqual(state["result"], "invalid")
        self.assertTrue(state["result_error"])
        (self.run_dir() / "answer.md").unlink()
        self.save_fixture(answer=f"Late report.\n```json\n{json.dumps(valid)}\n```")
        self.assertEqual(self.run_adapter("answer", "stage").returncode, 0)
        recovered = self.status()
        self.assertEqual(recovered["result"], "valid")
        self.assertNotIn("result_error", recovered)

    def test_terminal_source_and_read_failure_never_fabricate_an_answer(self):
        self.save_fixture(status="succeeded", read_source="terminal", answer="Terminal final line")
        self.start()
        state = self.wait_state("done")
        self.assertTrue(state["answer_available"])
        self.assertEqual((self.run_dir() / "answer.md").read_text(encoding="utf-8"), "Terminal final line\n")
        self.save_fixture(status="succeeded", read_failed=True)
        self.start(name="unreadable")
        state = self.wait_state("done", "unreadable")
        self.assertFalse(state["answer_available"])
        self.assertIn("read_unavailable", state["answer_error"])
        result = self.run_adapter("answer", "unreadable")
        self.assertEqual(result.returncode, 1)
        self.assertIn("worker-read argv", result.stderr)
        self.assertFalse((self.run_dir("unreadable") / "answer.md").exists())

    def test_invalid_start_json_records_the_error_without_finalizing(self):
        self.save_fixture(start_bad_json=True)
        result = self.start(expect=1)
        self.assertIn("invalid JSON", result.stderr)
        state = self.state()
        self.assertEqual(state["state"], "unknown")
        self.assertIn("invalid JSON", state["error"])
        self.assertFalse((self.run_dir() / "finalized").exists())

    def test_answer_retry_revalidates_the_recorded_schema(self):
        schema = ADAPTER.parent.parent.parent / "references" / "stage-result.schema.json"
        result = {"stage": "review", "verdict": "APPROVE", "summary": "ok", "changed_files": [], "gates": [],
                  "findings": [], "unmet_criteria": []}
        self.save_fixture(status="succeeded", read_failed=True)
        self.start("--schema", str(schema))
        self.assertEqual(self.wait_state("done")["result"], "missing")
        self.save_fixture(read_failed=False, answer=f"Late report.\n```json\n{json.dumps(result)}\n```")
        printed = self.run_adapter("answer", "stage")
        self.assertEqual(printed.returncode, 0, printed.stderr)
        self.assertEqual(self.status()["result"], "valid")
        self.assertEqual(json.loads((self.run_dir() / "result.json").read_text(encoding="utf-8")), result)

    def test_kill_fails_loudly_when_a_settled_worker_cannot_be_refreshed(self):
        self.save_fixture(stop_state="succeeded", missing=True)
        self.start()
        result = self.run_adapter("kill", "stage")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("status refresh failed", result.stderr)
        self.assertFalse((self.run_dir() / "finalized").exists())

    def test_kill_stops_the_worker_and_preserves_the_worktree(self):
        worktree = self.home / "worktree"
        worktree.mkdir()
        self.save_fixture(answer="captured before the stop")
        self.start("--cwd", str(worktree))
        result = self.run_adapter("kill", "stage")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.status()
        self.assertEqual((state["state"], state["exit"], state["termination_verb"]),
                         ("killed", 143, "worker-stop"))
        self.assertTrue(finalized(self.run_dir(), state))
        self.assertTrue(worktree.is_dir())
        stop = self.dispatch_calls("worker-stop")[0]
        self.assertEqual(stop[stop.index("--dispatch") + 1], self.fixture["id"])
        self.assertEqual(self.run_adapter("answer", "stage").stdout, "captured before the stop\n")

    def test_unconfirmed_stop_is_unknown_and_retryable(self):
        self.save_fixture(stop_state="stop_unknown", stop_error="The close was not proven.")
        self.start()
        failed = self.run_adapter("kill", "stage")
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
        self.assertIn("not proven", failed.stderr)
        state = self.status()
        self.assertEqual(state["stop_state"], "stop_unknown")
        self.assertNotEqual(state["state"], "killed")
        self.assertFalse((self.run_dir() / "finalized").exists())
        self.save_fixture(stop_state="stopped", stop_error=None)
        self.assertEqual(self.run_adapter("kill", "stage").returncode, 0)
        self.assertEqual(self.status()["state"], "killed")

    def test_list_and_result_show_dispatch_identity(self):
        self.start()
        self.save_fixture(status="succeeded")
        self.wait_state("done")
        listing = self.run_adapter("list")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn("stage", listing.stdout)
        self.assertIn(self.fixture["id"], listing.stdout)
        result = self.run_adapter("result", "stage")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["dispatch_id"], self.fixture["id"])
        tail = self.run_adapter("tail", "stage", "1")
        self.assertEqual(tail.returncode, 0, tail.stderr)
        self.assertEqual(json.loads(tail.stdout)["state"], "done")
        self.assertEqual(sorted(p.name for p in self.run_dir("stage").glob("events*")), [])

    def test_duplicate_slug_refuses_without_another_dispatch(self):
        self.start()
        self.start(expect=1)
        self.assertEqual(len(self.dispatch_calls("worker-start")), 1)

    @unittest.skipIf(os.name == "nt", "POSIX execute permission")
    def test_unexecutable_binary_settles_as_a_confirmed_failure(self):
        binary = self.home / "noexec-orca"
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(0o644)
        result = self.start(name="noexec", env=dict(self.env, HOA_ORCA_BIN=str(binary)), expect=1)
        self.assertIn("Permission denied", result.stderr)
        state = self.state("noexec")
        self.assertEqual((state["state"], state["exit"], state["dispatch_id"]), ("failed", 1, None))
        self.assertTrue(finalized(self.run_dir("noexec"), state))

    def test_binary_override_and_invalid_argv_refuse(self):
        stub = str(self.bin / ("orca.cmd" if os.name == "nt" else "orca"))
        env = dict(self.env, ORCA_BIN=stub)
        self.start(name="fallback", env=env)
        self.assertEqual(self.status("fallback")["state"], "running")
        for value in ("[]", '["unterminated"', "[1]", '["orca", ""]'):
            with self.subTest(value=value):
                env = dict(self.env, HOA_ORCA_BIN=value)
                result = self.run_adapter("start", "--name", "invalid", "--prompt", str(self.prompt),
                                          "--cwd", str(self.home), env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("HOA_ORCA_BIN", result.stderr)
                self.assertEqual(list(self.root.glob("*/invalid")), [])
        env = dict(self.env, HOA_ORCA_BIN="", ORCA_BIN="", PATH=str(self.home / "empty"))
        result = self.run_adapter("start", "--name", "absent", "--prompt", str(self.prompt),
                                  "--cwd", str(self.home), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("HOA_ORCA_BIN", result.stderr)

    @unittest.skipUnless(os.name == "nt", "batch prompt hazards are Windows-specific")
    def test_batch_hazard_refuses_before_reserving(self):
        env = dict(self.env, HOA_ORCA_ITEM="(1)")
        result = self.run_adapter("start", "--name", "unsafe", "--prompt", str(self.prompt),
                                  "--cwd", str(self.home), env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("HOA_ORCA_BIN as a JSON argv array", result.stderr)
        self.assertEqual(list(self.root.glob("*/unsafe")), [])

    def test_max_time_refused(self):
        result = self.run_adapter("start", "--name", "timed", "--prompt", str(self.prompt),
                                  "--cwd", str(self.home), "--max-time", "5m")
        self.assertEqual(result.returncode, 1)
        self.assertIn("--max-time is unsupported", result.stderr)
        self.assertEqual(list(self.root.glob("*/timed")), [])

    def test_start_outcome_unknown_preserves_identity_without_resending(self):
        self.save_fixture(start_state="outcome_unknown")
        result = self.start(external=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual(state["dispatch_id"], self.fixture["id"])
        self.assertIn(state["state"], ("unknown", "running"))
        self.assertEqual(len(self.dispatch_calls("worker-start")), 1)

    def test_start_crash_or_unobserved_start_never_becomes_success(self):
        self.save_fixture(start_crash=True)
        crashed = self.start(name="crashed", expect=1)
        self.assertIn("worker-start: exit 2", crashed.stderr)
        state = self.state("crashed")
        self.assertEqual(state["state"], "unknown")
        self.assertFalse((self.run_dir("crashed") / "finalized").exists())
        self.save_fixture(start_crash=False, start_state="start_unknown", start_code=0)
        self.start(name="unobserved")
        state = self.state("unobserved")
        self.assertEqual(state["state"], "unknown")
        self.assertIn("do not resend", state["error"])

    def test_refusal_with_an_empty_result_object_still_settles(self):
        self.save_fixture(start_refused_result=True)
        result = self.start(expect=1)
        self.assertIn("no dispatchId", result.stderr)
        state = self.state()
        self.assertEqual((state["state"], state["exit"]), ("failed", 1))
        self.assertTrue(finalized(self.run_dir(), state))

    def test_refused_start_settles_without_reserving_the_worktree(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gdd_under_test", ADAPTER.parent.parent / "gdd.py")
        gdd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gdd)
        self.save_fixture(start_refused=True)
        result = self.start(expect=1)
        self.assertIn("runtime_unavailable", result.stderr)
        state = self.state()
        self.assertEqual((state["state"], state["exit"], state["dispatch_id"]), ("failed", 1, None))
        self.assertTrue(finalized(self.run_dir(), state), "a settled refusal is collectable")
        with mock.patch.dict(os.environ, dict(self.env, GDD_TASK_ROOT=str(self.home / "tasks")), clear=True):
            self.assertEqual(gdd.active_runs(os.path.realpath(self.home)), [],
                             "a refusal with no dispatch must not reserve the worktree")

    def test_failed_start_records_identity_and_fails_launch(self):
        self.save_fixture(start_state="failed", failed_stage="agent_readiness", last_error="agent missing")
        result = self.start(expect=1)
        self.assertIn("agent_readiness: agent missing", result.stderr)
        state = self.state()
        self.assertEqual((state["state"], state["exit"], state["dispatch_id"]),
                         ("failed", 1, self.fixture["id"]))
        self.assertTrue(finalized(self.run_dir(), state))

    def test_unknown_external_run_reserves_worktree_until_terminal(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gdd_under_test", ADAPTER.parent.parent / "gdd.py")
        gdd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gdd)
        env = dict(self.env, GDD_TASK_ROOT=str(self.home / "tasks"))
        expected = [("native", str(self.root / "2000-01-01" / "native"))]
        with mock.patch.dict(os.environ, env, clear=True):
            run_dir = self.craft("native", {"name": "native", "backend": "orca",
                                            "execution_owner": "external", "state": "running",
                                            "run_dir": str(self.root / "2000-01-01" / "native"),
                                            "orca_argv": [sys.executable, str(self.bin / "orca.py")],
                                            "environment": "local", "dispatch_id": self.fixture["id"],
                                            "cwd": os.path.realpath(self.home), "pid": 999999999})
            self.assertEqual(gdd.active_runs(os.path.realpath(self.home)), expected)
            self.save_fixture(offline=True)
            refreshed = json.loads(self.run_adapter("status", "native").stdout)
            self.assertEqual(refreshed["state"], "unknown")
            self.assertEqual(gdd.active_runs(os.path.realpath(self.home)), expected,
                             "an unreachable daemon must not release an external worktree")
            self.save_fixture(offline=False, status="succeeded")
            settled = json.loads(self.run_adapter("status", "native").stdout)
            self.assertEqual(settled["state"], "done", settled)
            self.assertTrue(finalized(run_dir, settled))
            self.assertEqual(gdd.active_runs(os.path.realpath(self.home)), [])
            self.save_fixture(status="ready")
            legacy = self.craft("legacy", {"name": "legacy", "backend": "paseo", "state": "unknown",
                                           "cwd": os.path.realpath(self.home)})
            headless = self.craft("headless", {"name": "headless", "backend": "windows",
                                               "state": "unknown",
                                               "cwd": os.path.realpath(self.home)})
            self.assertEqual(gdd.active_runs(os.path.realpath(self.home)),
                             [("legacy", str(legacy))],
                             "a pre-marker Paseo record keeps its daemon-owned reservation")
            self.assertTrue(legacy.is_dir() and headless.is_dir())


if __name__ == "__main__":
    unittest.main()
