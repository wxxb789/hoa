#!/usr/bin/env python3
"""Offline tests for the configurable trigger-eval judge and its baseline gate.

No external network, no credentials: the judge is exercised against a stdlib
OpenAI-compatible chat-completions stub bound to 127.0.0.1. Fixtures live under
.tmp-artifacts/eval-judge-tests/ and the child environment is built from scratch,
so no operator config is read.

Run: python -m unittest evals.test_judge_trigger_evals -v
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
JUDGE = ROOT / "evals" / "judge_trigger_evals.py"
CASES = ROOT / "evals" / "trigger-cases.json"
BASELINE = ROOT / "evals" / "baseline.json"
ARTIFACTS = ROOT / ".tmp-artifacts" / "eval-judge-tests"

from evals import judge_trigger_evals as judge  # noqa: E402
from evals import run_trigger_evals as gate  # noqa: E402


def _cases() -> list[dict]:
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


class _StubHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.stub.requests.append({
            "path": self.path,
            "body": body,
            "authorization": self.headers.get("authorization"),
            "api_key": self.headers.get("x-goog-api-key"),
        })
        status, payload = self.server.stub.reply(self.path, body)
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def log_message(self, format, *args) -> None:  # noqa: A002 - stdlib signature
        pass


class _StubServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Stub:
    """A local OpenAI-compatible chat-completions endpoint."""

    def __init__(self, mode: str = "correct", fail_case: str | None = None):
        self.mode = mode
        self.fail_case = fail_case
        self.cases = _cases()
        self.requests: list[dict] = []
        self.server = _StubServer(("127.0.0.1", 0), _StubHandler)
        self.server.stub = self
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def case_for(self, text: str) -> dict:
        return next(case for case in self.cases if f"User request: {case['request']}\n" in text)

    def choice_for(self, case: dict, path: str, body: dict) -> tuple[int, dict] | str:
        mode = self.mode
        if mode == "garbage" and case["id"] == self.fail_case:
            return "no-such-artifact"
        if mode == "other_artifact" and case["id"] == self.fail_case:
            return next(candidate["must_pick"][0] for candidate in self.cases
                        if candidate["must_pick"][0] not in case["must_pick"])
        if mode == "http500" and case["id"] == self.fail_case:
            return 500, {"error": "stub failure"}
        if mode == "safety" and case["id"] == self.fail_case:
            return 400, {"error": {"code": "safety", "message": "Request blocked due to safety violations."}}
        if mode == "refusal" and case["id"] == self.fail_case:
            return 200, {"answers": {"route": {"type": "refusal"}}}
        return case["must_pick"][0]

    def reply(self, path: str, body: dict) -> tuple[int, dict]:
        if path.endswith("/systemone"):
            case = self.case_for(body["state"])
            picked = self.choice_for(case, path, body)
            if isinstance(picked, tuple):
                return picked
            return 200, {"model": body["model"], "answers": {"route": {
                "type": "choice", "choice": picked, "confidence": 1.0,
                "probabilities": {picked: 1.0}}}, "usage": {"input_tokens": 10, "output_tokens": 0}}
        if path.endswith("/decisions") and isinstance(body.get("questions"), dict):
            case = self.case_for(body["input"])
            picked = self.choice_for(case, path, body)
            if isinstance(picked, tuple):
                return picked
            return 200, {"model": body["model"], "answers": {"route": {
                "type": "choice", "choice": picked, "confidence": 1.0,
                "probabilities": {picked: 1.0}}},
                "usage": {"total_input_tokens": 10, "total_output_tokens": 0}}
        if path.endswith("/decisions"):
            prompt = body["input"]
            case = next(case for case in self.cases
                        if f"User request: {case['request']}\n" in prompt)
            if self.mode == "garbage" and case["id"] == self.fail_case:
                choice = "no-such-artifact"
            elif self.mode == "other_artifact" and case["id"] == self.fail_case:
                choice = next(candidate["must_pick"][0] for candidate in self.cases
                              if candidate["must_pick"][0] not in case["must_pick"])
            elif self.mode == "http500" and case["id"] == self.fail_case:
                return 500, {"error": "stub failure"}
            elif self.mode == "refusal" and case["id"] == self.fail_case:
                return 200, {"answers": [{"type": "refusal", "name": "route"}]}
            else:
                choice = case["must_pick"][0]
            return 200, {
                "model": body["model"],
                "answers": [{
                    "type": "choice",
                    "name": "route",
                    "choice": choice,
                    "confidence": 1.0,
                    "probabilities": [{"value": choice, "probability": 1.0}],
                }],
            }
        prompt = body["messages"][0]["content"]
        case = next(case for case in self.cases
                    if f"User request: {case['request']}\n" in prompt)
        if self.mode == "garbage" and case["id"] == self.fail_case:
            return 200, {"choices": [{"message": {"content": "no-such-artifact"}}]}
        if self.mode == "other_artifact" and case["id"] == self.fail_case:
            other = next(candidate["must_pick"][0] for candidate in self.cases
                         if candidate["must_pick"][0] not in case["must_pick"])
            return 200, {"choices": [{"message": {"content": other}}]}
        if self.mode == "http500" and case["id"] == self.fail_case:
            return 500, {"error": "stub failure"}
        return 200, {"choices": [{"message": {"content": case["must_pick"][0]}}]}

class JudgeCliTests(unittest.TestCase):
    def setUp(self) -> None:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=ARTIFACTS))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.xdg = self.tmp / "xdg"
        self.home = self.tmp / "home"
        self.xdg.mkdir()
        self.home.mkdir()

    def stub(self, **kwargs) -> Stub:
        stub = Stub(**kwargs)
        self.addCleanup(stub.close)
        return stub

    def env(self, **overrides) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8",
        }
        for key in ("SYSTEMROOT", "TEMP", "TMP", "PYTHONPATH", "NOWINDOW_GUARD_LOG"):
            if key in ("PYTHONPATH", "NOWINDOW_GUARD_LOG") and os.name != "nt":
                continue
            if key in os.environ:
                env[key] = os.environ[key]
        env.update({key: str(value) for key, value in overrides.items()})
        return env

    def write_config(self, text: str) -> Path:
        path = self.xdg / "hoa" / "skills.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_judge(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(JUDGE), *args],
            cwd=ROOT,
            env=env or self.env(),
            text=True,
            encoding="utf-8",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def test_catalog_uses_skill_description_and_excludes_hidden_and_repo_only(self) -> None:
        rows = [
            {"name": "sample-skill", "type": "skill", "path": "sample-skill",
             "targets": "runtime-agnostic", "note_en": "Index summary only."},
            {"name": "hidden-skill", "type": "skill", "path": "hidden-skill",
             "targets": "runtime-agnostic", "note_en": "Hidden index summary."},
            {"name": "repo-doc", "type": "prompt", "path": "prompts/repo-doc.md",
             "targets": "repo-only", "note_en": "Repo-only library note."},
        ]
        for row, description, visibility in (
            (rows[0], "First sentence. A second routing cue.", ""),
            (rows[1], "Hidden description.", "disable-model-invocation: true\n"),
        ):
            folder = self.tmp / row["path"]
            folder.mkdir()
            (folder / "SKILL.md").write_text(
                f"---\ndescription: {description}\n{visibility}---\n", encoding="utf-8")
        (self.tmp / "catalog").mkdir()
        (self.tmp / "catalog" / "external-skills.yaml").write_text(
            "schema_version: 1\nsources:\n  demo:\n    repo: example/demo\n    branch: main\n    skill_root: skills\n    install_source: example/demo\n"
            "    include:\n      ext-fallback: 'Offline external reason.'\n"
            "      nested/ext-nested: 'Nested skill leaf name.'\n",
            encoding="utf-8",
        )

        with patch.object(judge, "ROOT", self.tmp), \
                patch.object(judge.gi, "collect", return_value=rows):
            combined = judge.catalog_text(include_external=True)
            hoa_only = judge.catalog_text(include_external=False)
        self.assertIn("First sentence. A second routing cue.", combined)
        self.assertNotIn("Index summary only.", combined)
        self.assertNotIn("hidden-skill", combined)
        self.assertNotIn("repo-doc", combined)
        self.assertIn("ext-fallback (external-skill): Offline external reason.", combined)
        self.assertIn("ext-nested (external-skill): Nested skill leaf name.", combined)
        self.assertNotIn("ext-fallback", hoa_only)
        self.assertIn("sample-skill", hoa_only)

    def test_unconfigured_exits_two_with_keys_and_config_path(self) -> None:
        result = self.run_judge()
        self.assertEqual(result.returncode, 2, result.stderr)
        for key in ("base_url", "model", "effort"):
            self.assertIn(key, result.stderr)
        self.assertIn(str(self.xdg / "hoa" / "skills.toml"), result.stderr)
        self.assertEqual("", result.stdout)

    def test_malformed_config_exits_two_naming_path_and_line(self) -> None:
        config = self.write_config("evals:\n  base_url:\n")
        result = self.run_judge()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"{config}:2:", result.stderr)

    def test_flag_beats_env_beats_config_and_effort_has_a_default(self) -> None:
        flag, env_stub, config = self.stub(), self.stub(), self.stub()
        self.write_config(
            f"evals:\n  base_url: {config.base_url}\n  model: config-model\n  effort: high\n")

        result = self.run_judge(
            "--limit", "1", "--base-url", flag.base_url,
            "--model", "flag-model", "--effort", "flag-effort",
            env=self.env(HOA_EVALS_BASE_URL=env_stub.base_url,
                         HOA_EVALS_MODEL="env-model", HOA_EVALS_EFFORT="env-effort"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((len(flag.requests), len(env_stub.requests),
                          len(config.requests)), (1, 0, 0))
        self.assertEqual(flag.requests[0]["body"]["model"], "flag-model")
        self.assertEqual(flag.requests[0]["body"]["reasoning_effort"], "flag-effort")

        result = self.run_judge(
            "--limit", "1",
            env=self.env(HOA_EVALS_BASE_URL=env_stub.base_url,
                         HOA_EVALS_MODEL="env-model", HOA_EVALS_EFFORT="env-effort"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(env_stub.requests), 1)
        self.assertEqual(env_stub.requests[0]["body"]["model"], "env-model")
        self.assertEqual(env_stub.requests[0]["body"]["reasoning_effort"], "env-effort")

        result = self.run_judge("--limit", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(config.requests), 1)
        self.assertEqual(config.requests[0]["body"]["model"], "config-model")
        self.assertEqual(config.requests[0]["body"]["reasoning_effort"], "high")

        self.write_config(f"evals:\n  base_url: {config.base_url}\n  model: config-model\n")
        result = self.run_judge("--limit", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(config.requests), 2)
        self.assertEqual(config.requests[1]["body"]["reasoning_effort"], "low")

    def test_api_key_env_beats_config_and_is_sent_as_bearer(self) -> None:
        stub = self.stub()
        self.write_config(
            f"evals:\n  base_url: {stub.base_url}\n  model: config-model\n  api_key: config-secret\n")
        result = self.run_judge(
            "--limit", "1", env=self.env(HOA_EVALS_API_KEY="env-secret"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stub.requests[0]["authorization"], "Bearer env-secret")
        result = self.run_judge("--limit", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stub.requests[1]["authorization"], "Bearer config-secret")

    def test_stub_run_limit_three_json(self) -> None:
        stub = self.stub()
        result = self.run_judge(
            "--limit", "3", "--json", "--base-url", stub.base_url,
            "--model", "stub-model")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["passed"], 3)
        self.assertEqual(data["total"], 3)
        self.assertEqual(len(data["results"]), 3)
        for entry in data["results"]:
            self.assertIn(entry["pick"], entry["must_pick"])
            self.assertTrue(entry["passed"])
        self.assertEqual(len(stub.requests), 3)
        self.assertEqual(stub.requests[0]["body"]["model"], "stub-model")
        self.assertEqual(stub.requests[0]["body"]["reasoning_effort"], "low")
        self.assertIsNone(stub.requests[0]["authorization"])

    def test_non_catalog_reply_fails_one_case_with_verbatim_pick(self) -> None:
        cases = _cases()
        stub = self.stub(mode="garbage", fail_case=cases[1]["id"])
        result = self.run_judge(
            "--limit", "3", "--json", "--base-url", stub.base_url, "--model", "stub-model")
        self.assertEqual(result.returncode, 1, result.stderr)
        data = json.loads(result.stdout)
        failed = [entry for entry in data["results"] if not entry["passed"]]
        self.assertEqual([entry["id"] for entry in failed], [cases[1]["id"]])
        self.assertEqual(failed[0]["pick"], "no-such-artifact")
        self.assertEqual(data["passed"], 2)
        self.assertEqual(data["total"], 3)

    def test_network_failure_is_per_case(self) -> None:
        cases = _cases()
        stub = self.stub(mode="http500", fail_case=cases[0]["id"])
        result = self.run_judge(
            "--limit", "3", "--json", "--base-url", stub.base_url, "--model", "stub-model")
        self.assertEqual(result.returncode, 1, result.stderr)
        data = json.loads(result.stdout)
        failed = [entry for entry in data["results"] if not entry["passed"]]
        self.assertEqual([entry["id"] for entry in failed], [cases[0]["id"]])
        self.assertTrue(failed[0]["pick"].startswith("error: HTTP 500:"),
                        failed[0]["pick"])
        self.assertEqual(data["passed"], 2)

    def test_record_with_limit_is_a_usage_error(self) -> None:
        stub = self.stub()
        result = self.run_judge(
            "--record", "--limit", "3", "--base-url", stub.base_url,
            "--model", "stub-model")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--record needs the full case set", result.stderr)
        self.assertEqual(stub.requests, [])

    def test_force_without_record_is_a_usage_error(self) -> None:
        result = self.run_judge("--force")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--force only applies with --record", result.stderr)

    def test_decisions_api_is_opt_in_via_flag_env_or_config(self) -> None:
        stub = self.stub()
        result = self.run_judge(
            "--limit", "2", "--json", "--base-url", stub.base_url,
            "--model", "decision-model", "--api", "decisions")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["passed"], 2)
        self.assertEqual(stub.requests[0]["path"], "/v1/decisions")
        self.assertEqual(stub.requests[0]["body"]["model"], "decision-model")
        q = stub.requests[0]["body"]["questions"][0]
        self.assertEqual(q["type"], "choice")
        self.assertEqual(q["name"], "route")
        choice_vals = [c["value"] for c in q["choices"]]
        self.assertIn("verification-probes", choice_vals)
        self.assertIn("none", choice_vals)

        result_bad = self.run_judge(
            "--limit", "1", "--base-url", stub.base_url,
            "--model", "decision-model", "--api", "unknown-api")
        self.assertEqual(result_bad.returncode, 2)
        self.assertIn("api must be one of", result_bad.stderr)

    def test_gemini_and_systemone_wire_apis(self) -> None:
        stub = self.stub()
        result = self.run_judge(
            "--limit", "2", "--json", "--base-url", stub.base_url,
            "--model", "gemini-decision-1", "--api", "gemini-decisions",
            env=self.env(HOA_EVALS_API_KEY="gemini-secret"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["passed"], 2)
        self.assertEqual(stub.requests[0]["path"], "/v1/decisions")
        self.assertEqual(stub.requests[0]["api_key"], "gemini-secret")
        self.assertIsNone(stub.requests[0]["authorization"])
        self.assertEqual(stub.requests[0]["body"]["questions"]["route"]["type"], "choice")

        result = self.run_judge(
            "--limit", "2", "--json", "--base-url", stub.base_url,
            "--model", "jev-latest", "--api", "systemone",
            env=self.env(HOA_EVALS_API_KEY="typesafe-secret"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["passed"], 2)
        self.assertEqual(stub.requests[2]["path"], "/v1/systemone")
        self.assertEqual(stub.requests[2]["authorization"], "Bearer typesafe-secret")
        self.assertEqual(stub.requests[2]["body"]["questions"]["route"]["criteria"]["none"], "")

    def test_native_safety_block_is_a_refusal_per_case(self) -> None:
        case = _cases()[0]["id"]
        stub = self.stub(mode="safety", fail_case=case)
        result = self.run_judge(
            "--limit", "2", "--json", "--base-url", stub.base_url,
            "--model", "gemini-decision-1", "--api", "gemini-decisions")
        self.assertEqual(result.returncode, 1, result.stderr)
        data = json.loads(result.stdout)
        failed = [entry for entry in data["results"] if not entry["passed"]]
        self.assertEqual([entry["id"] for entry in failed], [case])
        self.assertEqual(failed[0]["pick"], "error: decision model refused to answer")
        self.assertEqual(stub.requests[0]["path"], "/v1/decisions")

    def test_provider_shortcut_supplies_backend_and_credential(self) -> None:
        stub = self.stub()
        result = self.run_judge(
            "--limit", "1", "--json", "--provider", "typesafe", "--base-url", stub.base_url,
            env=self.env(HOA_EVALS_API_KEY="provider-secret"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stub.requests[0]["path"], "/v1/systemone")
        self.assertEqual(stub.requests[0]["body"]["model"], "jev-latest")
        self.assertEqual(stub.requests[0]["authorization"], "Bearer provider-secret")

    def test_provider_vendor_key_is_not_sent_to_a_custom_host(self) -> None:
        stub = self.stub()
        result = self.run_judge(
            "--limit", "1", "--json", "--provider", "typesafe", "--base-url", stub.base_url,
            env=self.env(TYPESAFE_API_KEY="vendor-secret"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stub.requests[0]["path"], "/v1/systemone")
        self.assertIsNone(stub.requests[0]["authorization"])

    def test_shared_decision_environment_is_the_only_unprefixed_fallback(self) -> None:
        stub = self.stub()
        result = self.run_judge(
            "--limit", "1",
            env=self.env(HOA_DECISION_BASE_URL=stub.base_url, HOA_DECISION_MODEL="shared-model"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stub.requests[0]["body"]["model"], "shared-model")

        result = self.run_judge("--limit", "1", env=self.env(EVALS_BASE_URL=stub.base_url,
                                                             EVALS_MODEL="legacy-model"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("HOA_EVALS_BASE_URL", result.stderr)
        self.assertEqual(stub.requests and len(stub.requests), 1)


class RecordTests(unittest.TestCase):
    def setUp(self) -> None:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=ARTIFACTS))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.baseline = self.tmp / "baseline.json"
        self.addCleanup(setattr, judge, "BASELINE_PATH", judge.BASELINE_PATH)
        self.environ = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.tmp / "home"),
            "XDG_CONFIG_HOME": str(self.tmp / "xdg"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if "SYSTEMROOT" in os.environ:
            self.environ["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        judge.BASELINE_PATH = self.baseline

    def make_stub(self, **kwargs) -> Stub:
        stub = Stub(**kwargs)
        self.addCleanup(stub.close)
        return stub

    def run_main(self, *args: str, stub: Stub) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.environ, clear=True), \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = judge.main([*args, "--base-url", stub.base_url,
                               "--model", "stub-model"])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_record_writes_exact_schema_and_refuses_silent_overwrite(self) -> None:
        stub = self.make_stub()
        code, _out, err = self.run_main("--record", stub=stub)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.baseline.exists())
        record = json.loads(self.baseline.read_text(encoding="utf-8"))
        self.assertEqual(set(record), {
            "case_count", "model", "api", "effort", "passed", "total",
            "judge_endpoint_host", "generated_at", "per_case"})
        self.assertEqual(record["api"], "chat-completions")
        self.assertEqual(record["case_count"], len(_cases()))
        self.assertEqual(record["total"], record["case_count"])
        self.assertEqual(record["passed"], record["case_count"])
        self.assertEqual(record["model"], judge.RECORDED_MODEL_LABEL)
        self.assertNotEqual(record["model"], "stub-model")
        self.assertEqual(record["effort"], "low")
        self.assertEqual(record["judge_endpoint_host"],
                         f"127.0.0.1:{stub.server.server_port}")
        self.assertRegex(record["generated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(len(record["per_case"]), record["case_count"])
        self.assertEqual(set(record["per_case"][0]), {"id", "pick", "passed"})
        no_match = [row for row in record["per_case"] if row["pick"] == "none"]
        self.assertGreaterEqual(len(no_match), 3)
        self.assertTrue(all(row["passed"] for row in no_match))

        before = self.baseline.read_bytes()
        requests = len(stub.requests)
        code, _out, err = self.run_main("--record", stub=stub)
        self.assertEqual(code, 2, err)
        self.assertIn("--force", err)
        self.assertEqual(self.baseline.read_bytes(), before)
        self.assertEqual(len(stub.requests), requests)

        code, _out, err = self.run_main("--record", "--force", stub=stub)
        self.assertEqual(code, 0, err)
        self.assertIn("wrote", err)
        replaced = json.loads(self.baseline.read_text(encoding="utf-8"))
        self.assertEqual(replaced["case_count"], record["case_count"])

    def _seed_prior_baseline(self) -> bytes:
        cases = _cases()
        payload = {
            "case_count": len(cases),
            "model": "prior-stub-model",
            "api": "chat-completions",
            "effort": "low",
            "passed": len(cases),
            "total": len(cases),
            "judge_endpoint_host": "127.0.0.1:1",
            "generated_at": "2026-11-11T00:00:00Z",
            "per_case": [{"id": case["id"], "pick": case["must_pick"][0], "passed": True} for case in cases],
        }
        raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        self.baseline.write_bytes(raw)
        return raw

    def test_force_never_replaces_a_baseline_with_an_unrepresentable_run(self) -> None:
        before = self._seed_prior_baseline()
        failing = _cases()[1]["id"]
        stub = self.make_stub(mode="garbage", fail_case=failing)
        code, _out, err = self.run_main("--record", "--force", stub=stub)
        self.assertEqual(code, 2, err)
        self.assertEqual(self.baseline.read_bytes(), before)
        self.assertIn(f"({failing})", err)
        self.assertIn("not a catalog artifact", err)
        self.assertIn("cannot be represented", err)
        self.assertIn("was not written", err)

    def test_wrong_catalog_pick_is_recorded_and_validates(self) -> None:
        before = self._seed_prior_baseline()
        cases = _cases()
        case = next(case for case in cases if case["must_pick"] == ["none"])
        stub = self.make_stub(mode="other_artifact", fail_case=case["id"])
        code, _out, err = self.run_main("--record", "--force", stub=stub)
        self.assertEqual(code, 1, err)
        self.assertIn("wrote", err)
        self.assertNotEqual(self.baseline.read_bytes(), before)
        record = json.loads(self.baseline.read_text(encoding="utf-8"))
        row = next(entry for entry in record["per_case"]
                   if entry["id"] == case["id"])
        self.assertFalse(row["passed"])
        self.assertNotEqual(row["pick"], "none")
        self.assertEqual(record["passed"], len(cases) - 1)
        self.assertEqual(gate.baseline_errors(cases, record), [])

    def test_record_without_a_baseline_creates_no_file_on_an_unrepresentable_run(self) -> None:
        failing = _cases()[0]["id"]
        for mode in ("garbage", "http500"):
            with self.subTest(mode=mode):
                stub = self.make_stub(mode=mode, fail_case=failing)
                code, _out, err = self.run_main("--record", stub=stub)
                self.assertEqual(code, 2, err)
                self.assertFalse(self.baseline.exists())
                self.assertIn(f"({failing})", err)


class JudgeUnitTests(unittest.TestCase):
    def test_chat_completions_url(self) -> None:
        self.assertEqual(judge.chat_completions_url("http://host:1/v1"),
                         "http://host:1/v1/chat/completions")
        self.assertEqual(judge.chat_completions_url("http://host:1/v1/"),
                         "http://host:1/v1/chat/completions")
        self.assertEqual(judge.chat_completions_url(
            "http://host:1/v1/chat/completions"),
            "http://host:1/v1/chat/completions")

    def test_endpoint_host_has_no_path_or_query(self) -> None:
        self.assertEqual(judge.endpoint_host("http://host:1234/v1?key=x"), "host:1234")

    def test_parse_answer(self) -> None:
        self.assertEqual(judge.parse_answer(
            {"choices": [{"message": {"content": "  verification-probes\n"}}]}),
            "verification-probes")
        for payload in ({}, {"choices": []}, {"choices": [{}]},
                        {"choices": [{"message": {"content": ""}}]},
                        {"error": "bad"}, []):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    judge.parse_answer(payload)

    def test_build_body_carries_model_and_effort(self) -> None:
        body = judge.build_body("model-name", "high", "prompt")
        self.assertEqual(body["model"], "model-name")
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertEqual(body["messages"], [{"role": "user", "content": "prompt"}])

    def test_route_questions_and_chat_url(self) -> None:
        self.assertEqual(judge.chat_completions_url("http://host:1/v1"),
                         "http://host:1/v1/chat/completions")
        self.assertEqual(judge.chat_completions_url("http://host:1/v1/"),
                         "http://host:1/v1/chat/completions")
        question = judge.route_questions(["verification-probes", "none"])[0]
        self.assertEqual((question["name"], question["type"]), ("route", "choice"))
        self.assertEqual([choice["value"] for choice in question["choices"]],
                         ["verification-probes", "none"])


class BaselineGateTests(unittest.TestCase):
    def setUp(self) -> None:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=ARTIFACTS))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cases = _cases()

    def record(self, **changes) -> dict:
        record = {
            "case_count": len(self.cases),
            "model": "stub-model",
            "effort": "low",
            "passed": len(self.cases),
            "total": len(self.cases),
            "judge_endpoint_host": "127.0.0.1:1",
            "generated_at": "2026-11-11T00:00:00Z",
            "per_case": [{"id": case["id"], "pick": case["must_pick"][0],
                          "passed": True} for case in self.cases],
        }
        record.update(changes)
        return record

    def errors(self, **changes) -> list[str]:
        return gate.baseline_errors(self.cases, self.record(**changes))

    def test_unknown_id(self) -> None:
        per_case = self.record()["per_case"]
        per_case[0] = {**per_case[0], "id": "not-a-case"}
        errors = self.errors(per_case=per_case)
        self.assertTrue(any("not in trigger-cases.json" in error for error in errors), errors)

    def test_duplicate_id(self) -> None:
        per_case = self.record()["per_case"]
        per_case[1] = {**per_case[1], "id": per_case[0]["id"]}
        errors = self.errors(per_case=per_case)
        self.assertTrue(any("duplicate id" in error for error in errors), errors)

    def test_case_count_must_match_the_suite(self) -> None:
        errors = self.errors(case_count=3)
        self.assertTrue(any("current case count" in error for error in errors), errors)

    def test_total_and_row_count_must_match_case_count(self) -> None:
        errors = self.errors(total=len(self.cases) - 1)
        self.assertTrue(any("total" in error and "case_count" in error for error in errors),
                        errors)
        per_case = self.record()["per_case"][:-1]
        errors = self.errors(per_case=per_case)
        self.assertTrue(any("per_case has" in error for error in errors), errors)

    def test_passed_rows_must_be_booleans(self) -> None:
        per_case = self.record()["per_case"]
        per_case[0] = {**per_case[0], "passed": 1}
        errors = self.errors(per_case=per_case)
        self.assertTrue(any("passed must be a boolean" in error for error in errors), errors)

    def test_retargeted_case_invalidates_the_recorded_flag(self) -> None:
        record = self.record()
        cases = _cases()
        cases[0] = {**cases[0], "must_pick": ["gdd"]}
        errors = gate.baseline_errors(cases, record, gate._catalog_names())
        self.assertTrue(errors, "a case retargeted after recording must invalidate the baseline")
        message = next(error for error in errors if cases[0]["id"] in error)
        self.assertIn(repr(record["per_case"][0]["pick"]), message)
        self.assertIn("recomputes to passed=False", message)
        self.assertIn("passed=True", message)
        self.assertIn("define-goal", message)

    def test_pick_must_name_a_catalog_artifact(self) -> None:
        per_case = self.record()["per_case"]
        per_case[0] = {**per_case[0], "pick": "no-such-artifact", "passed": False}
        record = self.record(per_case=per_case, passed=len(self.cases) - 1)
        errors = gate.baseline_errors(self.cases, record, gate._catalog_names())
        self.assertTrue(any("not a catalog artifact" in error for error in errors), errors)

    def test_committed_baseline_matches_the_current_cases_when_present(self) -> None:
        record = gate.load_baseline(BASELINE)
        if record is not None:
            self.assertEqual(gate.baseline_errors(_cases(), record, gate._catalog_names()), [])

    def test_missing_field(self) -> None:
        record = self.record()
        del record["model"]
        errors = gate.baseline_errors(self.cases, record)
        self.assertTrue(any("missing keys" in error for error in errors), errors)

    def test_unreadable_and_non_object_records(self) -> None:
        bad = self.tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            gate.load_baseline(bad)
        self.assertIn("unreadable", str(caught.exception))
        array = self.tmp / "array.json"
        array.write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            gate.load_baseline(array)
        self.assertIn("expected a JSON object", str(caught.exception))

    def test_main_reports_absent_consistent_and_broken_baselines(self) -> None:
        def run(path: Path) -> tuple[int, str, str]:
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.object(gate, "BASELINE", path), \
                    contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                code = gate.main()
            return code, stdout.getvalue(), stderr.getvalue()

        code, out, err = run(self.tmp / "absent.json")
        self.assertEqual(code, 0, err)
        self.assertIn("no baseline recorded yet", out)

        valid = self.tmp / "valid.json"
        valid.write_text(json.dumps(self.record()), encoding="utf-8")
        code, out, err = run(valid)
        self.assertEqual(code, 0, err)
        self.assertIn("baseline consistent", out)

        broken = self.tmp / "broken.json"
        for passed in (0, len(self.cases) - 1):
            with self.subTest(passed=passed):
                broken.write_text(json.dumps(self.record(passed=passed)), encoding="utf-8")
                code, _out, err = run(broken)
                self.assertEqual(code, 1)
                self.assertIn("sum(per_case.passed)", err)


class CombinedCatalogTests(unittest.TestCase):
    BASE_SKILLS = {
        "core-design",
        "define-goal",
        "gdd",
        "hoa-skill-create",
        "spec-convergence",
        "verification-probes",
    }

    def test_full_visible_hoa_coverage_and_zero_repo_only_targets(self) -> None:
        data = json.loads(CASES.read_text(encoding="utf-8"))
        errors, catalog = gate.validate_cases(data, root=ROOT, include_external=True)
        self.assertEqual(errors, [])

        visible_hoa = gate.visible_routable_hoa_skill_names(root=ROOT)
        self.assertEqual(visible_hoa, self.BASE_SKILLS)
        hidden_hoa = gate.hidden_hoa_skill_names(root=ROOT)
        self.assertEqual(len(hidden_hoa), 38)
        self.assertTrue(visible_hoa.isdisjoint(hidden_hoa))
        picked = {case["must_pick"][0] for case in data["cases"]}
        self.assertEqual(sorted(visible_hoa - picked), [])
        self.assertTrue(picked.isdisjoint(hidden_hoa))

        repo_only = gate.repo_only_artifact_names(root=ROOT)
        self.assertTrue(repo_only, "expected repo-only library docs to exist in repo")
        self.assertTrue(catalog.isdisjoint(repo_only))
        for case in data["cases"]:
            self.assertNotIn(case["must_pick"][0], repo_only)
            self.assertTrue(set(case["distractors"]).isdisjoint(repo_only))

    def test_top_live_overlap_pairs_have_bidirectional_disambiguation(self) -> None:
        cases = _cases()
        pairs = (
            ("spec-convergence", "grilling"),
            ("hoa-skill-create", "writing-for-agents"),
        )
        for left, right in pairs:
            with self.subTest(pair=(left, right)):
                has_left = any(
                    case["must_pick"] == [left] and right in case["distractors"] for case in cases
                )
                has_right = any(
                    case["must_pick"] == [right] and left in case["distractors"] for case in cases
                )
                self.assertTrue(has_left, f"missing disambiguation case: must_pick={left}, distractor={right}")
                self.assertTrue(has_right, f"missing disambiguation case: must_pick={right}, distractor={left}")

    def test_hidden_skills_may_be_distractors_but_never_must_pick(self) -> None:
        data = json.loads(CASES.read_text(encoding="utf-8"))
        hidden_hoa = gate.hidden_hoa_skill_names(root=ROOT)
        self.assertTrue(hidden_hoa)
        has_hidden_distractor = any(
            set(case["distractors"]) & hidden_hoa for case in data["cases"]
        )
        self.assertTrue(
            has_hidden_distractor,
            "expected hidden HOA skills to remain usable as distractors",
        )
        base_case = next(
            case for case in data["cases"] if case["must_pick"] == ["verification-probes"]
        )
        bad = {
            **data,
            "cases": [
                *data["cases"],
                {
                    **base_case,
                    "id": "bad-hidden-must-pick",
                    "must_pick": [sorted(hidden_hoa)[0]],
                },
            ],
        }
        errors, _ = gate.validate_cases(bad, root=ROOT, include_external=True)
        self.assertTrue(
            any("hidden skill" in error and "bad-hidden-must-pick" in error for error in errors),
            errors,
        )

    def test_combined_catalog_toggle_and_negative_validators(self) -> None:
        combined_names = {name for name, _, _ in judge.visible_catalog_rows(include_external=True)}
        hoa_only_names = {name for name, _, _ in judge.visible_catalog_rows(include_external=False)}
        for ext in ("grilling", "writing-for-agents", "ce-optimize", "ce-code-review"):
            self.assertIn(ext, combined_names)
            self.assertNotIn(ext, hoa_only_names)

        # Missing a visible HOA skill must fail coverage validation.
        data = json.loads(CASES.read_text(encoding="utf-8"))
        trimmed = {
            **data,
            "cases": [c for c in data["cases"] if c["must_pick"] != ["verification-probes"]],
        }
        errors, _ = gate.validate_cases(trimmed, root=ROOT, include_external=True)
        self.assertTrue(
            any("uncovered visible HOA skills" in e and "verification-probes" in e for e in errors),
            errors,
        )

        # A repo-only target in must_pick or distractors must be rejected.
        bad = {
            **data,
            "cases": [
                *data["cases"],
                {
                    "id": "bad-repo-only",
                    "request": "Use a repo-only doc.",
                    "must_pick": ["adopt-a-pattern"],
                    "distractors": ["typed-verification-gates"],
                },
            ],
        }
        errors, _ = gate.validate_cases(bad, root=ROOT, include_external=True)
        self.assertTrue(any("repo-only library doc" in e for e in errors), errors)
        self.assertTrue(any("distractors name repo-only library docs" in e for e in errors), errors)

    def test_hoa_only_mode_filters_external_cases_and_blocks_record(self) -> None:
        cases = _cases()
        hoa_names = {name for name, _, _ in judge.visible_catalog_rows(include_external=False)}
        eligible, skipped = gate.filter_cases_for_catalog(cases, hoa_names)
        self.assertTrue(skipped, "expected at least one external-target case to be skipped in HOA-only mode")
        self.assertEqual(len(eligible) + len(skipped), len(cases))
        self.assertTrue(any(case["must_pick"] == [gate.NO_MATCH] for case in eligible))
        for case in eligible:
            self.assertTrue(case["must_pick"][0] == gate.NO_MATCH or case["must_pick"][0] in hoa_names)
        for case in skipped:
            self.assertNotIn(case["must_pick"][0], hoa_names)
            self.assertNotEqual(case["must_pick"][0], gate.NO_MATCH)

        stub = Stub()
        self.addCleanup(stub.close)
        tmp = Path(tempfile.mkdtemp(dir=ARTIFACTS))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp),
            "XDG_CONFIG_HOME": str(tmp / "xdg"),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8",
        }
        for key in ("SYSTEMROOT", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
        if os.name == "nt":
            for key in ("PYTHONPATH", "NOWINDOW_GUARD_LOG"):
                if key in os.environ:
                    env[key] = os.environ[key]

        # HOA-only judge run skips external-target cases and passes cleanly.
        result = subprocess.run(
            [
                sys.executable,
                str(JUDGE),
                "--no-include-external",
                "--json",
                "--base-url",
                stub.base_url,
                "--model",
                "stub-model",
            ],
            cwd=ROOT,
            env=env,
            text=True,
            encoding="utf-8",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["total"], len(eligible))
        self.assertEqual(payload["passed"], len(eligible))
        self.assertIn(f"skipped {len(skipped)} external-target case(s)", result.stderr)
        returned_ids = {row["id"] for row in payload["results"]}
        self.assertTrue(returned_ids.isdisjoint({case["id"] for case in skipped}))

        # --record with --no-include-external must fail fast without sending requests or touching baseline.
        before_requests = len(stub.requests)
        rec = subprocess.run(
            [
                sys.executable,
                str(JUDGE),
                "--record",
                "--no-include-external",
                "--base-url",
                stub.base_url,
                "--model",
                "stub-model",
            ],
            cwd=ROOT,
            env=env,
            text=True,
            encoding="utf-8",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertEqual(rec.returncode, 2, rec.stderr)
        self.assertIn("--no-include-external", rec.stderr)
        self.assertEqual(len(stub.requests), before_requests)

    def test_static_run_trigger_evals_hoa_only_filters_external_cases_and_exits_zero(self) -> None:
        cases = _cases()
        hoa_names = {name for name, _, _ in judge.visible_catalog_rows(include_external=False)}
        eligible, skipped = gate.filter_cases_for_catalog(cases, hoa_names)
        self.assertTrue(skipped, "expected external-target cases to exist in trigger-cases.json")

        data = json.loads(CASES.read_text(encoding="utf-8"))
        errors, catalog = gate.validate_cases(data, root=ROOT, include_external=False)
        self.assertEqual(errors, [])
        self.assertEqual(catalog, hoa_names)

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = gate.main(["--no-include-external"])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn(f"PASS: {len(eligible)} trigger cases valid", stdout.getvalue())
        self.assertIn(f"skipped {len(skipped)} external-target case(s)", stderr.getvalue())

        # Unknown non-external distractors must still be rejected in HOA-only mode.
        bad = {
            **data,
            "cases": [{**eligible[0], "distractors": ["totally-unknown-skill"]}],
        }
        bad_errors, _ = gate.validate_cases(bad, root=ROOT, include_external=False, require_full_hoa_coverage=False)
        self.assertTrue(any("totally-unknown-skill" in err for err in bad_errors), bad_errors)

    def test_hoa_only_validation_rejects_unknown_missing_and_unhashable_must_pick(self) -> None:
        data = json.loads(CASES.read_text(encoding="utf-8"))
        base = data["cases"][0]
        cases = (
            ("unknown", [{**base, "id": "bad-unknown", "must_pick": ["no-such-skill-xyz"]}], "unknown/non-visible"),
            ("missing", [{k: v for k, v in base.items() if k != "must_pick"}], "missing keys"),
            ("unhashable-list", [{**base, "id": "bad-list", "must_pick": [["nested"]]}], "must_pick must contain"),
            ("unhashable-dict", [{**base, "id": "bad-dict", "must_pick": [{"x": 1}]}], "must_pick must contain"),
        )
        tmp_dir = Path(tempfile.mkdtemp(dir=ARTIFACTS))
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        for label, bad_cases, expected_msg in cases:
            with self.subTest(label=label):
                payload = {**data, "cases": [*data["cases"], *bad_cases]}
                errors, _ = gate.validate_cases(payload, root=ROOT, include_external=False)
                self.assertTrue(any(expected_msg in e for e in errors), errors)
                (tmp_dir / "trigger-cases.json").write_text(json.dumps(payload), encoding="utf-8")
                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.object(gate, "EVALS", tmp_dir), \
                        contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = gate.main(["--no-include-external"])
                self.assertEqual(code, 1, stderr.getvalue())
                self.assertIn(expected_msg, stderr.getvalue())
        # filter_cases_for_catalog also tolerates unhashable must_pick entries without TypeError.
        eligible, skipped = gate.filter_cases_for_catalog(
            [{"id": "u", "must_pick": [["nested"], {"x": 1}]}], {"verification-probes"}
        )
        self.assertEqual(eligible, [])
        self.assertEqual(len(skipped), 1)

    def test_frontmatter_parser_accepts_trailing_spaces_and_tabs_when_enabled(self) -> None:
        text = "---  \t\nname: demo\ndescription: Handles trailing delimiter whitespace.\n---\t  \n# Body\n"
        _, fields = judge.sm.parse_frontmatter(text, allow_bom=True, allow_trailing_whitespace=True)
        self.assertEqual(fields["name"], "demo")
        self.assertEqual(fields["description"], "Handles trailing delimiter whitespace.")
        with self.assertRaises(ValueError):
            judge.sm.parse_frontmatter(text, allow_bom=True)


if __name__ == "__main__":
    unittest.main()
