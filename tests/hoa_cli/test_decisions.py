import io
import json
import os
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hoa_cli import config
from hoa_cli.cli import main
from hoa_cli.config import ConfigError, EndpointNotConfigured, resolve_endpoint
from hoa_cli.decisions.responses import is_blocked_error, is_refusal


def questions():
    return [
        {"name": "flag", "type": "predicate", "instructions": "Does the state carry the marker?"},
        {"name": "kind", "type": "choice", "instructions": "Classify the state.",
         "choices": [{"value": "routine", "description": "Ordinary work"},
                     {"value": "workflow", "description": "Process change"}]},
        {"name": "strength", "type": "score", "instructions": "Rate the evidence.",
         "levels": [{"label": "none"}, {"label": "low", "description": "Thin"},
                    {"label": "medium"}, {"label": "high"}]},
    ]


class WireHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append({"path": self.path, "body": body,
                                     "authorization": self.headers.get("Authorization"),
                                     "api_key": self.headers.get("x-goog-api-key")})
        if self.path.endswith("/systemone"):
            self._named(body, "state")
        elif self.path.endswith("/decisions") and isinstance(body.get("questions"), dict):
            self._named(body, "input")
        elif self.path.endswith("/decisions"):
            self._openai(body)
        else:
            self._send(404, {"error": "unknown path"})

    def _named(self, body, state_field):
        text = body[state_field]
        if "blocked" in text:
            self._send(400, {"error": {"code": "safety",
                                       "message": "Request blocked due to safety violations."}})
            return
        positive = "positive" in text
        answers = {}
        for name, question in body["questions"].items():
            kind = question["type"]
            if kind == "noul":
                answers[name] = {"type": "noul", "noul": 0.9 if positive else 0.1, "confidence": 0.9}
            elif kind == "choice":
                options = list(question["criteria"])
                chosen = "workflow" if positive and "workflow" in options else options[0]
                others = [option for option in options if option != chosen]
                answers[name] = {"type": "choice", "choice": chosen, "confidence": 0.8,
                                 "probabilities": {option: (0.8 if option == chosen else 0.2 / max(len(others), 1))
                                                   for option in options}}
            else:
                levels = question["criteria"]
                score = 2.4 if positive else 0.0
                top = round(score)
                answers[name] = {"type": "score", "score": score, "confidence": 0.7,
                                 "legend": {str(index): level for index, level in enumerate(levels)},
                                 "probabilities": {str(index): (0.7 if index == top else 0.3 / max(len(levels) - 1, 1))
                                                   for index in range(len(levels))}}
        usage = ({"total_input_tokens": 120, "total_output_tokens": 0}
                 if self.path.startswith("/v1beta") else {"input_tokens": 120, "output_tokens": 0})
        self._send(200, {"model": body["model"], "answers": answers, "usage": usage})

    def _openai(self, body):
        answers = []
        for question in body["questions"]:
            if question["type"] == "predicate":
                answers.append({"name": question["name"], "type": "predicate", "probability": 0.9})
            elif question["type"] == "choice":
                choice = question["choices"][0]["value"]
                answers.append({"name": question["name"], "type": "choice", "choice": choice,
                                "confidence": 0.8,
                                "probabilities": [{"value": choice, "probability": 0.8}]})
            else:
                level = question["levels"][0]["label"]
                answers.append({"name": question["name"], "type": "score", "score": 0,
                                "confidence": 0.8,
                                "probabilities": [{"label": level, "probability": 0.8}]})
        self._send(200, {"model": body["model"], "answers": answers,
                         "usage": {"input_tokens": 10, "output_tokens": 0}})

    def _send(self, status, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class DecisionsBackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), WireHandler))
        cls.server.requests = []
        thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.server.shutdown)
        cls.port = cls.server.server_port

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        prev_cwd = os.getcwd()
        workdir = self.root / "cwd"
        workdir.mkdir()
        os.chdir(workdir)
        self.addCleanup(os.chdir, prev_cwd)
        prefixes = ("HOA_", "RUBRIC_JUDGE_", "RUBRIC_TUNE_", "EVALS_", "GHC_DECISIONS_",
                    "SESSION_HISTORY_MINING_", "RUBRIC_HILLCLIMB_",
                    "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "TYPESAFE_API_KEY")
        env = {key: value for key, value in os.environ.items() if not key.startswith(prefixes)}
        self.enterContext(patch.dict(os.environ, {**env, "XDG_CONFIG_HOME": str(self.root / "config")}, clear=True))
        self.server.requests.clear()
        self.rubrics = self.root / "presets.json"
        self.rubrics.write_text(json.dumps({"presets": {"fixture": {"questions": questions()}}}), encoding="utf-8")

    def invoke(self, *args, status=0, raw=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(arg) for arg in args])
        self.assertEqual(code, status, err.getvalue())
        return (out.getvalue(), err.getvalue()) if raw else json.loads(out.getvalue())

    def decide(self, *args, status=0):
        return self.invoke("decide", "--rubrics-file", self.rubrics, "--preset", "fixture", *args, status=status)

    def test_gemini_decisions_payload_answers_and_safety_refusal(self):
        env = {"HOA_RUBRIC_JUDGE_API_KEY": "gemini-secret"}
        with patch.dict(os.environ, env):
            result = self.decide("--base-url", f"http://127.0.0.1:{self.port}/v1beta",
                                 "--model", "gemini-decision-1", "--api", "gemini-decisions",
                                 "--state", "positive marker")
            refusal = self.decide("--base-url", f"http://127.0.0.1:{self.port}",
                                  "--model", "gemini-decision-1", "--api", "gemini-decisions",
                                  "--state", "blocked marker")
        route, posted, token = self.server.requests[0]["path"], self.server.requests[0]["body"], \
            self.server.requests[0]["api_key"]
        self.assertEqual((route, token), ("/v1beta/decisions", "gemini-secret"))
        self.assertIsNone(self.server.requests[0]["authorization"])
        self.assertEqual(posted["input"], "positive marker")
        self.assertEqual(posted["questions"]["flag"], {"type": "noul", "instructions": questions()[0]["instructions"]})
        self.assertEqual(posted["questions"]["kind"]["criteria"], {"routine": "Ordinary work",
                                                                   "workflow": "Process change"})
        self.assertEqual(posted["questions"]["strength"]["criteria"], ["none", "low: Thin", "medium", "high"])
        self.assertEqual(result["answers"]["flag"], {"type": "predicate", "value": True, "probability": 0.9})
        self.assertEqual(result["answers"]["kind"]["value"], "workflow")
        self.assertEqual(result["answers"]["kind"]["probabilities"], {"routine": 0.2, "workflow": 0.8})
        self.assertEqual(result["answers"]["strength"]["value"], 2.4)
        self.assertEqual(result["answers"]["strength"]["top_label"], "medium")
        self.assertEqual({label: round(value, 6)
                          for label, value in result["answers"]["strength"]["probabilities"].items()},
                         {"none": 0.1, "low": 0.1, "medium": 0.7, "high": 0.1})
        self.assertEqual(result["usage"], {"input_tokens": 120, "output_tokens": 0})
        self.assertEqual(self.server.requests[1]["path"], "/v1beta/decisions")
        self.assertEqual({answer["type"] for answer in refusal["answers"].values()}, {"refusal"})
        self.assertTrue(is_blocked_error({"code": "safety"}))
        self.assertFalse(is_refusal({"reason": "safety"}))
        self.assertFalse(is_refusal({"code": ["not", "hashable"]}))
        self.assertTrue(is_refusal("refusal"))

    def test_systemone_payload_answers_and_bearer(self):
        env = {"HOA_RUBRIC_JUDGE_API_KEY": "typesafe-secret"}
        with patch.dict(os.environ, env):
            result = self.decide("--base-url", f"http://127.0.0.1:{self.port}/v1",
                                 "--model", "jev-latest", "--api", "systemone",
                                 "--state-file", self.write_state())
        request = self.server.requests[0]
        self.assertEqual((request["path"], request["authorization"]), ("/v1/systemone", "Bearer typesafe-secret"))
        self.assertEqual(json.loads(request["body"]["state"]), {"marker": "positive"})
        self.assertEqual(request["body"]["questions"]["flag"]["type"], "noul")
        self.assertEqual(result["answers"]["flag"]["probability"], 0.9)
        self.assertEqual(result["answers"]["kind"]["confidence"], 0.8)
        self.assertEqual(result["answers"]["strength"]["top_label"], "medium")
        self.assertEqual(result["usage"], {"input_tokens": 120, "output_tokens": 0})

    def write_state(self):
        path = self.root / "state.json"
        path.write_text('{"marker": "positive"}', encoding="utf-8")
        return path

    def test_cloud_endpoints_require_a_key_and_loopback_does_not(self):
        endpoint = resolve_endpoint("rubric-judge", flag_base_url=f"http://127.0.0.1:{self.port}/v1",
                                    flag_model="fixture", env={}, repo_root=False)
        self.assertIsNone(endpoint.api_key)
        with self.assertRaisesRegex(ConfigError, "HOA_RUBRIC_JUDGE_API_KEY"):
            resolve_endpoint("rubric-judge", flag_base_url="https://example.test/v1", flag_model="fixture",
                             env={}, repo_root=False)
        with self.assertRaisesRegex(ConfigError, "OPENAI_API_KEY"):
            resolve_endpoint("rubric-judge", flag_provider="openai", env={}, repo_root=False)
        endpoint = resolve_endpoint("rubric-judge", flag_provider="openai",
                                    env={"OPENAI_API_KEY": "provider-key"}, repo_root=False)
        self.assertEqual((endpoint.api_key, endpoint.api, endpoint.model),
                         ("provider-key", "decisions", "gpt-6-luna"))
        self.assertNotIn("provider-key", repr(endpoint))

    def test_provider_defaults_and_explicit_overrides(self):
        env = {"OPENAI_API_KEY": "provider-key"}
        endpoint = resolve_endpoint("rubric-judge", flag_provider="openai", env=env, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.api, endpoint.model, endpoint.api_key),
                         ("https://api.openai.com/v1", "decisions", "gpt-6-luna", "provider-key"))
        self.assertEqual(endpoint.sources["base_url"].source, "provider")
        self.assertEqual(endpoint.sources["api_key"].detail, "OPENAI_API_KEY")

        endpoint = resolve_endpoint("rubric-judge", flag_provider="openai",
                                    flag_base_url="https://override.test/v1", flag_api="chat-completions",
                                    flag_model="override-model", flag_api_key="explicit-key", env=env,
                                    repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.api, endpoint.model, endpoint.api_key),
                         ("https://override.test/v1", "chat-completions", "override-model", "explicit-key"))
        self.assertEqual(endpoint.sources["api_key"].source, "flag")

        endpoint = resolve_endpoint("rubric-judge", flag_provider="gemini",
                                    env={"GOOGLE_API_KEY": "google-key"}, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.api, endpoint.model),
                         ("https://generativelanguage.googleapis.com/v1beta",
                          "gemini-decisions", "gemini-decision-1"))
        endpoint = resolve_endpoint("rubric-judge", flag_provider="typesafe",
                                    env={"TYPESAFE_API_KEY": "ts-key"}, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.api, endpoint.model),
                         ("https://api.typesafe.ai/v1", "systemone", "jev-latest"))
        with self.assertRaisesRegex(ConfigError, "provider must be one of"):
            resolve_endpoint("rubric-judge", flag_provider="nope", env=env, repo_root=False)
        with self.assertRaisesRegex(ConfigError, "HOA_RUBRIC_JUDGE_API_KEY"):
            resolve_endpoint("rubric-judge", flag_provider="openai",
                             flag_base_url="https://proxy.example/v1", flag_model="proxy-model",
                             env=env, repo_root=False)

    def test_shared_decision_scope_and_skill_fallbacks(self):
        shared = self.root / "hoa" / "decision.toml"
        shared.parent.mkdir(parents=True)
        shared.write_text('base_url = "http://127.0.0.1:9/v1"\nmodel = "shared-model"\n', encoding="utf-8")
        endpoint = resolve_endpoint("rubric-judge", env={}, root=self.root, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.model, endpoint.sources["model"].detail),
                         ("http://127.0.0.1:9/v1", "shared-model", str(shared)))
        endpoint = resolve_endpoint("rubric-judge",
                                    env={"HOA_DECISION_BASE_URL": "http://127.0.0.1:6/v1",
                                         "HOA_DECISION_MODEL": "shared-env-model"}, root=self.root,
                                    repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.model, endpoint.sources["model"].detail),
                         ("http://127.0.0.1:6/v1", "shared-env-model", "HOA_DECISION_MODEL"))
        endpoint = resolve_endpoint("rubric-tune",
                                    env={"HOA_RUBRIC_JUDGE_BASE_URL": "http://127.0.0.1:8/v1",
                                         "HOA_RUBRIC_JUDGE_MODEL": "judge-model"}, root=self.root,
                                    fallback_prefixes=("HOA_RUBRIC_JUDGE",), repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.model), ("http://127.0.0.1:8/v1", "judge-model"))
        endpoint = resolve_endpoint("hoa-practice-mine",
                                    env={"HOA_PRACTICE_MINE_BASE_URL": "http://127.0.0.1:7/v1",
                                         "HOA_PRACTICE_MINE_MODEL": "mine-model",
                                         "HOA_DECISION_BASE_URL": "http://127.0.0.1:9/v1",
                                         "HOA_DECISION_MODEL": "shared-model"}, root=self.root,
                                    shared=False, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.model), ("http://127.0.0.1:7/v1", "mine-model"))
        with self.assertRaises(EndpointNotConfigured):
            resolve_endpoint("hoa-practice-mine", env={"HOA_DECISION_BASE_URL": "http://127.0.0.1:9/v1",
                                                       "HOA_DECISION_MODEL": "shared-model"},
                             root=self.root, shared=False, repo_root=False)
        self.assertEqual(config.env_name("hoa-practice-mine", "base_url"), "HOA_PRACTICE_MINE_BASE_URL")
        self.assertEqual(config.env_name("evals", "base_url"), "HOA_EVALS_BASE_URL")

    def test_if_configured_skips_only_an_unconfigured_endpoint(self):
        skip = self.invoke("decide", "--if-configured", "--rubrics-file", self.rubrics,
                           "--preset", "fixture", "--state", "text")
        self.assertTrue(skip["skipped"])
        self.invoke("decide", "--if-configured", "--rubrics-file", self.rubrics, "--preset", "fixture",
                    "--state", "text", "--base-url", "https://example.test/v1", "--model", "fixture",
                    status=2, raw=True)

    def test_provider_shortcut_outranks_shared_defaults(self):
        shared = self.root / "hoa" / "decision.toml"
        shared.parent.mkdir(parents=True)
        shared.write_text('base_url = "http://127.0.0.1:9/v1"\nmodel = "shared-model"\n', encoding="utf-8")
        endpoint = resolve_endpoint("rubric-judge", flag_provider="gemini",
                                    env={"GEMINI_API_KEY": "gemini-key",
                                         "HOA_DECISION_BASE_URL": "http://127.0.0.1:9/v1",
                                         "HOA_DECISION_MODEL": "shared-model"}, root=self.root,
                                    repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.model, endpoint.api, endpoint.api_key),
                         ("https://generativelanguage.googleapis.com/v1beta",
                          "gemini-decision-1", "gemini-decisions", "gemini-key"))
        self.assertEqual(endpoint.sources["base_url"].source, "provider")
        endpoint = resolve_endpoint("rubric-judge", flag_provider="gemini",
                                    flag_base_url="http://127.0.0.1:5/v1",
                                    env={"GEMINI_API_KEY": "gemini-key"}, root=self.root, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.api_key), ("http://127.0.0.1:5/v1", None))
        self.assertEqual(endpoint.sources["base_url"].source, "flag")
        self.assertEqual(endpoint.sources["api_key"].source, "none")
        with self.assertRaisesRegex(ConfigError, "HOA_RUBRIC_JUDGE_API_KEY"):
            resolve_endpoint("rubric-judge", flag_provider="gemini",
                             flag_base_url="https://proxy.example/v1", flag_model="proxy-model",
                             env={"GEMINI_API_KEY": "gemini-key"}, root=self.root, repo_root=False)
        with self.assertRaises(ConfigError):
            resolve_endpoint("rubric-judge", flag_provider="gemini",
                             env={"HOA_DECISION_API_KEY": "shared-key"}, root=self.root, repo_root=False)
        shared.write_text('provider = "openai"\nbase_url = "http://127.0.0.1:4/v1"\nmodel = "file-model"\n',
                          encoding="utf-8")
        endpoint = resolve_endpoint("rubric-judge", env={}, root=self.root, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.model, endpoint.sources["base_url"].source),
                         ("http://127.0.0.1:4/v1", "file-model", "config"))
        shared.write_text('provider = "openai"\napi_key = "shared-file-key"\n', encoding="utf-8")
        endpoint = resolve_endpoint("rubric-judge", env={}, root=self.root, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.api_key), ("https://api.openai.com/v1", "shared-file-key"))
        shared.write_text('provider = "openai"\napi_key = "shared-file-key"\nbase_url = "https://gw.example/v1"\n',
                          encoding="utf-8")
        endpoint = resolve_endpoint("rubric-judge", env={}, root=self.root, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.api_key, endpoint.sources["base_url"].source),
                         ("https://gw.example/v1", "shared-file-key", "config"))
        shared.write_text('base_url = "http://127.0.0.1:9/v1"\nmodel = "shared-model"\n', encoding="utf-8")
        endpoint = resolve_endpoint("rubric-judge", flag_provider="openai",
                                    env={"HOA_RUBRIC_JUDGE_BASE_URL": "http://127.0.0.1:1/v1",
                                         "HOA_RUBRIC_JUDGE_MODEL": "skill-model",
                                         "OPENAI_API_KEY": "provider-key"}, root=self.root, repo_root=False)
        self.assertEqual((endpoint.base_url, endpoint.model, endpoint.api_key),
                         ("http://127.0.0.1:1/v1", "skill-model", None))
        endpoint = resolve_endpoint("rubric-judge", flag_provider="gemini",
                                    env={"HOA_RUBRIC_JUDGE_API_KEY": "skill-key",
                                         "GEMINI_API_KEY": "gemini-key"}, root=self.root, repo_root=False)
        self.assertEqual(endpoint.api_key, "skill-key")
        endpoint = resolve_endpoint("rubric-judge", flag_provider="openai",
                                    env={"OPENAI_API_KEY": "provider-key",
                                         "HOA_RUBRIC_JUDGE_WORKERS": "7",
                                         "HOA_RUBRIC_JUDGE_EFFORT": "high"}, root=self.root, repo_root=False)
        self.assertEqual((endpoint.workers, endpoint.effort), (7, "high"))

    def test_legacy_aliases_are_gone(self):
        for skill, prefixes in (
            ("rubric-judge", ("GHC_DECISIONS", "RUBRIC_JUDGE", "EVALS")),
            ("rubric-tune", ("RUBRIC_HILLCLIMB", "RUBRIC_TUNE", "EVALS")),
            ("hoa-practice-mine", ("SESSION_HISTORY_MINING",)),
        ):
            for prefix in prefixes:
                with self.subTest(skill=skill, prefix=prefix), self.assertRaises(EndpointNotConfigured):
                    resolve_endpoint(skill, env={f"{prefix}_BASE_URL": "http://127.0.0.1:1/v1",
                                                 f"{prefix}_MODEL": "legacy"}, root=self.root,
                                     shared=skill != "hoa-practice-mine",
                                     fallback_prefixes=("HOA_RUBRIC_JUDGE",) if skill == "rubric-tune" else (),
                                     repo_root=False)
        with self.assertRaises(EndpointNotConfigured):
            resolve_endpoint("rubric-judge", env={"RUBRIC_JUDGE_BASE_URL": "http://127.0.0.1:1/v1"},
                             root=self.root, repo_root=False)

    def test_check_reports_provenance_without_secrets_and_can_probe(self):
        env = {"HOA_RUBRIC_JUDGE_API_KEY": "secret-value"}
        with patch.dict(os.environ, env):
            stdout, _ = self.invoke("decide", "--check", "--provider", "openai",
                                    "--base-url", f"http://127.0.0.1:{self.port}/v1",
                                    "--model", "probe-model", raw=True)
        report = json.loads(stdout)
        self.assertTrue(report["ok"])
        self.assertNotIn("secret-value", stdout)
        provenance = report["provenance"]
        self.assertEqual(provenance["provider"], {"source": "flag", "value": "openai"})
        self.assertEqual(provenance["api"], {"source": "provider", "detail": "openai", "value": "decisions"})
        self.assertEqual(provenance["api_key"], {"source": "env", "detail": "HOA_RUBRIC_JUDGE_API_KEY"})
        self.assertEqual(self.server.requests, [])

        with patch.dict(os.environ, env):
            report = self.invoke("decide", "--check", "--probe", "--provider", "openai",
                                 "--base-url", f"http://127.0.0.1:{self.port}/v1",
                                 "--model", "probe-model")
        self.assertEqual(self.server.requests[0]["path"], "/v1/decisions")
        self.assertEqual(self.server.requests[0]["body"]["questions"][0]["type"], "predicate")
        self.assertEqual(report["probe"]["answers"]["probe"]["value"], True)
        self.assertIsInstance(report["probe"]["elapsed_ms"], (int, float))

        with patch.dict(os.environ, {"OPENAI_API_KEY": "vendor-only"}):
            report = self.invoke("decide", "--check", "--provider", "openai",
                                 "--base-url", f"http://127.0.0.1:{self.port}/v1",
                                 "--model", "probe-model")
        self.assertEqual(report["provenance"]["api_key"], {"source": "none"})
        with patch.dict(os.environ, {"OPENAI_API_KEY": "vendor-only"}):
            self.invoke("decide", "--check", "--dry-run", "--provider", "openai",
                        "--base-url", f"http://127.0.0.1:{self.port}/v1", "--model", "probe-model", status=0)
        self.assertEqual(len(self.server.requests), 1)
        _, err = self.invoke("decide", "--probe", status=2, raw=True)
        self.assertIn("--probe", err)

    def test_check_reports_an_actionable_configuration_error(self):
        stdout = self.invoke("decide", "--check", "--provider", "openai", status=2, raw=True)[0]
        report = json.loads(stdout)
        self.assertFalse(report["ok"])
        self.assertIn("OPENAI_API_KEY", report["error"])
        self.assertNotIn("secret", stdout)

    def test_cache_key_normalizes_endpoint_url_variants_and_shares_cache(self):
        from hoa_cli.decisions.client import _cache_key, evaluate_one

        q = questions()
        base_variants = [
            f"http://127.0.0.1:{self.port}",
            f"http://127.0.0.1:{self.port}/v1",
            f"http://127.0.0.1:{self.port}/v1/decisions",
        ]
        keys = {
            _cache_key(url, "fixture-model", "decisions", "low", q, "sample state", "ns")
            for url in base_variants
        }
        self.assertEqual(len(keys), 1)

        cache_dir = self.root / "cache"
        first = evaluate_one(base_variants[0], "fixture-model", q, "sample state", cache_dir=cache_dir)
        second = evaluate_one(base_variants[2], "fixture-model", q, "sample state", cache_dir=cache_dir)
        self.assertFalse(first.get("cached", False))
        self.assertTrue(second.get("cached", False))
        self.assertEqual(len(self.server.requests), 1)

    def test_atomic_write_retries_permission_error_and_cleans_temp_on_failure(self):
        from hoa_cli.io import atomic_write_bytes, atomic_write_text

        target = self.root / "atomic.json"
        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("simulated Windows AV lock")
            return real_replace(src, dst)

        with patch("hoa_cli.io.os.replace", side_effect=flaky_replace):
            atomic_write_text(target, '{"ok": true}\n', retries=4, retry_delay=0.0)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": true}\n')

        fail_dir = self.root / "atomic_fail"
        with (
            patch("hoa_cli.io.os.replace", side_effect=PermissionError("persistent lock")),
            self.assertRaises(PermissionError),
        ):
            atomic_write_bytes(fail_dir / "out.bin", b"data", retries=2, retry_delay=0.0)
        self.assertEqual(list(fail_dir.glob("*.tmp")), [])

    def test_rubric_guards_fail_closed_and_exclude_bools_and_validate_min_per_class(self):
        from hoa_cli.decisions.rubric import is_admitted_positive, summarize_distribution
        from hoa_cli.rubrics.mining import anchor_check

        stage = {
            "mech_question": "kind",
            "score_question": "strength",
            "routine_labels": ["routine"],
            "novel_label": "workflow",
            "survivor_min_anomaly": 0.5,
            "exclude_choices": {"gate": ["blocked"]},
            "questions": [
                *questions(),
                {"name": "anomaly_probe", "type": "predicate", "instructions": "anomaly?"},
                {
                    "name": "gate",
                    "type": "choice",
                    "instructions": "gate",
                    "choices": [{"value": "allow"}, {"value": "blocked"}],
                },
            ],
        }
        base_answers = {
            "kind": {"type": "choice", "value": "workflow"},
            "strength": {"type": "score", "value": 3},
        }
        # Missing anomaly_probe fails closed
        self.assertFalse(is_admitted_positive({**base_answers, "gate": {"value": "allow"}}, stage))
        # Missing exclude_choices guard key fails closed
        self.assertFalse(
            is_admitted_positive({**base_answers, "anomaly_probe": {"probability": 0.9}}, stage)
        )
        # All guards satisfied admits
        self.assertTrue(
            is_admitted_positive(
                {**base_answers, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
                stage,
            )
        )
        # Invalid values (NaN, inf, huge int overflow, bool, empty/undeclared choice, missing score/choice) fail closed cleanly
        for bad_answers in (
            {**base_answers, "anomaly_probe": {"probability": float("nan")}, "gate": {"value": "allow"}},
            {**base_answers, "anomaly_probe": {"probability": float("inf")}, "gate": {"value": "allow"}},
            {**base_answers, "anomaly_probe": {"probability": 10**400}, "gate": {"value": "allow"}},
            {**base_answers, "anomaly_probe": {"probability": True}, "gate": {"value": "allow"}},
            {**base_answers, "anomaly_probe": {"probability": 0.9}, "gate": {"value": ""}},
            {**base_answers, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "undeclared_gate"}},
            {**base_answers, "anomaly_probe": {"probability": 0.9}, "gate": {"value": True}},
            {**base_answers, "anomaly_probe": {"probability": 0.9}, "gate": {}},
            {"kind": {}, "strength": {"value": 3}, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
            {"kind": {"value": ""}, "strength": {"value": 3}, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
            {"kind": {"value": "undeclared_mech"}, "strength": {"value": 3}, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
            {"kind": {"value": "workflow"}, "strength": {}, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
            {"kind": {"value": "workflow"}, "strength": {"value": float("nan")}, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
            {"kind": {"value": "workflow"}, "strength": {"value": 10**400}, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
            {"kind": {"value": "workflow"}, "strength": {"value": True}, "anomaly_probe": {"probability": 0.9}, "gate": {"value": "allow"}},
        ):
            self.assertFalse(is_admitted_positive(bad_answers, stage), bad_answers)

        # summarize_distribution ignores boolean and huge-int overflow values masquerading as finite numbers
        dist = summarize_distribution(
            [
                {"ok": True, "answers": {"flag": {"probability": True}, "strength": {"score": True}}},
                {"ok": True, "answers": {"flag": {"probability": 10**400}, "strength": {"score": 10**400}}},
            ],
            predicate_question="flag",
            score_question_name="strength",
            score_max=3.0,
        )
        self.assertIsNone(dist["grid_001_fraction"])
        self.assertIsNone(dist["unique_predicate_probs"])

        # anchor_check validates min_per_class >= 1
        endpoint = resolve_endpoint("rubric-judge", flag_base_url=f"http://127.0.0.1:{self.port}/v1",
                                    flag_model="fixture", env={}, repo_root=False)
        with self.assertRaisesRegex(ValueError, "min_per_class"):
            anchor_check(stage, stage, [{"id": "a", "text": "x", "expected": True}], endpoint, min_per_class=0)

        # config_path falls back to USERPROFILE when HOME is unset
        fake_profile = self.root / "winprofile"
        self.assertEqual(
            config.config_path("rubric-judge", env={"USERPROFILE": str(fake_profile)}),
            fake_profile / ".config" / "hoa" / "skills.toml",
        )

    def test_default_workers_and_max_rps_config_resolution(self):
        from hoa_cli.decisions.client import DEFAULT_MAX_RPS, DEFAULT_WORKERS

        endpoint = resolve_endpoint(
            "rubric-judge",
            flag_base_url=f"http://127.0.0.1:{self.port}/v1",
            flag_model="fixture",
            env={},
            root=self.root,
            repo_root=False,
        )
        self.assertEqual(endpoint.workers, 6)
        self.assertEqual(DEFAULT_WORKERS, 6)
        self.assertEqual(endpoint.max_rps, DEFAULT_MAX_RPS)
        self.assertEqual(endpoint.sources["workers"].source, "default")
        self.assertEqual(endpoint.sources["max_rps"].source, "default")

        disabled = resolve_endpoint(
            "rubric-judge",
            flag_base_url=f"http://127.0.0.1:{self.port}/v1",
            flag_model="fixture",
            flag_max_rps=0,
            env={},
            root=self.root,
            repo_root=False,
        )
        self.assertIsNone(disabled.max_rps)
        self.assertEqual(disabled.sources["max_rps"].source, "flag")

        from_env = resolve_endpoint(
            "rubric-judge",
            flag_base_url=f"http://127.0.0.1:{self.port}/v1",
            flag_model="fixture",
            env={"HOA_RUBRIC_JUDGE_MAX_RPS": "2.5"},
            root=self.root,
            repo_root=False,
        )
        self.assertEqual(from_env.max_rps, 2.5)
        self.assertEqual(from_env.sources["max_rps"].detail, "HOA_RUBRIC_JUDGE_MAX_RPS")

        for bad in ("-1", "nan", "inf", "abc"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, "max_rps"):
                resolve_endpoint(
                    "rubric-judge",
                    flag_base_url=f"http://127.0.0.1:{self.port}/v1",
                    flag_model="fixture",
                    flag_max_rps=bad,
                    env={},
                    root=self.root,
                    repo_root=False,
                )

    def test_parse_retry_after_seconds_and_http_date(self):
        from datetime import datetime, timezone
        from hoa_cli.decisions.client import _parse_retry_after

        fixed_now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(_parse_retry_after("3"), 3.0)
        self.assertEqual(_parse_retry_after(" 2.5 "), 2.5)
        self.assertEqual(
            _parse_retry_after("Tue, 15 Dec 2026 10:00:05 GMT", now_utc=lambda: fixed_now),
            5.0,
        )
        self.assertEqual(
            _parse_retry_after("Tue, 15 Dec 2026 09:59:50 GMT", now_utc=lambda: fixed_now),
            0.0,
        )
        for invalid in (None, "", "   ", "-2", "nan", "inf", "not-a-date"):
            self.assertIsNone(_parse_retry_after(invalid, now_utc=lambda: fixed_now))

    def test_batch_rate_limiter_enforces_pacing_across_concurrent_threads(self):
        from hoa_cli.decisions.client import BatchRateLimiter, evaluate_batch

        clock_lock = threading.Lock()
        now = [100.0]
        sleeps: list[float] = []
        dispatch_times: list[float] = []

        def fake_monotonic() -> float:
            with clock_lock:
                return now[0]

        def fake_sleep(seconds: float) -> None:
            with clock_lock:
                sleeps.append(seconds)
                now[0] += seconds

        limiter = BatchRateLimiter(
            max_rps=4.0,
            monotonic=fake_monotonic,
            sleep=fake_sleep,
            uniform=lambda _a, _b: 0.0,
        )

        def fake_post(request, _timeout):
            with clock_lock:
                dispatch_times.append(now[0])
            body = json.loads(request.data.decode("utf-8"))
            return {
                "model": body["model"],
                "answers": [
                    {"name": "flag", "type": "predicate", "probability": 0.9},
                    {"name": "kind", "type": "choice", "choice": "routine", "confidence": 0.8},
                    {"name": "strength", "type": "score", "score": 1, "confidence": 0.8},
                ],
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }

        with patch("hoa_cli.decisions.client._post", side_effect=fake_post):
            results = evaluate_batch(
                "http://127.0.0.1:9/v1",
                "fixture",
                questions(),
                [f"item-{i}" for i in range(6)],
                workers=4,
                limiter=limiter,
            )

        self.assertEqual(len(results), 6)
        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(len(dispatch_times), 6)
        ordered = sorted(dispatch_times)
        # At 4 RPS, 6 slots require at least 5 * 0.25s = 1.25s of virtual elapsed spacing.
        self.assertGreaterEqual(ordered[-1] - ordered[0], 1.25 - 1e-9)
        self.assertTrue(all(s > 0 for s in sleeps))
        self.assertGreaterEqual(sum(sleeps), 1.25 - 1e-9)

    def test_shared_429_cooldown_honors_retry_after_and_blocks_sibling_threads(self):
        from hoa_cli.decisions.client import BatchRateLimiter, RetryableEndpointError, evaluate_batch

        clock_lock = threading.Lock()
        now = [10.0]
        sleeps: list[float] = []
        first_429_done = threading.Event()
        sibling_ready = threading.Event()
        call_times: list[tuple[str, float]] = []
        attempts: dict[str, int] = {}

        def fake_monotonic() -> float:
            with clock_lock:
                return now[0]

        def fake_sleep(seconds: float) -> None:
            with clock_lock:
                sleeps.append(seconds)
                now[0] += seconds

        limiter = BatchRateLimiter(
            max_rps=0,
            monotonic=fake_monotonic,
            sleep=fake_sleep,
            uniform=lambda _a, _b: 0.0,
        )

        orig_acquire = limiter.acquire

        def coordinated_acquire(abort=None):
            # Hold sibling calls until the first worker has recorded the 429 cooldown.
            if sibling_ready.is_set():
                first_429_done.wait(timeout=2.0)
            return orig_acquire(abort)

        limiter.acquire = coordinated_acquire

        def fake_post(request, _timeout):
            body = json.loads(request.data.decode("utf-8"))
            item = body["input"]
            with clock_lock:
                ts = now[0]
                call_times.append((item, ts))
                count = attempts.get(item, 0) + 1
                attempts[item] = count
            if item == "item-0" and count == 1:
                sibling_ready.set()
                raise RetryableEndpointError("HTTP endpoint returned status 429", status_code=429, retry_after=3.0)
            return {
                "model": body["model"],
                "answers": [
                    {"name": "flag", "type": "predicate", "probability": 0.9},
                    {"name": "kind", "type": "choice", "choice": "routine", "confidence": 0.8},
                    {"name": "strength", "type": "score", "score": 1, "confidence": 0.8},
                ],
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }

        orig_record = limiter.record_rate_limit

        def tracked_record(retry_after=None):
            try:
                return orig_record(retry_after)
            finally:
                first_429_done.set()

        limiter.record_rate_limit = tracked_record

        with patch("hoa_cli.decisions.client._post", side_effect=fake_post):
            results = evaluate_batch(
                "http://127.0.0.1:9/v1",
                "fixture",
                questions(),
                ["item-0", "item-1", "item-2"],
                workers=2,
                retries=2,
                limiter=limiter,
            )

        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(attempts["item-0"], 2)
        # Every call after the initial 429 must occur at or after t=13.0 (10.0 + Retry-After 3.0).
        post_429_times = [ts for idx, (_item, ts) in enumerate(call_times) if idx > 0]
        self.assertTrue(post_429_times)
        self.assertTrue(all(ts >= 13.0 - 1e-9 for ts in post_429_times), call_times)
        self.assertTrue(any(s >= 3.0 - 1e-9 for s in sleeps), sleeps)

    def test_429_exponential_backoff_without_retry_after_and_reset_on_success(self):
        from hoa_cli.decisions.client import BatchRateLimiter

        now = [50.0]
        limiter = BatchRateLimiter(
            max_rps=0,
            monotonic=lambda: now[0],
            sleep=lambda s: now.__setitem__(0, now[0] + s),
            uniform=lambda _a, _b: 0.0,
            max_backoff=10.0,
        )
        d1 = limiter.record_rate_limit(None)
        now[0] += d1
        d2 = limiter.record_rate_limit(None)
        now[0] += d2
        d3 = limiter.record_rate_limit(None)
        now[0] += d3
        d4 = limiter.record_rate_limit(None)
        self.assertEqual([d1, d2, d3, d4], [1.5, 3.0, 6.0, 10.0])
        now[0] += d4
        limiter.record_success()
        self.assertEqual(limiter.record_rate_limit(None), 1.5)

    def test_evaluate_batch_retries_429_separately_from_non_429_errors(self):
        from hoa_cli.decisions.client import BatchRateLimiter, RetryableEndpointError, evaluate_batch

        now = [0.0]
        limiter = BatchRateLimiter(
            max_rps=0,
            monotonic=lambda: now[0],
            sleep=lambda s: now.__setitem__(0, now[0] + s),
            uniform=lambda _a, _b: 0.0,
        )
        calls = {"n": 0}

        def fail_with_503(_request, _timeout):
            calls["n"] += 1
            raise RetryableEndpointError("HTTP endpoint returned status 503", status_code=503)

        with patch("hoa_cli.decisions.client._post", side_effect=fail_with_503):
            res_503 = evaluate_batch(
                "http://127.0.0.1:9/v1",
                "fixture",
                questions(),
                ["s1"],
                workers=1,
                retries=0,
                rate_limit_retries=3,
                limiter=limiter,
            )
        self.assertFalse(res_503[0]["ok"])
        self.assertEqual(calls["n"], 1)

        calls_429 = {"n": 0}

        def transient_429(request, _timeout):
            calls_429["n"] += 1
            if calls_429["n"] <= 2:
                raise RetryableEndpointError("HTTP endpoint returned status 429", status_code=429, retry_after=1.0)
            body = json.loads(request.data.decode("utf-8"))
            return {
                "model": body["model"],
                "answers": [
                    {"name": "flag", "type": "predicate", "probability": 0.9},
                    {"name": "kind", "type": "choice", "choice": "routine", "confidence": 0.8},
                    {"name": "strength", "type": "score", "score": 1, "confidence": 0.8},
                ],
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }

        with patch("hoa_cli.decisions.client._post", side_effect=transient_429):
            res_429 = evaluate_batch(
                "http://127.0.0.1:9/v1",
                "fixture",
                questions(),
                ["s1"],
                workers=1,
                retries=0,
                rate_limit_retries=3,
                limiter=limiter,
            )
        self.assertTrue(res_429[0]["ok"])
        self.assertEqual(calls_429["n"], 3)
