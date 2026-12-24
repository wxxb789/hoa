"""Copilot launch, recovery and JSONL result contract tests."""

import json
import sys
import time
from argparse import Namespace
from pathlib import Path
from uuid import UUID

import pytest

sys.path.insert(0, str(Path(__file__).absolute().parent))
from runner_cases import PROMPT, RunnerCase, fold_fixture, route_fixture, wait_for_json
from agent_run import finalize, fold_line, load_route, new_acc


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("GDD_COPILOT_AGENT", raising=False)
    config = tmp_path / "hoa"
    config.mkdir()
    return config / "skills.toml"


def test_fresh_argv_has_a_unique_session_id(isolated_config):
    route = load_route("copilot")
    args = Namespace(model=None, thinking=None, resume=None)
    first, second = route.argv(args, []), route.argv(args, [])
    ids = [argv[argv.index("--session-id") + 1] for argv in (first, second)]
    assert ids[0] != ids[1]
    assert all(str(UUID(sid, version=4)) == sid for sid in ids)
    assert "--resume" not in first


def test_resume_argv_keeps_transport_and_does_not_assign_a_session_id(isolated_config):
    route = load_route("copilot")
    args = Namespace(model="model", thinking="high", resume="S1")
    assert route.prompt == "argv"
    assert route.argv(args, ["--disable-builtin-mcps"]) == [
        "--output-format", "json", "--allow-all", "--no-ask-user",
        "--no-eager-powershell-resolution", "--no-auto-update",
        "--model", "model", "--reasoning-effort", "high", "--resume", "S1",
        "--disable-builtin-mcps", "--prompt",
    ]


def test_custom_agent_precedence_keeps_runner_route_separate(isolated_config, monkeypatch):
    route = load_route("copilot")
    args = Namespace(model=None, thinking=None, resume=None)
    isolated_config.write_text('[gdd]\ncopilot_agent = "configured-review"\n', encoding="utf-8")
    argv = route.argv(args, [])
    assert argv[argv.index("--agent") + 1] == "configured-review"
    monkeypatch.setenv("GDD_COPILOT_AGENT", "env-review")
    argv = route.argv(args, [])
    assert argv[argv.index("--agent") + 1] == "env-review"
    extra = ["--agent=explicit-review", "--add-dir", "shared agents"]
    argv = route.argv(args, extra)
    assert "--agent" not in argv
    assert argv[-4:] == [*extra, "--prompt"]


@pytest.mark.parametrize("extra", [["--resume", "S1"], ["--session-id=S1"], ["-r", "S1"], ["--continue"]])
def test_session_options_in_extra_are_refused(extra, capsys):
    with pytest.raises(SystemExit) as exc:
        load_route("copilot").argv(Namespace(model=None, thinking=None, resume=None), extra)
    assert exc.value.code == 1
    assert "use gdd --resume ID" in capsys.readouterr().err


def test_one_run_folder_trust_leaves_id_assignment_to_copilot(isolated_config, capsys):
    route = load_route("copilot")
    args = Namespace(model=None, thinking=None, resume=None)
    argv = route.argv(args, ["--trust-folder"])
    assert "--session-id" not in argv
    assert argv[-2:] == ["--trust-folder", "--prompt"]
    args.resume = "S1"
    with pytest.raises(SystemExit) as exc:
        route.argv(args, ["--trust-folder"])
    assert exc.value.code == 1
    assert "--trust-folder cannot be combined with --resume" in capsys.readouterr().err


def test_fold():
    route = load_route("copilot")
    acc = fold_fixture(route, "ok")
    assert route.succeeded(acc["success_marker"])
    assert acc["answer"] == "PROBE_OK"
    assert acc["session_id"] == "00000000-0000-7000-8000-000000000001"
    assert acc["turns"] == 1

    failed = fold_fixture(route, "fail")
    assert not route.succeeded(failed["success_marker"])
    assert failed["answer"] == "PROBE_OK"
    assert not route.succeeded(1)
    assert not route.succeeded(False)


@pytest.mark.parametrize("kind", ["session.start", "session.resume"])
def test_selected_model_is_available_before_any_assistant_message(kind):
    acc = new_acc()
    event = {"type": kind, "data": {"selectedModel": "selected-model", "providerId": "selected-provider"}}
    fold_line(load_route("copilot"), acc, json.dumps(event))
    assert acc["observed_model"] == "selected-model"
    assert acc["observed_provider"] == "selected-provider"


