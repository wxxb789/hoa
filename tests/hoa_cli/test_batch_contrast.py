import io
import json
import math
import os
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hoa_cli.cli import main


def _preset_doc() -> dict:
    return {
        "presets": {
            "batch-fixture": {
                "description": "Batch test preset",
                "questions": [
                    {"name": "anomaly_probe", "type": "predicate", "instructions": "Is there an anomaly?"},
                    {
                        "name": "failure_mechanism",
                        "type": "choice",
                        "instructions": "Classify failure mechanism.",
                        "choices": [
                            {"value": "routine"},
                            {"value": "patch_thrash"},
                            {"value": "env_noise"},
                            {"value": "silent_skip"},
                        ],
                    },
                    {
                        "name": "severity",
                        "type": "score",
                        "instructions": "Rate severity.",
                        "levels": [{"label": "none"}, {"label": "medium"}, {"label": "high"}],
                    },
                ],
            }
        }
    }


class BatchWireHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append({"path": self.path, "body": body})
        text = body["input"]
        if body["questions"] == [{"name": "probe", "type": "predicate", "instructions": "Is `probe` true?"}]:
            self._send(
                200,
                {"model": body["model"], "answers": [{"name": "probe", "type": "predicate", "probability": 0.99}]},
            )
            return
        if "FORCE_REFUSAL" in text:
            self._send(200, {"model": body["model"], "answers": [{"type": "refusal"} for _ in body["questions"]]})
            return
        if "FORCE_HTTP_400" in text:
            self._send(400, {"error": {"message": "bad payload"}})
            return
        if "TAIL_SENTINEL" in text:
            choice = "silent_skip"
            prob = 0.92
            score = 2
        elif "PATCH_MARKER" in text:
            choice = "patch_thrash"
            prob = 0.85
            score = 2
        else:
            choice = "routine"
            prob = 0.08
            score = 0
        answers = [
            {"name": "anomaly_probe", "type": "predicate", "probability": prob},
            {
                "name": "failure_mechanism",
                "type": "choice",
                "choice": choice,
                "confidence": 0.9,
                "probabilities": [{"value": choice, "probability": 0.9}],
            },
            {
                "name": "severity",
                "type": "score",
                "score": score,
                "confidence": 0.85,
                "probabilities": [{"label": ("none", "medium", "high")[score], "probability": 0.85}],
            },
        ]
        self._send(
            200,
            {"model": body["model"], "answers": answers, "usage": {"input_tokens": len(text), "output_tokens": 0}},
        )

    def _send(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class BatchDecideAndContrastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), BatchWireHandler))
        cls.server.requests = []
        thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        cls.addClassCleanup(lambda: (cls.server.shutdown(), thread.join()))
        cls.endpoint = (
            "--base-url", f"http://127.0.0.1:{cls.server.server_port}/v1",
            "--model", "fixture-model", "--max-rps", "0",
        )

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        prefixes = (
            "HOA_", "RUBRIC_JUDGE_", "RUBRIC_TUNE_", "EVALS_",
            "GHC_DECISIONS_", "SESSION_HISTORY_MINING_", "RUBRIC_HILLCLIMB_",
            "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "TYPESAFE_API_KEY",
        )
        env = {key: value for key, value in os.environ.items() if not key.startswith(prefixes)}
        self.enterContext(patch.dict(os.environ, {**env, "XDG_CONFIG_HOME": str(self.root / "config")}, clear=True))
        self.server.requests.clear()
        self.rubrics = self.root / "presets.json"
        self.rubrics.write_text(json.dumps(_preset_doc()), encoding="utf-8")

    def invoke(self, *args, status=0, raw=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(arg) for arg in args])
        self.assertEqual(code, status, f"stdout={out.getvalue()!r} stderr={err.getvalue()!r}")
        return (out.getvalue(), err.getvalue()) if raw else json.loads(out.getvalue())

    def write_jsonl(self, name: str, rows: list[dict]) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def read_jsonl(self, path: Path) -> list[dict]:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_decide_batch_jsonl_cache_refusal_passthrough_and_no_truncation(self):
        long_text = ("x" * 25000) + " TAIL_SENTINEL"
        inp = self.write_jsonl(
            "in.jsonl",
            [
                {"doc_id": "rec-1", "payload": "PATCH_MARKER details", "session_id": "s1", "repo": "demo"},
                {"doc_id": "rec-2", "payload": long_text, "session_id": "s2", "repo": "demo"},
                {"doc_id": "rec-3", "payload": "FORCE_REFUSAL trigger", "session_id": "s3", "repo": "demo"},
                {"doc_id": "rec-4", "payload": "clean routine log", "session_id": "s4", "repo": "demo"},
            ],
        )
        out1 = self.root / "out1.jsonl"
        out2 = self.root / "out2.jsonl"
        cache_dir = self.root / "cache"

        summary1 = self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", inp, "--output-jsonl", out1,
            "--cache-dir", cache_dir, "--concurrency", "4",
            "--text-field", "payload", "--id-field", "doc_id",
            *self.endpoint,
        )
        self.assertEqual(summary1["total"], 4)
        self.assertEqual(summary1["ok"], 3)
        self.assertEqual(summary1["refused"], 1)
        self.assertEqual(summary1["failed"], 0)
        self.assertEqual(summary1["cached"], 0)
        self.assertEqual(summary1["calibration_profile"]["valid_rows"], 3)
        self.assertEqual(len(self.server.requests), 4)

        # Verify no unexpected truncation on the 25k+ char payload
        sent_inputs = [req["body"]["input"] for req in self.server.requests]
        self.assertTrue(any(s == long_text for s in sent_inputs))

        rows1 = self.read_jsonl(out1)
        by_id = {r["id"]: r for r in rows1}
        self.assertEqual(set(by_id), {"rec-1", "rec-2", "rec-3", "rec-4"})
        self.assertEqual(by_id["rec-1"]["session_id"], "s1")
        self.assertEqual(by_id["rec-1"]["repo"], "demo")
        self.assertNotIn("payload", by_id["rec-1"])
        self.assertTrue(by_id["rec-1"]["ok"])
        self.assertFalse(by_id["rec-1"]["refusal"])
        self.assertEqual(by_id["rec-1"]["answers"]["failure_mechanism"]["value"], "patch_thrash")
        # Full 25k text preserved -> server saw TAIL_SENTINEL -> silent_skip
        self.assertEqual(by_id["rec-2"]["answers"]["failure_mechanism"]["value"], "silent_skip")
        # Refusal row marked cleanly
        self.assertTrue(by_id["rec-3"]["ok"])
        self.assertTrue(by_id["rec-3"]["refusal"])
        self.assertEqual(by_id["rec-3"]["answers"]["failure_mechanism"]["type"], "refusal")

        # Second run with same cache_dir hits disk cache for all 4 rows (0 new HTTP requests)
        summary2 = self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", inp, "--output-jsonl", out2,
            "--cache-dir", cache_dir, "--concurrency", "4",
            "--text-field", "payload", "--id-field", "doc_id",
            *self.endpoint,
        )
        self.assertEqual(len(self.server.requests), 4)
        self.assertEqual(summary2["cached"], 4)
        self.assertEqual(summary2["ok"], 3)
        self.assertEqual(summary2["refused"], 1)

        # Explicit --max-chars truncates when requested
        out3 = self.root / "out3.jsonl"
        self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", inp, "--output-jsonl", out3,
            "--max-chars", "100",
            "--text-field", "payload", "--id-field", "doc_id",
            *self.endpoint,
        )
        rows3 = {r["id"]: r for r in self.read_jsonl(out3)}
        # Truncated at 100 chars -> TAIL_SENTINEL stripped -> routine
        self.assertEqual(rows3["rec-2"]["answers"]["failure_mechanism"]["value"], "routine")

    def test_decide_batch_http_failure_exits_nonzero_and_records_error(self):
        inp = self.write_jsonl(
            "fail.jsonl",
            [
                {"id": "ok-1", "text": "PATCH_MARKER"},
                {"id": "bad-1", "text": "FORCE_HTTP_400"},
            ],
        )
        out = self.root / "fail-out.jsonl"
        summary = self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", inp, "--output-jsonl", out,
            *self.endpoint, status=1,
        )
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(summary["failed"], 1)
        rows = {r["id"]: r for r in self.read_jsonl(out)}
        self.assertFalse(rows["bad-1"]["ok"])
        self.assertIn("400", rows["bad-1"]["error"])

    def test_decide_batch_invalid_flag_combinations_refused(self):
        inp = self.write_jsonl("tiny.jsonl", [{"id": "a", "text": "hello"}])
        out = self.root / "tiny-out.jsonl"
        base = ("decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture", *self.endpoint)

        _, err = self.invoke(*base, "--input-jsonl", inp, status=2, raw=True)
        self.assertIn("--output-jsonl", err)

        _, err = self.invoke(*base, "--output-jsonl", out, status=2, raw=True)
        self.assertIn("--input-jsonl", err)

        _, err = self.invoke(*base, "--input-jsonl", inp, "--output-jsonl", out, "--state", "x", status=2, raw=True)
        self.assertIn("cannot be combined", err)

        state_file = self.root / "state.txt"
        state_file.write_text("x", encoding="utf-8")
        _, err = self.invoke(
            *base, "--input-jsonl", inp, "--output-jsonl", out, "--state-file", state_file, status=2, raw=True,
        )
        self.assertIn("cannot be combined", err)

        _, err = self.invoke(*base, "--state", "x", "--concurrency", "4", status=2, raw=True)
        self.assertIn("require --input-jsonl", err)

        _, err = self.invoke(*base, "--input-jsonl", inp, "--output-jsonl", out, "--max-chars", "0", status=2, raw=True)
        self.assertIn("--max-chars", err)

        # --if-configured skips cleanly in batch mode when unconfigured
        skip = self.invoke(
            "decide", "--if-configured", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", inp, "--output-jsonl", out,
        )
        self.assertTrue(skip["skipped"])

    @staticmethod
    def _scored_row(
        row_id: str,
        session_id: str,
        category: str,
        prob: float,
        score: float = 2.0,
        *,
        mine_shape: bool = True,
    ) -> dict:
        answers = {
            "anomaly_probe": {"type": "predicate", "value": prob >= 0.5, "probability": prob},
            "failure_mechanism": {
                "type": "choice",
                "choice" if mine_shape else "value": category,
                "probabilities": {category: 0.9},
            },
            "severity": {"type": "score", "score" if mine_shape else "value": score},
        }
        if mine_shape:
            return {"id": row_id, "session_id": session_id, "judgment": {"ok": True, "answers": answers}}
        return {"id": row_id, "session_id": session_id, "ok": True, "refusal": False, "answers": answers}

    def test_mine_contrast_explicit_denominators_classification_and_markdown(self):
        # Focal: 100 sessions, 2000 turns
        #   - focal_only_bug: 4 focal, 0 control -> focal_only
        #   - amplified_bug: 10 focal, 2 control (ctrl 100 sess) -> RR = 5.0 -> focal_amplified
        #   - shared_noise: 6 focal, 5 control -> RR = 1.2 -> parity_or_shared
        #   - ctrl_only_issue: 1 focal, 6 control -> RR = 0.1667 -> control_higher
        #   - rare_blip: 1 focal, 1 control -> total 2 < min_support(3) -> low_support
        #   - routine & low-prob rows excluded
        focal_rows = (
            [self._scored_row(f"f-fo-{i}", f"fs-fo-{i}", "focal_only_bug", 0.9) for i in range(4)]
            + [self._scored_row(f"f-amp-{i}", f"fs-amp-{i}", "amplified_bug", 0.85) for i in range(10)]
            + [self._scored_row(f"f-sh-{i}", f"fs-sh-{i}", "shared_noise", 0.8) for i in range(6)]
            + [self._scored_row("f-ch-0", "fs-ch-0", "ctrl_only_issue", 0.9)]
            + [self._scored_row("f-rare-0", "fs-rare-0", "rare_blip", 0.9)]
            + [self._scored_row("f-neg-0", "fs-neg-0", "amplified_bug", 0.1)]
            + [self._scored_row("f-rout-0", "fs-rout-0", "routine", 0.95)]
            + [{"id": "f-ref-0", "session_id": "fs-ref-0", "judgment": {"ok": True, "reason": "model_refusal", "answers": {"anomaly_probe": {"type": "refusal"}}}}]
        )
        control_rows = (
            [self._scored_row(f"c-amp-{i}", f"cs-amp-{i}", "amplified_bug", 0.85, mine_shape=False) for i in range(2)]
            + [self._scored_row(f"c-sh-{i}", f"cs-sh-{i}", "shared_noise", 0.8, mine_shape=False) for i in range(5)]
            + [self._scored_row(f"c-ch-{i}", f"cs-ch-{i}", "ctrl_only_issue", 0.9, mine_shape=False) for i in range(6)]
            + [self._scored_row("c-rare-0", "cs-rare-0", "rare_blip", 0.9, mine_shape=False)]
        )
        focal_path = self.write_jsonl("focal.jsonl", focal_rows)
        control_path = self.write_jsonl("control.jsonl", control_rows)

        report = self.invoke(
            "mine", "contrast",
            "--focal", focal_path, "--control", control_path,
            "--focal-label", "worker-a", "--control-label", "baseline-b",
            "--field", "failure_mechanism",
            "--positive-field", "anomaly_probe", "--threshold", "0.5",
            "--routine-label", "routine",
            "--focal-sessions", "100", "--focal-turns", "2000",
            "--control-sessions", "100", "--control-turns", "4000",
        )
        self.assertEqual(report["labels"], {"focal": "worker-a", "control": "baseline-b"})
        self.assertEqual(report["denominators"]["focal"]["sessions_basis"], "explicit")
        self.assertEqual(report["denominators"]["focal"]["turns_basis"], "explicit")
        self.assertTrue(report["denominators"]["turns_available"])
        self.assertEqual(report["coverage"]["focal_refusals"], 1)
        self.assertEqual(report["coverage"]["focal_positive"], 22)
        self.assertEqual(report["coverage"]["control_positive"], 14)

        buckets = {b["category"]: b for b in report["buckets"]}
        self.assertNotIn("routine", buckets)

        # focal_only: zero control handled cleanly
        fo = buckets["focal_only_bug"]
        self.assertEqual(fo["enrichment_class"], "focal_only")
        self.assertTrue(fo["focal_only"])
        self.assertIsNone(fo["relative_risk_sessions"])
        self.assertAlmostEqual(fo["continuity_corrected_rr_sessions"], (4.5 / 100) / (0.5 / 100), places=4)
        self.assertIsNotNone(fo["rr_sessions_ci95_low"])
        self.assertNotIn("rr_sessions_ci95_high", fo)
        self.assertEqual(fo["focal_per_100_sessions"], 4.0)
        self.assertEqual(fo["control_per_100_sessions"], 0.0)
        self.assertEqual(fo["focal_per_1k_turns"], 2.0)

        # focal_amplified with exact Wald 95% CI
        amp = buckets["amplified_bug"]
        self.assertEqual(amp["enrichment_class"], "focal_amplified")
        self.assertFalse(amp["focal_only"])
        self.assertEqual(amp["relative_risk_sessions"], 5.0)
        expected_se = math.sqrt(1 / 10 + 1 / 2)
        self.assertAlmostEqual(amp["rr_sessions_ci95_low"], math.exp(math.log(5.0) - 1.959963984540054 * expected_se), places=3)
        self.assertAlmostEqual(amp["rr_sessions_ci95_high"], math.exp(math.log(5.0) + 1.959963984540054 * expected_se), places=3)
        # Turn-normalized RR doubles because control had 2x turns (4000 vs 2000)
        self.assertEqual(amp["relative_risk_turns"], 10.0)

        self.assertEqual(buckets["shared_noise"]["enrichment_class"], "parity_or_shared")
        self.assertEqual(buckets["ctrl_only_issue"]["enrichment_class"], "control_higher")
        self.assertEqual(buckets["rare_blip"]["enrichment_class"], "low_support")

        # Markdown output to file
        md_path = self.root / "contrast.md"
        stdout, _ = self.invoke(
            "mine", "contrast",
            "--focal", focal_path, "--control", control_path,
            "--focal-label", "worker-a", "--control-label", "baseline-b",
            "--routine-label", "routine",
            "--focal-sessions", "100", "--focal-turns", "2000",
            "--control-sessions", "100", "--control-turns", "4000",
            "--format", "markdown", "--output", md_path,
            raw=True,
        )
        self.assertEqual(stdout, "")
        md = md_path.read_text(encoding="utf-8")
        self.assertIn("# Cohort Contrast: worker-a vs baseline-b", md)
        self.assertIn("`focal_only_bug`", md)
        self.assertIn("`focal_amplified`", md)
        self.assertIn("RR (turns)", md)
        self.assertIn("Focal/1kt", md)
        self.assertIn("Scoring coverage:", md)

    def test_mine_contrast_manifest_and_unique_session_fallback(self):
        focal_rows = [
            self._scored_row("s1@L1-5", "s1", "patch_thrash", 0.9),
            self._scored_row("s1@L6-10", "s1", "patch_thrash", 0.9),
            self._scored_row("s2@L1-5", "s2", "patch_thrash", 0.9),
        ]
        control_rows = [
            self._scored_row("c1@L1-5", "c1", "patch_thrash", 0.9),
            self._scored_row("c2@L1-5", "c2", "patch_thrash", 0.9),
            self._scored_row("c3@L1-5", "c3", "patch_thrash", 0.9),
        ]
        focal_path = self.write_jsonl("f.jsonl", focal_rows)
        control_path = self.write_jsonl("c.jsonl", control_rows)

        focal_manifest = self.root / "focal-manifest.json"
        control_manifest = self.root / "control-manifest.json"
        focal_manifest.write_text(json.dumps({"skeleton_count": 50, "total_turns": 1000}), encoding="utf-8")
        control_manifest.write_text(json.dumps({"coverage": {"codex": [{"included_threads": 150}]}}), encoding="utf-8")

        # Manifest basis (explicit sessions absent)
        out_json = self.root / "contrast.json"
        summary = self.invoke(
            "mine", "contrast",
            "--focal", focal_path, "--control", control_path,
            "--focal-manifest", focal_manifest, "--control-manifest", control_manifest,
            "--output", out_json,
        )
        self.assertEqual(summary["denominators"]["focal"]["sessions"], 50)
        self.assertEqual(summary["denominators"]["focal"]["sessions_basis"], "manifest")
        self.assertEqual(summary["denominators"]["control"]["sessions"], 150)
        self.assertEqual(summary["denominators"]["control"]["sessions_basis"], "manifest")
        # Control manifest has no turns -> turns_available is False
        self.assertFalse(summary["denominators"]["turns_available"])
        full = json.loads(out_json.read_text(encoding="utf-8"))
        bucket = full["buckets"][0]
        self.assertEqual(bucket["category"], "patch_thrash")
        # 3/50 vs 3/150 => RR = 3.0
        self.assertEqual(bucket["relative_risk_sessions"], 3.0)
        self.assertEqual(bucket["enrichment_class"], "focal_amplified")

        # Fallback to unique session_id when neither explicit nor manifest is given
        fallback = self.invoke(
            "mine", "contrast",
            "--focal", focal_path, "--control", control_path,
        )
        # focal has 2 unique sessions (s1, s2); control has 3 unique sessions (c1, c2, c3)
        self.assertEqual(fallback["denominators"]["focal"]["sessions"], 2)
        self.assertEqual(fallback["denominators"]["focal"]["sessions_basis"], "unique_session_id")
        self.assertEqual(fallback["denominators"]["control"]["sessions"], 3)
        self.assertEqual(fallback["denominators"]["control"]["sessions_basis"], "unique_session_id")
        # (3/2) / (3/3) = 1.5 -> focal_amplified
        self.assertEqual(fallback["buckets"][0]["relative_risk_sessions"], 1.5)

    def test_decide_batch_edge_cases_ids_empty_nonstring_and_if_configured(self):
        # Empty JSONL succeeds cleanly
        empty_in = self.write_jsonl("empty.jsonl", [])
        empty_out = self.root / "empty-out.jsonl"
        summary = self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", empty_in, "--output-jsonl", empty_out,
            *self.endpoint,
        )
        self.assertEqual(summary["total"], 0)
        self.assertEqual(empty_out.read_text(encoding="utf-8"), "")

        # Integer & missing IDs normalize to unique strings; non-string object state works with --max-chars
        mixed_in = self.write_jsonl(
            "mixed.jsonl",
            [
                {"id": 101, "text": {"note": "PATCH_MARKER", "pad": "a" * 200}},
                {"text": "clean"},
            ],
        )
        mixed_out = self.root / "mixed-out.jsonl"
        self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", mixed_in, "--output-jsonl", mixed_out,
            "--max-chars", "80", "--workers", "2",
            *self.endpoint,
        )
        rows = self.read_jsonl(mixed_out)
        self.assertEqual([r["id"] for r in rows], ["101", "row-2"])
        self.assertEqual(rows[0]["answers"]["failure_mechanism"]["value"], "patch_thrash")

        # Duplicate IDs and --workers + --concurrency both set are refused
        dup_in = self.write_jsonl("dup.jsonl", [{"id": 1, "text": "a"}, {"id": "1", "text": "b"}])
        _, err = self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", dup_in, "--output-jsonl", self.root / "dup-out.jsonl",
            *self.endpoint, status=2, raw=True,
        )
        self.assertIn("duplicate record id", err)

        _, err = self.invoke(
            "decide", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", mixed_in, "--output-jsonl", self.root / "both-out.jsonl",
            "--workers", "2", "--concurrency", "4",
            *self.endpoint, status=2, raw=True,
        )
        self.assertIn("not both", err)

        # --if-configured with healthy endpoint + row-level HTTP 400 still scores remaining rows (does NOT skip)
        mixed_fail = self.write_jsonl(
            "row-fail.jsonl",
            [
                {"id": "bad-row", "text": "FORCE_HTTP_400"},
                {"id": "good-row", "text": "PATCH_MARKER", "judgment": {"ok": False}, "reason": "content_filter"},
            ],
        )
        mixed_fail_out = self.root / "row-fail-out.jsonl"
        summary_partial = self.invoke(
            "decide", "--if-configured", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
            "--input-jsonl", mixed_fail, "--output-jsonl", mixed_fail_out,
            "--concurrency", "1",
            *self.endpoint, status=1,
        )
        self.assertEqual(summary_partial["ok"], 1)
        self.assertEqual(summary_partial["failed"], 1)
        # Pass-through `judgment` / `reason` did not shadow the fresh flat score in calibration_profile
        self.assertEqual(summary_partial["calibration_profile"]["valid_rows"], 1)
        partial_rows = {r["id"]: r for r in self.read_jsonl(mixed_fail_out)}
        self.assertNotIn("judgment", partial_rows["good-row"])

        # --if-configured skips cleanly when endpoint is unreachable (uses evaluate_batch retries on probe)
        with patch(
            "hoa_cli.decisions.commands.evaluate_batch",
            return_value=[{"ok": False, "error": "request failed: connection refused"}],
        ):
            unreachable_out = self.root / "should-not-write.jsonl"
            skipped = self.invoke(
                "decide", "--if-configured", "--rubrics-file", self.rubrics, "--preset", "batch-fixture",
                "--input-jsonl", mixed_fail, "--output-jsonl", unreachable_out,
                *self.endpoint,
            )
            self.assertTrue(skipped["skipped"])
            self.assertFalse(unreachable_out.exists())

    def test_mine_contrast_zero_focal_boundary_stage_and_empty_markdown(self):
        # Zero-focal (control_only) has finite continuity-corrected upper bound (NOT [>=0.00, inf))
        # Exact 2/3 ratio classifies as control_higher (not parity_or_shared due to rounding)
        focal_rows = (
            [self._scored_row(f"f-23-{i}", f"fs-{i}", "exact_two_thirds", 0.9) for i in range(2)]
        )
        control_rows = (
            [self._scored_row(f"c-zf-{i}", f"cs-zf-{i}", "control_only|cat", 0.9) for i in range(4)]
            + [self._scored_row(f"c-23-{i}", f"cs-23-{i}", "exact_two_thirds", 0.9) for i in range(3)]
        )
        focal_path = self.write_jsonl("zf-focal.jsonl", focal_rows)
        control_path = self.write_jsonl("zf-control.jsonl", control_rows)
        report = self.invoke(
            "mine", "contrast",
            "--focal", focal_path, "--control", control_path,
            "--focal-sessions", "10", "--control-sessions", "10",
        )
        buckets = {b["category"]: b for b in report["buckets"]}
        zf = buckets["control_only|cat"]
        self.assertEqual(zf["enrichment_class"], "control_higher")
        self.assertEqual(zf["relative_risk_sessions"], 0.0)
        self.assertEqual(zf["rr_sessions_ci95_low"], 0.0)
        self.assertIsNotNone(zf["rr_sessions_ci95_high"])
        self.assertGreater(zf["rr_sessions_ci95_high"], 0.0)
        self.assertEqual(buckets["exact_two_thirds"]["enrichment_class"], "control_higher")

        md, _ = self.invoke(
            "mine", "contrast",
            "--focal", focal_path, "--control", control_path,
            "--focal-sessions", "10", "--control-sessions", "10",
            "--format", "markdown", raw=True,
        )
        self.assertNotIn("[>=0.00, inf)", md)
        self.assertIn("control_only\\|cat", md)

        # Empty positives produce clean Markdown without an empty table header
        neg_only = self.write_jsonl("neg.jsonl", [self._scored_row("n1", "ns1", "routine", 0.05)])
        empty_md, _ = self.invoke(
            "mine", "contrast",
            "--focal", neg_only, "--control", neg_only,
            "--focal-sessions", "5", "--control-sessions", "5",
            "--format", "markdown", raw=True,
        )
        self.assertIn("_No positive rows in either cohort._", empty_md)
        self.assertNotIn("| Category |", empty_md)

        # Stage mode honors both stage routine_labels and extra --routine-label flags
        rubric_path = self.root / "stage-rubric.json"
        rubric_path.write_text(
            json.dumps({
                "stages": {
                    "l1-test": {
                        "mech_question": "failure_mechanism",
                        "score_question": "severity",
                        "routine_labels": ["routine"],
                        "novel_label": "novel",
                        "survivor_min_anomaly": 0.5,
                        "questions": [
                            {"name": "anomaly_probe", "type": "predicate", "instructions": "p"},
                            {
                                "name": "failure_mechanism",
                                "type": "choice",
                                "instructions": "c",
                                "choices": [
                                    {"value": "routine"}, {"value": "patch_thrash"},
                                    {"value": "extra_noise"}, {"value": "novel"},
                                ],
                            },
                            {
                                "name": "severity",
                                "type": "score",
                                "instructions": "s",
                                "levels": [{"label": "none"}, {"label": "med"}, {"label": "high"}],
                            },
                        ],
                    }
                }
            }),
            encoding="utf-8",
        )
        stage_focal = self.write_jsonl(
            "st-f.jsonl",
            [
                self._scored_row("sf1", "s1", "patch_thrash", 0.9, score=2.0),
                self._scored_row("sf2", "s2", "patch_thrash", 0.9, score=2.0),
                self._scored_row("sf3", "s3", "patch_thrash", 0.9, score=2.0),
                self._scored_row("sf4", "s4", "extra_noise", 0.9, score=2.0),
                self._scored_row("sf5", "s5", "routine", 0.9, score=2.0),
            ],
        )
        stage_ctrl = self.write_jsonl("st-c.jsonl", [self._scored_row("sc1", "c1", "routine", 0.1, score=0.0)])
        st_report = self.invoke(
            "mine", "contrast",
            "--rubrics", rubric_path, "--stage", "l1-test",
            "--routine-label", "extra_noise",
            "--focal", stage_focal, "--control", stage_ctrl,
            "--focal-sessions", "10", "--control-sessions", "10",
        )
        self.assertEqual(st_report["policy"]["routine_labels"], ["extra_noise", "routine"])
        self.assertEqual([b["category"] for b in st_report["buckets"]], ["patch_thrash"])

        # Non-finite threshold / zero-session manifest are rejected
        _, err = self.invoke(
            "mine", "contrast", "--focal", focal_path, "--control", control_path,
            "--threshold", "nan", status=2, raw=True,
        )
        self.assertIn("finite", err)

        zero_manifest = self.root / "zero-manifest.json"
        zero_manifest.write_text(json.dumps({"skeleton_count": 0}), encoding="utf-8")
        _, err = self.invoke(
            "mine", "contrast", "--focal", focal_path, "--control", control_path,
            "--focal-manifest", zero_manifest, status=2, raw=True,
        )
        self.assertIn("positive integer", err)

        # Completely unscored control cohort fails closed instead of labeling focal categories as focal_only
        all_failed_ctrl = self.write_jsonl(
            "all-fail-ctrl.jsonl",
            [{"id": "c1", "ok": False, "error": "timeout"}],
        )
        _, err = self.invoke(
            "mine", "contrast",
            "--focal", focal_path, "--control", all_failed_ctrl,
            "--focal-sessions", "10", "--control-sessions", "10",
            status=2, raw=True,
        )
        self.assertIn("no valid scored rows", err)

        # IDs containing "@L" that are not span suffixes (e.g. doc@London vs doc@Lisbon) stay distinct sessions
        non_span_ids = self.write_jsonl(
            "non-span.jsonl",
            [
                {"id": "doc@London", "ok": True, "refusal": False, "answers": self._scored_row("x", "x", "patch_thrash", 0.9, mine_shape=False)["answers"]},
                {"id": "doc@Lisbon", "ok": True, "refusal": False, "answers": self._scored_row("y", "y", "patch_thrash", 0.9, mine_shape=False)["answers"]},
                {"id": "row-2", "ok": True, "refusal": False, "answers": self._scored_row("z", "z", "patch_thrash", 0.9, mine_shape=False)["answers"]},
                {"id": "x1", "session_id": "row-2", "ok": False, "judgment": {"ok": True, "answers": self._scored_row("w", "row-2", "patch_thrash", 0.9)["judgment"]["answers"]}},
            ],
        )
        distinct = self.invoke(
            "mine", "contrast",
            "--focal", non_span_ids, "--control", non_span_ids,
            "--amplified-rr", "1.0000000000001",
            "--min-support", "1",
        )
        self.assertEqual(distinct["denominators"]["focal"]["sessions"], 4)
        self.assertEqual(distinct["coverage"]["focal_valid"], 4)
        # Exact RR = 1.0 must stay parity_or_shared even against 1.0000000000001
        self.assertEqual(distinct["buckets"][0]["enrichment_class"], "parity_or_shared")


if __name__ == "__main__":
    unittest.main()
