"""Idempotency, redaction, skeleton propagation, and L0-filter tests for hoa history enrich."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from .test_history_enrich import (
    FAKE_API_KEY,
    FAKE_GH_TOKEN,
    _HistoryEnrichBase,
    _read_jsonl,
    _write_jsonl,
)


class HistoryEnrichSafetyTests(_HistoryEnrichBase):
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
                    "anomaly_probe": {"type": "predicate", "value": False, "probability": 0.01},
                    "user_correction_probe": {"type": "predicate", "value": False, "probability": 0.01},
                    "session_category": {
                        "type": "choice",
                        "value": "routine_clean",
                        "probabilities": {"routine_clean": 0.99},
                    },
                    "durability": {"type": "score", "value": 0.0},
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
