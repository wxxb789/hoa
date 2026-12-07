"""pi argv and event contract tests."""

import sys
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).absolute().parents[3] / "gdd" / "scripts" / "tests"))
from runner_cases import RunnerCase, fold_fixture
from agent_run import load_route, new_acc


def test_sanitize_pi_env_strips_omp_paths_only():
    route = load_route("pi")
    assert callable(route.sanitize_env)
    for omp_path in (
        "/home/operator/.omp/agent",
        "/home/operator/.omp/profiles/work/agent",
        r"C:\Users\ExampleUser\.omp\agent",
        r"C:\Users\ExampleUser\.omp\profiles\work\agent",
        r"C:/Users/ExampleUser/.OMP/profiles/personal/agent",
        "~/.omp/agent",
    ):
        env = {"PI_CODING_AGENT_DIR": omp_path, "OTHER": "keep"}
        route.sanitize_env(env)
        assert "PI_CODING_AGENT_DIR" not in env, omp_path
        assert env["OTHER"] == "keep"

    for custom_path in (
        "/custom/pi-agent",
        "/home/operator/.pi/agent",
        r"C:\custom\pi-agent",
        "/home/operator/my.omp-backup/agent",
    ):
        env = {"PI_CODING_AGENT_DIR": custom_path, "OTHER": "keep"}
        route.sanitize_env(env)
        assert env["PI_CODING_AGENT_DIR"] == custom_path
        assert env["OTHER"] == "keep"

    empty = {"OTHER": "keep"}
    route.sanitize_env(empty)
    assert empty == {"OTHER": "keep"}


def test_argv():
    route = load_route("pi")
    args = Namespace(name="Test Run", model=None, thinking=None, schema=None, resume=None, profile=None)
    base = ["--mode", "json", "--no-approve"]
    assert route.argv(args, []) == base
    args.resume = "S1"
    assert route.argv(args, []) == base + ["--session", "S1"]
    args.resume = None
    args.model, args.thinking = "m1", "high"
    extra = ["--no-tools", "-x"]
    assert route.argv(args, extra) == base + ["--model", "m1", "--thinking", "high", "--no-tools", "-x"]


def test_fold():
    route = load_route("pi")
    expected = {
        "answer": "done",
        "session_id": "00000000-0000-7000-8000-000000000006", "turns": 2, "tool_calls": 1,
        "usage": {"input_tokens": 6, "output_tokens": 28, "cache_read_tokens": 14695, "total_tokens": 29460},
        "cost_usd": 0.0,
    }
    success = fold_fixture(route, "ok")
    assert route.succeeded(success["success_marker"])
    assert {key: success[key] for key in expected} == expected

    acc = fold_fixture(route, "fail")
    assert not route.succeeded(acc["success_marker"])
    assert acc["success_marker"] == "error"
    assert "ghc API error (400)" in acc["error"]


def test_aborted_after_assistant_stop_is_not_success():
    route, acc = load_route("pi"), new_acc()
    route.fold(acc, {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}})
    assert route.succeeded(acc["success_marker"])
    route.fold(acc, {"type": "agent_settled", "aborted": True})
    assert not route.succeeded(acc["success_marker"])
    assert "agent_settled.aborted" in acc["error"]


class PiEnvIntegrationTests(RunnerCase):
    def test_omp_pi_coding_agent_dir_is_stripped_for_pi_runs(self):
        for label, leaked in (
            ("posix", "/home/operator/.omp/agent"),
            ("win-profile", r"C:\Users\ExampleUser\.omp\profiles\work\agent"),
        ):
            with self.subTest(label=label):
                slug = f"pi-strip-{label}"
                self.start(slug, "pi", "ok", env={"PI_CODING_AGENT_DIR": leaked})
                self.assertIsNone(self.recorded()["pi_coding_agent_dir"])
                self.finished(slug)

    def test_custom_non_omp_pi_coding_agent_dir_is_preserved(self):
        custom = "/custom/pi-agent"
        self.start("pi-keep-custom", "pi", "ok", env={"PI_CODING_AGENT_DIR": custom})
        self.assertEqual(self.recorded()["pi_coding_agent_dir"], custom)
        self.finished("pi-keep-custom")
