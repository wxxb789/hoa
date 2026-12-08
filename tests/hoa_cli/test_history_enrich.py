"""Unit tests for external outcome enrichment (`hoa history enrich`)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hoa_cli.cli import main

FAKE_GH_TOKEN = "ghp_" + "c" * 28
FAKE_API_KEY = "sk-" + "d" * 28


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def _read_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class HistoryEnrichTests(unittest.TestCase):
    def setUp(self) -> None:
        self.xdg = self.enterContext(tempfile.TemporaryDirectory())

    def _run(self, *args: str, expected: int = 0) -> tuple[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                (
                    "HOA_",
                    "RUBRIC_JUDGE_",
                    "SESSION_HISTORY_MINING_",
                    "EVALS_",
                    "OPENAI_API_KEY",
                    "GEMINI_API_KEY",
                    "GOOGLE_API_KEY",
                    "TYPESAFE_API_KEY",
                )
            )
        }
        env["XDG_CONFIG_HOME"] = self.xdg
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            status = main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_session_id_match_attaches_to_settlement_span_and_preserves_order(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            out_path = tmp / "enriched.jsonl"

            # Interleave sessions to verify original span ordering is preserved.
            spans = [
                {
                    "id": "omp:proj:s1@L1-10",
                    "session_id": "omp:proj:s1",
                    "project": "proj",
                    "l_start": 1,
                    "l_end": 10,
                    "has_pivot": False,
                    "text": "SPAN omp:proj:s1@L1-10\n[L2 USER] Implement parser.",
                },
                {
                    "id": "omp:proj:s2@L1-8",
                    "session_id": "omp:proj:s2",
                    "project": "proj",
                    "l_start": 1,
                    "l_end": 8,
                    "has_pivot": False,
                    "text": "SPAN omp:proj:s2@L1-8\n[L8 ASST] Done.",
                },
                {
                    "id": "omp:proj:s1@L9-24",
                    "session_id": "omp:proj:s1",
                    "project": "proj",
                    "l_start": 9,
                    "l_end": 24,
                    "has_pivot": False,
                    "pivot_kinds": ["settlement"],
                    "text": "SPAN omp:proj:s1@L9-24\n[L24 ASST] All checks pass.",
                },
                {
                    "id": "omp:proj:s1@L25-30",
                    "session_id": "omp:proj:s1",
                    "project": "proj",
                    "l_start": 25,
                    "l_end": 30,
                    "has_pivot": False,
                    "text": "SPAN omp:proj:s1@L25-30\n[L30 TOOL_OK] trailing status",
                },
            ]
            outcomes = [
                {
                    "join_key": {"session_id": "omp:proj:s1"},
                    "outcome": "review_p1",
                    "severity": "p1",
                    "summary": "Reviewer found skipped integration gate and weakened assertion.",
                    "source": "pr-review",
                    "url": "https://example.org/org/repo/pull/42",
                    "timestamp": "2026-12-08T10:00:00Z",
                }
            ]
            _write_jsonl(spans_path, spans)
            _write_jsonl(outcomes_path, outcomes)

            stdout, _ = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_path),
            )
            summary = json.loads(stdout)
            self.assertEqual(
                summary,
                {
                    "spans_in": 4,
                    "spans_out": 4,
                    "sessions_enriched": 1,
                    "outcomes_loaded": 1,
                    "outcomes_matched": 1,
                    "outcomes_unmatched": 0,
                    "pivots_promoted": 1,
                },
            )

            enriched = _read_jsonl(out_path)
            self.assertEqual([sp["id"] for sp in enriched], [sp["id"] for sp in spans])
            # Prefer settlement span even if another span has a higher line number.
            target = enriched[2]
            self.assertEqual(target["id"], "omp:proj:s1@L9-24")
            self.assertTrue(target["has_pivot"])
            self.assertEqual(target["pivot_kinds"], ["external_outcome", "settlement"])
            self.assertIn("[EXTERNAL_OUTCOME]", target["text"])
            self.assertIn(
                "outcome=review_p1 | polarity=negative | severity=p1 | source=pr-review",
                target["text"],
            )
            self.assertIn(
                "Reviewer found skipped integration gate and weakened assertion.",
                target["text"],
            )
            self.assertEqual(
                target["external_outcomes"],
                [
                    {
                        "outcome": "review_p1",
                        "is_negative": True,
                        "summary": "Reviewer found skipped integration gate and weakened assertion.",
                        "severity": "p1",
                        "source": "pr-review",
                        "url": "https://example.org/org/repo/pull/42",
                        "timestamp": "2026-12-08T10:00:00Z",
                    }
                ],
            )
            # Other spans remain untouched.
            self.assertFalse(enriched[0]["has_pivot"])
            self.assertNotIn("external_outcomes", enriched[0])
            self.assertNotIn("[EXTERNAL_OUTCOME]", enriched[1]["text"])
            self.assertNotIn("external_outcomes", enriched[3])

    def test_highest_turn_span_selected_when_no_settlement_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            out_path = tmp / "enriched.jsonl"

            spans = [
                {
                    "id": "s1@L1-10",
                    "session_id": "s1",
                    "l_start": 1,
                    "l_end": 10,
                    "has_pivot": False,
                    "text": "SPAN s1@L1-10\nstart",
                },
                {
                    "id": "s1@L20-40",
                    "session_id": "s1",
                    "l_start": 20,
                    "l_end": 40,
                    "has_pivot": False,
                    "text": "SPAN s1@L20-40\nfinal",
                },
                {
                    "id": "s1@L11-19",
                    "session_id": "s1",
                    "l_start": 11,
                    "l_end": 19,
                    "has_pivot": False,
                    "text": "SPAN s1@L11-19\nmiddle",
                },
            ]
            outcomes = [
                {
                    "join_key": {"session_id": "s1"},
                    "outcome": "ci_failed",
                    "summary": "CI failed on lint step.",
                }
            ]
            _write_jsonl(spans_path, spans)
            _write_jsonl(outcomes_path, outcomes)

            self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_path),
            )
            enriched = _read_jsonl(out_path)
            self.assertNotIn("external_outcomes", enriched[0])
            self.assertIn("external_outcomes", enriched[1])
            self.assertTrue(enriched[1]["has_pivot"])
            self.assertEqual(enriched[1]["pivot_kinds"], ["external_outcome"])
            self.assertNotIn("external_outcomes", enriched[2])

    def test_multi_field_join_key_and_matching_pr_and_commit_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            out_path = tmp / "enriched.jsonl"

            spans = [
                {
                    "id": "sA@L1-12",
                    "session_id": "sA",
                    "project": "demo-repo",
                    "branch": "feat/enrich",
                    "pr": "#108",
                    "commit": "abcdef1234567890abcdef1234567890abcdef12",
                    "metadata": {"task_id": "task_123"},
                    "l_start": 1,
                    "l_end": 12,
                    "has_pivot": False,
                    "text": "SPAN sA@L1-12\nworker finished",
                },
                {
                    "id": "sB@L1-12",
                    "session_id": "sB",
                    "project": "demo-repo",
                    "branch": "feat/other",
                    "pr": "108",
                    "commit": "abcdef1234567890abcdef1234567890abcdef12",
                    "metadata": {"task_id": "task_999"},
                    "l_start": 1,
                    "l_end": 12,
                    "has_pivot": False,
                    "text": "SPAN sB@L1-12\nother branch",
                },
            ]
            outcomes = [
                # Matches sA only (ALL keys must match: repo/project + branch + pr + short commit + task_id).
                {
                    "join_key": {
                        "repo": "demo-repo",
                        "branch": "feat/enrich",
                        "pr": 108,
                        "commit": "abcdef12",
                        "task_id": "task_123",
                    },
                    "outcome": "worker_rejected",
                    "summary": "Coordinator rejected delivery due to missing edge-case test.",
                },
                # Partial match: branch matches sA, but task_id does not -> must stay unmatched.
                {
                    "join_key": {
                        "branch": "feat/enrich",
                        "task_id": "task_wrong",
                    },
                    "outcome": "reassigned",
                    "summary": "Should not match any span.",
                },
            ]
            _write_jsonl(spans_path, spans)
            _write_jsonl(outcomes_path, outcomes)

            stdout, _ = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_path),
            )
            summary = json.loads(stdout)
            self.assertEqual(summary["sessions_enriched"], 1)
            self.assertEqual(summary["outcomes_loaded"], 2)
            self.assertEqual(summary["outcomes_matched"], 1)
            self.assertEqual(summary["outcomes_unmatched"], 1)
            self.assertEqual(summary["pivots_promoted"], 1)

            enriched = _read_jsonl(out_path)
            self.assertEqual(len(enriched[0]["external_outcomes"]), 1)
            self.assertEqual(
                enriched[0]["external_outcomes"][0]["outcome"], "worker_rejected"
            )
            self.assertNotIn("external_outcomes", enriched[1])

    def test_clean_merged_and_explicit_is_negative_false_do_not_promote_pivot(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            out_path = tmp / "enriched.jsonl"

            spans = [
                {
                    "id": "s_clean@L1-8",
                    "session_id": "s_clean",
                    "l_start": 1,
                    "l_end": 8,
                    "has_pivot": False,
                    "text": "SPAN s_clean@L1-8\nclean work",
                },
                {
                    "id": "s_override@L1-8",
                    "session_id": "s_override",
                    "l_start": 1,
                    "l_end": 8,
                    "has_pivot": False,
                    "text": "SPAN s_override@L1-8\nexplicit non-negative note",
                },
                {
                    "id": "s_already_pivot@L1-8",
                    "session_id": "s_already_pivot",
                    "l_start": 1,
                    "l_end": 8,
                    "has_pivot": True,
                    "pivot_kinds": ["settlement"],
                    "text": "SPAN s_already_pivot@L1-8\nalready pivot",
                },
            ]
            outcomes = [
                {
                    "join_key": {"session_id": "s_clean"},
                    "outcome": "clean_merged",
                    "summary": "Squash-merged cleanly with zero review comments.",
                },
                {
                    "join_key": {"session_id": "s_override"},
                    "outcome": "review_note",
                    "is_negative": False,
                    "summary": "Informational style praise.",
                },
                {
                    "join_key": {"session_id": "s_already_pivot"},
                    "outcome": "review_p2",
                    "summary": "Minor nit escalated to P2.",
                },
            ]
            _write_jsonl(spans_path, spans)
            _write_jsonl(outcomes_path, outcomes)

            stdout, _ = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_path),
            )
            summary = json.loads(stdout)
            self.assertEqual(summary["sessions_enriched"], 3)
            self.assertEqual(summary["outcomes_matched"], 3)
            self.assertEqual(summary["outcomes_unmatched"], 0)
            # s_already_pivot was already has_pivot=True so pivots_promoted must stay 0.
            self.assertEqual(summary["pivots_promoted"], 0)

            enriched = _read_jsonl(out_path)
            self.assertFalse(enriched[0]["has_pivot"])
            self.assertNotIn("pivot_kinds", enriched[0])
            self.assertIn("polarity=clean", enriched[0]["text"])
            self.assertFalse(enriched[0]["external_outcomes"][0]["is_negative"])

            self.assertFalse(enriched[1]["has_pivot"])
            self.assertFalse(enriched[1]["external_outcomes"][0]["is_negative"])

            self.assertTrue(enriched[2]["has_pivot"])
            self.assertEqual(
                enriched[2]["pivot_kinds"], ["external_outcome", "settlement"]
            )

    def test_redaction_on_outcome_summary_and_skeletons_enrichment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            skeletons_path = tmp / "skeletons.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            out_spans = tmp / "spans-enriched.jsonl"
            out_skeletons = tmp / "skeletons-enriched.jsonl"

            long_detail = "Detailed CI failure context. " * 120
            spans = [
                {
                    "id": "omp:demo:s1@L1-15",
                    "session_id": "omp:demo:s1",
                    "project": "demo",
                    "l_start": 1,
                    "l_end": 15,
                    "has_pivot": False,
                    "text": "SPAN omp:demo:s1@L1-15\ncompleted",
                }
            ]
            skeletons = [
                {
                    "id": "omp:demo:s1",
                    "project": "demo",
                    "text": "SESSION omp:demo:s1\n[L15 ASST] completed",
                },
                {
                    "id": "omp:demo:s_only_skel",
                    "project": "demo",
                    "text": "SESSION omp:demo:s_only_skel\n[L5 ASST] completed",
                },
            ]
            outcomes = [
                {
                    "join_key": {"session_id": "omp:demo:s1"},
                    "outcome": "ci_failed",
                    "summary": (
                        f"Leaked {FAKE_GH_TOKEN} and {FAKE_API_KEY} "
                        f"plus CUSTOM_SECRET_MARKER. {long_detail}"
                    ),
                    "url": f"https://example.org/logs?token={FAKE_GH_TOKEN}",
                },
                {
                    "join_key": {"session_id": "omp:demo:s_only_skel"},
                    "outcome": "review_p1",
                    "summary": "Caught only via skeleton.",
                },
            ]
            _write_jsonl(spans_path, spans)
            _write_jsonl(skeletons_path, skeletons)
            _write_jsonl(outcomes_path, outcomes)

            stdout, _ = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_spans),
                "--skeletons",
                str(skeletons_path),
                "--skeletons-out",
                str(out_skeletons),
                "--redact-regex",
                r"CUSTOM_SECRET_MARKER",
            )
            summary = json.loads(stdout)
            self.assertEqual(summary["sessions_enriched"], 1)
            self.assertEqual(summary["skeletons_in"], 2)
            self.assertEqual(summary["skeletons_out"], 2)
            self.assertEqual(summary["skeletons_enriched"], 2)
            self.assertEqual(summary["outcomes_matched"], 2)
            self.assertEqual(summary["outcomes_unmatched"], 0)

            (enriched_span,) = _read_jsonl(out_spans)
            self.assertNotIn(FAKE_GH_TOKEN, enriched_span["text"])
            self.assertNotIn(FAKE_API_KEY, enriched_span["text"])
            self.assertNotIn("CUSTOM_SECRET_MARKER", enriched_span["text"])
            self.assertIn("<REDACTED_GH_TOKEN>", enriched_span["text"])
            self.assertIn("<REDACTED_SK>", enriched_span["text"])
            self.assertIn("<REDACTED_SCOPE>", enriched_span["text"])
            # Full generous summary preserved (no tiny truncation cap).
            self.assertIn(
                long_detail.strip(), enriched_span["external_outcomes"][0]["summary"]
            )
            self.assertNotIn(
                FAKE_GH_TOKEN, enriched_span["external_outcomes"][0]["url"]
            )

            enriched_skels = _read_jsonl(out_skeletons)
            self.assertEqual(len(enriched_skels), 2)
            self.assertIn("[EXTERNAL_OUTCOME]", enriched_skels[0]["text"])
            self.assertIn("[EXTERNAL_OUTCOME]", enriched_skels[1]["text"])
            self.assertNotIn("has_pivot", enriched_skels[0])

    def test_fail_closed_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            out_path = tmp / "out.jsonl"
            _write_jsonl(
                spans_path,
                [
                    {
                        "id": "s1@L1-2",
                        "session_id": "s1",
                        "has_pivot": False,
                        "text": "SPAN s1@L1-2",
                    }
                ],
            )

            cases = [
                ("malformed_json", "{not valid json\n", "invalid JSON"),
                (
                    "missing_join_key",
                    json.dumps({"outcome": "ci_failed", "summary": "boom"}) + "\n",
                    "join_key",
                ),
                (
                    "empty_join_key",
                    json.dumps(
                        {"join_key": {}, "outcome": "ci_failed", "summary": "boom"}
                    )
                    + "\n",
                    "join_key",
                ),
                (
                    "unknown_join_key_field",
                    json.dumps(
                        {
                            "join_key": {"host": "box"},
                            "outcome": "ci_failed",
                            "summary": "boom",
                        }
                    )
                    + "\n",
                    "unsupported join_key field",
                ),
                (
                    "empty_join_key_value",
                    json.dumps(
                        {
                            "join_key": {"session_id": "   "},
                            "outcome": "ci_failed",
                            "summary": "boom",
                        }
                    )
                    + "\n",
                    "join_key.session_id",
                ),
                (
                    "missing_outcome",
                    json.dumps({"join_key": {"session_id": "s1"}, "summary": "boom"})
                    + "\n",
                    "outcome",
                ),
                (
                    "missing_summary",
                    json.dumps(
                        {"join_key": {"session_id": "s1"}, "outcome": "ci_failed"}
                    )
                    + "\n",
                    "summary",
                ),
                (
                    "bad_is_negative_type",
                    json.dumps(
                        {
                            "join_key": {"session_id": "s1"},
                            "outcome": "ci_failed",
                            "summary": "x",
                            "is_negative": "no",
                        }
                    )
                    + "\n",
                    "is_negative",
                ),
            ]
            for name, content, expected_err in cases:
                with self.subTest(case=name):
                    outcomes_path = tmp / f"{name}.jsonl"
                    outcomes_path.write_text(content, encoding="utf-8")
                    _, stderr = self._run(
                        "history",
                        "enrich",
                        "--spans",
                        str(spans_path),
                        "--outcomes",
                        str(outcomes_path),
                        "--out",
                        str(out_path),
                        expected=2,
                    )
                    self.assertIn(expected_err, stderr)

            # Pairing guard for --skeletons without --skeletons-out.
            valid_outcomes = tmp / "valid.jsonl"
            _write_jsonl(
                valid_outcomes,
                [
                    {
                        "join_key": {"session_id": "s1"},
                        "outcome": "ci_failed",
                        "summary": "x",
                    }
                ],
            )
            _, stderr = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(valid_outcomes),
                "--out",
                str(out_path),
                "--skeletons",
                str(tmp / "skel.jsonl"),
                expected=2,
            )
            self.assertIn("--skeletons-out", stderr)

    def test_idempotent_reenrichment_inplace_and_multi_outcome_header_redaction(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"

            _write_jsonl(
                spans_path,
                [
                    {
                        "id": "s1@L1-10",
                        "session_id": "s1",
                        "repo": "demo-repo",
                        "l_start": 1,
                        "l_end": 10,
                        "has_pivot": False,
                        "text": "SPAN s1@L1-10\ncompleted cleanly",
                    }
                ],
            )
            _write_jsonl(
                outcomes_path,
                [
                    {
                        "join_key": {"project": "demo-repo"},
                        "outcome": "clean_merged",
                        "summary": "",
                    },
                    {
                        "join_key": {"project": "demo-repo"},
                        "outcome": f"review_p1_{FAKE_GH_TOKEN}\nnewline",
                        "severity": f"p1_{FAKE_API_KEY}",
                        "source": "pr-review\nline2",
                        "timestamp": "2026-12-08T10:00:00Z",
                        "summary": "Caught missing edge-case validation.",
                    },
                    # Duplicate row in same outcomes ledger must be deduplicated.
                    {
                        "join_key": {"project": "demo-repo"},
                        "outcome": f"review_p1_{FAKE_GH_TOKEN}\nnewline",
                        "severity": f"p1_{FAKE_API_KEY}",
                        "source": "pr-review\nline2",
                        "timestamp": "2026-12-08T10:00:00Z",
                        "summary": "Caught missing edge-case validation.",
                    },
                ],
            )

            # Run in-place (--out == --spans) twice to verify atomic write + idempotency.
            self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(spans_path),
            )
            first_pass = _read_jsonl(spans_path)
            self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(spans_path),
            )
            second_pass = _read_jsonl(spans_path)
            self.assertEqual(first_pass, second_pass)

            span = second_pass[0]
            self.assertTrue(span["has_pivot"])
            self.assertEqual(span["pivot_kinds"], ["external_outcome"])
            self.assertEqual(len(span["external_outcomes"]), 2)
            self.assertEqual(span["text"].count("[EXTERNAL_OUTCOME]"), 2)
            self.assertNotIn(FAKE_GH_TOKEN, span["text"])
            self.assertNotIn(FAKE_API_KEY, span["text"])
            self.assertIn("<REDACTED_GH_TOKEN>", span["text"])
            self.assertIn("<REDACTED_SK>", span["text"])
            # Header newlines flattened onto a single line.
            self.assertIn("source=pr-review line2", span["text"])

    def test_skeleton_metadata_propagates_to_spans_and_bad_skeleton_does_not_write_spans(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            skel_path = tmp / "skeletons.jsonl"
            bad_skel_path = tmp / "bad-skeletons.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            out_spans = tmp / "out-spans.jsonl"
            out_skels = tmp / "out-skels.jsonl"

            _write_jsonl(
                spans_path,
                [
                    {
                        "id": "s1@L1-8",
                        "session_id": "s1",
                        "l_start": 1,
                        "l_end": 8,
                        "has_pivot": False,
                        "text": "SPAN s1@L1-8\nfinal",
                    }
                ],
            )
            _write_jsonl(
                skel_path,
                [
                    {
                        "id": "s1",
                        "branch": "feat/enrich-h4",
                        "text": "SESSION s1\nfinal",
                    }
                ],
            )
            bad_skel_path.write_text("{broken json\n", encoding="utf-8")
            _write_jsonl(
                outcomes_path,
                [
                    {
                        "join_key": {"branch": "feat/enrich-h4"},
                        "outcome": "ci_failed",
                        "summary": "Branch CI failed on integration test.",
                    }
                ],
            )

            # Fail-closed before writing --out when --skeletons is malformed.
            self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_spans),
                "--skeletons",
                str(bad_skel_path),
                "--skeletons-out",
                str(out_skels),
                expected=2,
            )
            self.assertFalse(out_spans.exists())
            self.assertFalse(out_skels.exists())

            # Valid skeleton metadata match enriches both skeleton and session's span.
            stdout, _ = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_spans),
                "--skeletons",
                str(skel_path),
                "--skeletons-out",
                str(out_skels),
            )
            summary = json.loads(stdout)
            self.assertEqual(summary["sessions_enriched"], 1)
            self.assertEqual(summary["skeletons_enriched"], 1)
            self.assertEqual(summary["pivots_promoted"], 1)
            (enriched_span,) = _read_jsonl(out_spans)
            self.assertTrue(enriched_span["has_pivot"])
            self.assertIn(
                "Branch CI failed on integration test.", enriched_span["text"]
            )

    def test_negative_external_outcome_survives_l0_filter_spans_even_under_strict(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            enriched_path = tmp / "spans-enriched.jsonl"
            l0_path = tmp / "l0-scored.jsonl"
            l1_out = tmp / "l1-candidates.jsonl"

            _write_jsonl(
                spans_path,
                [
                    {
                        "id": "s_silent@L1-20",
                        "session_id": "s_silent",
                        "l_start": 1,
                        "l_end": 20,
                        "has_pivot": False,
                        "text": "SPAN s_silent@L1-20\n[L20 ASST] Done.",
                    },
                    {
                        "id": "s_clean@L1-10",
                        "session_id": "s_clean",
                        "l_start": 1,
                        "l_end": 10,
                        "has_pivot": False,
                        "text": "SPAN s_clean@L1-10\n[L10 ASST] Done.",
                    },
                ],
            )
            _write_jsonl(
                outcomes_path,
                [
                    {
                        "join_key": {"session_id": "s_silent"},
                        "outcome": "review_p1",
                        "summary": "Silent failure caught by external reviewer.",
                    },
                    {
                        "join_key": {"session_id": "s_clean"},
                        "outcome": "clean_merged",
                        "summary": "Merged cleanly.",
                    },
                ],
            )
            self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(enriched_path),
            )

            # Both sessions scored completely clean by L0 judge.
            low_judgment = {
                "ok": True,
                "answers": {
                    "anomaly_probe": {"type": "predicate", "probability": 0.01},
                    "user_correction_probe": {"type": "predicate", "probability": 0.01},
                    "session_category": {
                        "type": "choice",
                        "choice": "routine_clean",
                        "probabilities": {"routine_clean": 0.99},
                    },
                    "durability": {"type": "score", "score": 0.0},
                },
            }
            _write_jsonl(
                l0_path,
                [
                    {"id": "s_silent", "hook_errors": 0, "judgment": low_judgment},
                    {"id": "s_clean", "hook_errors": 0, "judgment": low_judgment},
                ],
            )

            stdout, _ = self._run(
                "mine",
                "filter-spans",
                "--l0",
                str(l0_path),
                "--spans",
                str(enriched_path),
                "--strict",
                "--output",
                str(l1_out),
            )
            report = json.loads(stdout)
            self.assertEqual(report["l1_selected_spans"], 1)
            selected = _read_jsonl(l1_out)
            self.assertEqual([sp["id"] for sp in selected], ["s_silent@L1-20"])

    def test_url_userinfo_and_signed_query_scrubbed_and_cross_record_join_conflict(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            spans_path = tmp / "spans.jsonl"
            skel_path = tmp / "skeletons.jsonl"
            outcomes_path = tmp / "outcomes.jsonl"
            out_spans = tmp / "out-spans.jsonl"
            out_skels = tmp / "out-skels.jsonl"

            _write_jsonl(
                spans_path,
                [
                    {
                        "id": "s1@L1-10",
                        "session_id": "s1",
                        "repo": "demo-repo",
                        "l_start": 1,
                        "l_end": 10,
                        "has_pivot": False,
                        "text": "SPAN s1@L1-10\nok",
                    },
                    {
                        "id": "s_conflict@L1-10",
                        "session_id": "s_conflict",
                        "branch": "feat/other",
                        "l_start": 1,
                        "l_end": 10,
                        "has_pivot": False,
                        "text": "SPAN s_conflict@L1-10\nok",
                    },
                ],
            )
            _write_jsonl(
                skel_path,
                [
                    {
                        "id": "s1",
                        "branch": "feat/split-key",
                        "text": "SESSION s1\nok",
                    },
                    {
                        "id": "s_conflict",
                        "branch": "feat/target",
                        "text": "SESSION s_conflict\nok",
                    },
                ],
            )
            _write_jsonl(
                outcomes_path,
                [
                    # Split multi-field join_key: repo on span + branch on skeleton -> must match.
                    {
                        "join_key": {"repo": "demo-repo", "branch": "feat/split-key"},
                        "outcome": "ci_failed",
                        "summary": "Signed artifact URL failed.",
                        "url": "https://user:superpass@example.org/artifacts/log.txt?X-Amz-Signature=deadbeef&sig=abc123&page=1",
                    },
                    # Conflicting branch between span (feat/other) and skeleton (feat/target) -> must NOT match.
                    {
                        "join_key": {"branch": "feat/target"},
                        "outcome": "review_p1",
                        "summary": "Must not match conflicting session.",
                    },
                ],
            )

            stdout, _ = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_spans),
                "--skeletons",
                str(skel_path),
                "--skeletons-out",
                str(out_skels),
            )
            summary = json.loads(stdout)
            self.assertEqual(summary["sessions_enriched"], 1)
            self.assertEqual(summary["outcomes_matched"], 1)
            self.assertEqual(summary["outcomes_unmatched"], 1)

            enriched = _read_jsonl(out_spans)
            url = enriched[0]["external_outcomes"][0]["url"]
            self.assertNotIn("superpass", url)
            self.assertNotIn("deadbeef", url)
            self.assertNotIn("abc123", url)
            self.assertIn("<REDACTED_AUTH>@example.org", url)
            self.assertIn("X-Amz-Signature=<REDACTED_QUERY>", url)
            self.assertIn("sig=<REDACTED_QUERY>", url)
            self.assertIn("page=1", url)
            self.assertNotIn("external_outcomes", enriched[1])

            # Unsafe path aliases must fail closed without touching files.
            _, err_alias = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(outcomes_path),
                expected=2,
            )
            self.assertIn("--outcomes", err_alias)

            _, err_overlap = self._run(
                "history",
                "enrich",
                "--spans",
                str(spans_path),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(out_spans),
                "--skeletons",
                str(skel_path),
                "--skeletons-out",
                str(out_spans),
                expected=2,
            )
            self.assertIn("--skeletons-out", err_overlap)

            # Span missing top-level session_id must fail closed.
            bad_span = tmp / "bad-span.jsonl"
            _write_jsonl(bad_span, [{"id": "only-id", "text": "SPAN only-id"}])
            _, err_sid = self._run(
                "history",
                "enrich",
                "--spans",
                str(bad_span),
                "--outcomes",
                str(outcomes_path),
                "--out",
                str(tmp / "unused.jsonl"),
                expected=2,
            )
            self.assertIn("session_id", err_sid)


if __name__ == "__main__":
    unittest.main()