@pytest.mark.parametrize(("key", "expected"), [
    ("mcp_server_status", {"docs": "connected", "tickets": "needs-auth", "catalog": "failed"}),
    ("copilot_usage", {"premiumRequests": 0.25, "totalApiDurationMs": 48, "sessionDurationMs": 717,
                       "codeChanges": {"linesAdded": 3, "linesRemoved": 0, "filesModifiedCount": 2}}),
])
def test_copilot_telemetry_fold(key, expected):
    acc = fold_fixture(load_route("copilot"), "ok", telemetry=True)
    assert acc["telemetry"][key] == expected


def test_default_fold_observes_provider_without_collecting_optional_telemetry():
    acc = fold_fixture(load_route("copilot"), "ok")
    assert acc["observed_provider"] == "effective-provider"
    assert "telemetry" not in acc
    assert "mcp_server_status" not in acc
    assert "copilot_usage" not in acc


def test_refold_reconstructs_telemetry_from_the_run_plan(tmp_path, isolated_config):
    (tmp_path / "state.json").write_text('{"agent":"copilot"}', encoding="utf-8")
    (tmp_path / "run.json").write_text('{"telemetry":true}', encoding="utf-8")
    (tmp_path / "events.ndjson").write_bytes(Path(route_fixture("copilot")).read_bytes())
    state = finalize(tmp_path, -1, recovered=True)
    assert state["telemetry"]["mcp_server_status"]["tickets"] == "needs-auth"
    assert state["telemetry"]["copilot_usage"]["premiumRequests"] == 0.25


class CopilotRunnerTests(RunnerCase):
    def test_assigned_id_survives_progress_and_kill_before_any_jsonl(self):
        self.start("interrupted", "copilot", "ok", env={"STUB_FIXTURE": "", "STUB_HANG": "1"})
        record = self.recorded()
        argv = record["argv"]
        sid = argv[argv.index("--session-id") + 1]
        self.assertEqual(str(UUID(sid)), sid)
        self.assertEqual(argv[-2:], ["--prompt", PROMPT])
        self.assertEqual(record["stdin"], "")
        live = wait_for_json(Path(self.run_dir("interrupted")) / "state.json",
                             lambda s: s.get("state") == "running" and "turns" in s, time.monotonic() + 5)
        self.assertEqual(live["session_id"], sid)
        stopped = self.cli("kill", "interrupted")
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        final = self.finished("interrupted")
        self.assertEqual((final["state"], final["session_id"]), ("killed", sid))

    def test_assigned_id_survives_timeout_before_any_jsonl(self):
        self.start("timeout", "copilot", "ok", "--max-time", "3s",
                   env={"STUB_FIXTURE": "", "STUB_HANG": "1"})
        final = self.finished("timeout")
        self.assertEqual(final["exit"], 124)
        self.assertEqual(str(UUID(final["session_id"])), final["session_id"])
        self.assertNotIn("telemetry", final)

    def test_status_omits_optional_telemetry_by_default(self):
        self.start("default", "copilot", "ok")
        final = self.finished("default")
        self.assertEqual(final["state"], "done")
        self.assertNotIn("telemetry", final)
        self.assertNotIn("mcp_server_status", final)
        self.assertNotIn("copilot_usage", final)

    def test_status_surfaces_opted_in_mcp_status_and_terminal_usage(self):
        self.start("telemetry", "copilot", "ok", "--model", "requested-model",
                   env={"GDD_COPILOT_TELEMETRY": "1"})
        self.assertEqual(self.finished("telemetry")["state"], "done")
        status = json.loads(self.cli("status", "telemetry", env={"GDD_COPILOT_TELEMETRY": "0"}).stdout)
        self.assertEqual(status["model"], "requested-model")
        self.assertEqual(status["observed_model"], "effective-model")
        self.assertEqual(status["observed_provider"], "effective-provider")
        self.assertEqual(status["telemetry"]["mcp_server_status"],
                         {"docs": "connected", "tickets": "needs-auth", "catalog": "failed"})
        self.assertEqual(status["telemetry"]["copilot_usage"], {
            "premiumRequests": 0.25, "totalApiDurationMs": 48, "sessionDurationMs": 717,
            "codeChanges": {"linesAdded": 3, "linesRemoved": 0, "filesModifiedCount": 2},
        })
        self.assertEqual(status["usage"]["total_tokens"], 0)
