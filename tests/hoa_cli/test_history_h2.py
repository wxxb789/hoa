"""Unit tests for H2 history extraction: prefix stripping, task briefs, silent-failure pivots, and JSON v2 cursor."""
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
from hoa_cli.history.cursor import CURSOR_VERSION

FAKE_TOKEN = "ghp_" + "b" * 28


class HistoryBriefPivotCursorTests(unittest.TestCase):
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
                    "GHC_DECISIONS_",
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
        with patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err):
            status = main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return out.getvalue(), err.getvalue()

    def _rows(self, path: Path) -> list[dict]:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_strip_prefix_regex_and_attach_brief_across_spans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            proj = tmp / "omp" / "proj"
            proj.mkdir(parents=True)
            preamble = "You are a dispatched worker.\n=== TASK ===\n"
            module_hdr = "<!-- module=standards -->\nStandard rules.\n---\n"
            real_brief = (
                f"# Goal\nRefactor parser without breaking token {FAKE_TOKEN}.\n"
                + ("Detail line explaining module invariants.\n" * 18)
                + "## Acceptance\nRun pytest -q and verify zero regressions.\n"
            )
            records: list[dict] = [
                {"type": "session", "id": "brief1"},
                {"type": "message", "message": {"role": "user", "content": preamble + module_hdr + real_brief}},
            ]
            for i in range(1, 16):
                records.append({
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": f"Progress step {i}: " + ("narrative " * 45)}],
                    },
                })
            (proj / "brief1.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n", encoding="utf-8")

            out = tmp / "out"
            self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--strip-prefix-regex", r"(?s)^You are a dispatched worker\.\s*=== TASK ===\s*",
                "--strip-prefix-regex", r"(?s)^<!-- module=[^>]+-->.*?---\s*",
                "--attach-brief",
                "--brief-chars", "420",
                "--max-span-chars", "1600",
                "--out-dir", str(out),
            )
            skeleton, = self._rows(out / "skeletons.jsonl")
            spans = self._rows(out / "spans.jsonl")
            self.assertGreaterEqual(len(spans), 2)
            brief = skeleton["brief_excerpt"]
            self.assertLessEqual(len(brief), 420)
            self.assertNotIn("dispatched worker", brief)
            self.assertNotIn("<!-- module=standards -->", brief)
            self.assertNotIn(FAKE_TOKEN, brief)
            self.assertIn("<REDACTED_GH_TOKEN>", brief)
            self.assertIn("# Goal", brief)
            self.assertIn("## Acceptance", brief)
            self.assertNotIn("dispatched worker", skeleton["text"])
            for span in spans:
                self.assertIn("[TASK_BRIEF]", span["text"])
                self.assertIn("# Goal", span["text"])
                # Brief is embedded inside span text, not duplicated as a separate span metadata field.
                self.assertNotIn("brief_excerpt", span)

            # Single-line long brief preserves head + tail up to --brief-chars.
            proj_single = tmp / "omp_single" / "proj"
            proj_single.mkdir(parents=True)
            single_line_brief = "HEAD_MARKER " + ("word " * 120) + "TAIL_MARKER"
            (proj_single / "s1.jsonl").write_text(
                "\n".join(map(json.dumps, [
                    {"type": "session", "id": "s1"},
                    {"type": "message", "message": {"role": "user", "content": single_line_brief}},
                    {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}},
                ])) + "\n",
                encoding="utf-8",
            )
            out_single = tmp / "out_single"
            self._run(
                "history", "extract", "--omp-root", str(tmp / "omp_single"),
                "--brief-chars", "220", "--out-dir", str(out_single),
            )
            sk_single, = self._rows(out_single / "skeletons.jsonl")
            self.assertIn("HEAD_MARKER", sk_single["brief_excerpt"])
            self.assertIn("TAIL_MARKER", sk_single["brief_excerpt"])
            self.assertLessEqual(len(sk_single["brief_excerpt"]), 220)

            # --brief-chars 0 disables brief_excerpt and [TASK_BRIEF].
            out_zero = tmp / "out_zero"
            self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--attach-brief",
                "--brief-chars", "0",
                "--out-dir", str(out_zero),
            )
            sk_zero, = self._rows(out_zero / "skeletons.jsonl")
            spans_zero = self._rows(out_zero / "spans.jsonl")
            self.assertNotIn("brief_excerpt", sk_zero)
            self.assertTrue(all("[TASK_BRIEF]" not in sp["text"] for sp in spans_zero))

            # Invalid --strip-prefix-regex and negative budgets fail with exit code 2.
            _, stderr = self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--strip-prefix-regex", "[unclosed",
                "--out-dir", str(tmp / "out_bad"),
                expected=2,
            )
            self.assertIn("invalid history regex", stderr)

            _, stderr_neg = self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--brief-chars", "-1",
                "--out-dir", str(tmp / "out_neg"),
                expected=2,
            )
            self.assertIn("--brief-chars", stderr_neg)

    def test_silent_failure_settlement_and_long_read_streak_pivots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            proj = tmp / "omp" / "proj"
            proj.mkdir(parents=True)
            records: list[dict] = [
                {"type": "session", "id": "silent1"},
                {"type": "message", "message": {"role": "user", "content": "Audit parser invariants"}},
            ]
            # 6 clean edit calls before the read-only streak.
            for i in range(1, 7):
                cid = f"e{i}"
                records.append({"type": "message", "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": f"Working step {i} " + ("details " * 40)},
                        {"type": "toolCall", "id": cid, "name": "edit", "arguments": {"path": f"src/f{i}.py"}},
                    ],
                }})
                records.append({"type": "message", "message": {
                    "role": "toolResult", "toolCallId": cid, "toolName": "edit", "isError": False,
                    "content": [{"type": "text", "text": "ok"}],
                }})
            # 26 consecutive read-only tool calls including a high-signal read (AGENTS.md),
            # a safe 2>/dev/null bash grep, and periodic brief assistant narration.
            for i in range(1, 27):
                cid = f"r{i}"
                if i == 10:
                    tname, targs = "read", {"path": "AGENTS.md"}
                elif i == 15:
                    tname, targs = "bash", {"command": "rg pattern src 2>/dev/null"}
                elif i % 2:
                    tname, targs = "read", {"path": f"src/mod{i}.py"}
                else:
                    tname, targs = "grep", {"pattern": "foo"}
                content: list[dict] = []
                if i in (5, 18):
                    content.append({"type": "text", "text": f"Checking module {i}..."})
                content.append({"type": "toolCall", "id": cid, "name": tname, "arguments": targs})
                records.append({"type": "message", "message": {"role": "assistant", "content": content}})
                records.append({"type": "message", "message": {
                    "role": "toolResult", "toolCallId": cid, "toolName": tname, "isError": False,
                    "content": [{"type": "text", "text": "line 1"}],
                }})
            records.append({"type": "message", "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "All checks passed and task is complete."}],
            }})
            (proj / "silent1.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n", encoding="utf-8")

            out = tmp / "out"
            manifest = json.loads(self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--max-span-chars", "1200",
                "--out-dir", str(out),
            )[0])
            self.assertEqual(manifest["skeleton_count"], 1)
            sk, = self._rows(out / "skeletons.jsonl")
            spans = self._rows(out / "spans.jsonl")
            self.assertEqual(sk["tool_errors"], 0)
            # Must produce a single consolidated 26-call LONG_READ_STREAK (not split by AGENTS.md or narration).
            self.assertEqual(sk["text"].count("LONG_READ_STREAK:"), 1)
            self.assertIn("LONG_READ_STREAK: 26 consecutive read-only tool calls", sk["text"])
            # High-signal read evidence inside the streak (AGENTS.md) is preserved alongside the streak marker.
            self.assertIn("TOOL_OK read(AGENTS.md)", sk["text"])
            self.assertIn("ASST] All checks passed", sk["text"])
            self.assertTrue(spans[-1]["has_pivot"])
            self.assertIn("settlement", spans[-1].get("pivot_kinds", []))
            self.assertTrue(any("long_read_streak" in sp.get("pivot_kinds", []) and sp["has_pivot"] for sp in spans))

            # Mutating `git branch new-feature` must NOT be classified as read-only (breaks read streak).
            from hoa_cli.history.steps import is_read_only_tool_call
            self.assertFalse(is_read_only_tool_call("bash", {"command": "git branch new-feature"}))
            self.assertTrue(is_read_only_tool_call("bash", {"command": "git branch --show-current"}))
            self.assertTrue(is_read_only_tool_call("bash", {"command": "git branch -a"}))

            # A session ending on a long_read_streak that contains an earlier tool_special call
            # must still cover up to the final read line in span l_end (not truncate at the special call's line).
            proj_tail = tmp / "omp_tail_streak" / "proj"
            proj_tail.mkdir(parents=True)
            tail_recs: list[dict] = [
                {"type": "session", "id": "tail_streak"},
                {"type": "message", "message": {"role": "user", "content": "Inspect all files"}},
            ]
            for i in range(1, 27):
                cid = f"tr{i}"
                targs = {"path": "AGENTS.md"} if i == 5 else {"path": f"src/m{i}.py"}
                tail_recs.append({"type": "message", "message": {
                    "role": "assistant", "content": [{"type": "toolCall", "id": cid, "name": "read", "arguments": targs}],
                }})
                tail_recs.append({"type": "message", "message": {
                    "role": "toolResult", "toolCallId": cid, "toolName": "read", "isError": False,
                    "content": [{"type": "text", "text": "ok"}],
                }})
            (proj_tail / "tail_streak.jsonl").write_text("\n".join(map(json.dumps, tail_recs)) + "\n", encoding="utf-8")
            out_tail = tmp / "out_tail_streak"
            self._run("history", "extract", "--omp-root", str(tmp / "omp_tail_streak"), "--out-dir", str(out_tail))
            tail_spans = self._rows(out_tail / "spans.jsonl")
            self.assertEqual(tail_spans[-1]["l_end"], len(tail_recs))
            self.assertIn("TOOL_OK read(AGENTS.md)", tail_spans[-1]["text"])

            # --long-read-streak 0 disables long_read_streak detection.
            out_disabled = tmp / "out_disabled"
            self._run(
                "history", "extract", "--omp-root", str(tmp / "omp"),
                "--long-read-streak", "0", "--out-dir", str(out_disabled),
            )
            sk_dis, = self._rows(out_disabled / "skeletons.jsonl")
            self.assertNotIn("LONG_READ_STREAK", sk_dis["text"])

            # Error-free session with no tool errors still emits a settlement pivot on the final span.
            proj2 = tmp / "omp2" / "proj"
            proj2.mkdir(parents=True)
            clean_records = [
                {"type": "session", "id": "clean_only"},
                {"type": "message", "message": {"role": "user", "content": "Ship feature X"}},
            ]
            for i in range(1, 10):
                clean_records.append({"type": "message", "message": {
                    "role": "assistant", "content": [{"type": "text", "text": f"Intermediate note {i} " + ("body " * 50)}],
                }})
            clean_records.append({"type": "message", "message": {
                "role": "assistant", "content": [{"type": "text", "text": "Done: feature X verified."}],
            }})
            (proj2 / "clean_only.jsonl").write_text("\n".join(map(json.dumps, clean_records)) + "\n", encoding="utf-8")
            out2 = tmp / "out2"
            self._run(
                "history", "extract", "--omp-root", str(tmp / "omp2"),
                "--max-span-chars", "1000", "--out-dir", str(out2),
            )
            clean_spans = self._rows(out2 / "spans.jsonl")
            self.assertGreaterEqual(len(clean_spans), 2)
            self.assertNotIn("USER]", clean_spans[-1]["text"])
            self.assertTrue(clean_spans[-1]["has_pivot"])
            self.assertIn("settlement", clean_spans[-1]["pivot_kinds"])

            # A session ending in a user turn (no assistant reply after it) must NOT mislabel an earlier assistant turn as settlement.
            proj3 = tmp / "omp3" / "proj"
            proj3.mkdir(parents=True)
            (proj3 / "mid_turn.jsonl").write_text(
                "\n".join(map(json.dumps, [
                    {"type": "session", "id": "mid"},
                    {"type": "message", "message": {"role": "user", "content": "Step 1"}},
                    {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "Early reply"}]}},
                    {"type": "message", "message": {"role": "user", "content": "Step 2 still running"}},
                ])) + "\n",
                encoding="utf-8",
            )
            # A session ending in a toolResult after assistant narration (no final assistant conclusion yet)
            # must NOT mark the pre-tool narration as settlement.
            (proj3 / "mid_tool.jsonl").write_text(
                "\n".join(map(json.dumps, [
                    {"type": "session", "id": "mid_tool"},
                    {"type": "message", "message": {"role": "user", "content": "Inspect file"}},
                    {"type": "message", "message": {"role": "assistant", "content": [
                        {"type": "text", "text": "Checking file..."},
                        {"type": "toolCall", "id": "c1", "name": "read", "arguments": {"path": "README.md"}},
                    ]}},
                    {"type": "message", "message": {
                        "role": "toolResult", "toolCallId": "c1", "toolName": "read", "isError": False,
                        "content": [{"type": "text", "text": "ok"}],
                    }},
                ])) + "\n",
                encoding="utf-8",
            )
            # An in-progress turn with assistant narration + pending toolCall (no toolResult yet, stopReason=toolUse)
            # must NOT be labeled settlement.
            (proj3 / "pending_tool.jsonl").write_text(
                "\n".join(map(json.dumps, [
                    {"type": "session", "id": "pending_tool"},
                    {"type": "message", "message": {"role": "user", "content": "Inspect failure"}},
                    {"type": "message", "message": {
                        "role": "assistant", "stopReason": "toolUse",
                        "content": [
                            {"type": "text", "text": "I will inspect the failure now."},
                            {"type": "toolCall", "id": "c2", "name": "bash", "arguments": {"command": "pytest -q"}},
                        ],
                    }},
                ])) + "\n",
                encoding="utf-8",
            )
            out3 = tmp / "out3"
            self._run("history", "extract", "--omp-root", str(tmp / "omp3"), "--out-dir", str(out3))
            mid_spans = self._rows(out3 / "spans.jsonl")
            self.assertTrue(all("settlement" not in sp.get("pivot_kinds", []) for sp in mid_spans))

    def test_json_line_offset_cursor_incremental_resume_truncation_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            proj = tmp / "omp" / "proj"
            proj.mkdir(parents=True)
            session_path = proj / "resumed.jsonl"
            short_path = proj / "growing.jsonl"
            cursor_path = tmp / "cursor.json"

            initial_lines = [
                json.dumps({"type": "session", "id": "resumed"}),
                json.dumps({"type": "model_change", "model": "acme/fast-model"}),
                json.dumps({"type": "message", "message": {"role": "user", "content": "ORIGINAL_CONTRACT: Keep parser deterministic."}}),
                json.dumps({"type": "message", "message": {
                    "role": "assistant", "provider": "acme", "model": "fast-model",
                    "content": [{"type": "text", "text": "Initial response."}],
                }}),
            ]
            session_path.write_text("\n".join(initial_lines) + "\n", encoding="utf-8")
            # Short session <= --min-lines 3 must NOT pin cursor before it grows past min_lines.
            short_lines = [
                json.dumps({"type": "session", "id": "growing"}),
                json.dumps({"type": "message", "message": {"role": "user", "content": "EARLY_PROMPT_MUST_NOT_DROP"}}),
            ]
            short_path.write_text("\n".join(short_lines) + "\n", encoding="utf-8")

            # Run 1: full extraction writes JSON v2 cursor with cached brief_excerpt for emitted file only.
            out1 = tmp / "out1"
            m1 = json.loads(self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--min-lines", "3",
                "--cursor-file", str(cursor_path),
                "--attach-brief",
                "--out-dir", str(out1),
            )[0])
            self.assertEqual((m1["skeleton_count"], m1["cursor_version"]), (1, CURSOR_VERSION))
            cursor_data = json.loads(cursor_path.read_text(encoding="utf-8"))
            self.assertEqual(cursor_data["version"], CURSOR_VERSION)
            self.assertIn("last_run_at", cursor_data)
            self.assertNotIn(str(short_path.resolve()), cursor_data["files"])
            entry = cursor_data["files"][str(session_path.resolve())]
            self.assertEqual(entry["lines"], 4)
            self.assertEqual(entry["size"], session_path.stat().st_size)
            self.assertEqual(entry["mtime_ns"], session_path.stat().st_mtime_ns)
            self.assertIn("ORIGINAL_CONTRACT", entry["brief_excerpt"])

            # Run 2: unchanged emitted file skipped; growing file now crosses min_lines and emits from line 1.
            with short_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "First reply."}]}}) + "\n")
                handle.write(json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "Second reply."}]}}) + "\n")
            out2 = tmp / "out2"
            m2 = json.loads(self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--min-lines", "3",
                "--cursor-file", str(cursor_path),
                "--attach-brief",
                "--out-dir", str(out2),
            )[0])
            self.assertEqual(m2["skeleton_count"], 1)
            sp_grow, = self._rows(out2 / "spans.jsonl")
            self.assertEqual((sp_grow["l_start"], sp_grow["l_end"]), (2, 4))
            self.assertIn("EARLY_PROMPT_MUST_NOT_DROP", sp_grow["text"])

            # Run 3: append resumed lines + an unterminated partial trailing JSON line (live-write race).
            appended_lines = [
                json.dumps({"type": "message", "message": {"role": "user", "content": "Follow-up tweak after review."}}),
                json.dumps({"type": "message", "message": {
                    "role": "assistant", "content": [{"type": "text", "text": "Applied follow-up tweak."}],
                }}),
            ]
            partial_prefix = '{"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "FLUSHED_LATER'
            with session_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write("\n".join(appended_lines) + "\n" + partial_prefix)

            out3 = tmp / "out3"
            m3 = json.loads(self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--cursor-file", str(cursor_path),
                "--model-regex", "fast-model",
                "--attach-brief",
                "--out-dir", str(out3),
            )[0])
            self.assertEqual(m3["skeleton_count"], 1)
            sk3, = self._rows(out3 / "skeletons.jsonl")
            sp3, = self._rows(out3 / "spans.jsonl")
            self.assertEqual((sp3["l_start"], sp3["l_end"]), (5, 6))
            self.assertNotIn("Initial response.", sp3["text"])
            self.assertIn("[TASK_BRIEF]\nORIGINAL_CONTRACT: Keep parser deterministic.\n[/TASK_BRIEF]", sp3["text"])
            self.assertIn("ORIGINAL_CONTRACT", sk3["brief_excerpt"])
            self.assertIn("Applied follow-up tweak.", sp3["text"])
            cursor_after_append = json.loads(cursor_path.read_text(encoding="utf-8"))
            self.assertEqual(cursor_after_append["files"][str(session_path.resolve())]["lines"], 6)

            # Finish flushing line 7 -> next run MUST capture line 7 without losing it.
            with session_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write('"}]}}\n')
            out3b = tmp / "out3b"
            m3b = json.loads(self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--cursor-file", str(cursor_path),
                "--model-regex", "fast-model",
                "--attach-brief",
                "--out-dir", str(out3b),
            )[0])
            self.assertEqual(m3b["skeleton_count"], 1)
            sp3b, = self._rows(out3b / "spans.jsonl")
            self.assertEqual((sp3b["l_start"], sp3b["l_end"]), (7, 7))
            self.assertIn("FLUSHED_LATER", sp3b["text"])

            # Run 4: truncate/rotate file (size shrinks) -> resets cleanly and re-parses from line 1.
            rotated_lines = [
                json.dumps({"type": "session", "id": "resumed-rotated"}),
                json.dumps({"type": "message", "message": {"role": "user", "content": "ROTATED_BRIEF: Fresh session."}}),
                json.dumps({"type": "message", "message": {
                    "role": "assistant", "content": [{"type": "text", "text": "Fresh answer."}],
                }}),
            ]
            session_path.write_text("\n".join(rotated_lines) + "\n", encoding="utf-8")
            out4 = tmp / "out4"
            m4 = json.loads(self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--cursor-file", str(cursor_path),
                "--attach-brief",
                "--out-dir", str(out4),
            )[0])
            self.assertEqual(m4["skeleton_count"], 1)
            sk4, = self._rows(out4 / "skeletons.jsonl")
            sp4, = self._rows(out4 / "spans.jsonl")
            self.assertEqual((sp4["l_start"], sp4["l_end"]), (2, 3))
            self.assertIn("ROTATED_BRIEF: Fresh session.", sk4["brief_excerpt"])
            self.assertIn("[TASK_BRIEF]\nROTATED_BRIEF: Fresh session.\n[/TASK_BRIEF]", sp4["text"])
            self.assertNotIn("ORIGINAL_CONTRACT", sp4["text"])
            cursor_after_rotate = json.loads(cursor_path.read_text(encoding="utf-8"))
            self.assertEqual(cursor_after_rotate["files"][str(session_path.resolve())]["lines"], 3)

            # Corrupt JSON cursor fails closed with exit code 2.
            bad_cursor = tmp / "bad.json"
            bad_cursor.write_text("{not-json", encoding="utf-8")
            _, err_bad = self._run(
                "history", "extract", "--omp-root", str(tmp / "omp"),
                "--cursor-file", str(bad_cursor), "--out-dir", str(tmp / "out_bad_cur"), expected=2,
            )
            self.assertIn("invalid JSON cursor", err_bad)

            # Legacy plain ISO timestamp stored at a .json path is accepted and upgraded to the current version on save.
            legacy_json_ts = tmp / "legacy-ts.json"
            legacy_json_ts.write_text("2025-01-01T00:00:00+00:00\n", encoding="utf-8")
            out_upgrade = tmp / "out_upgrade"
            m_up = json.loads(self._run(
                "history", "extract", "--omp-root", str(tmp / "omp"),
                "--cursor-file", str(legacy_json_ts), "--out-dir", str(out_upgrade),
            )[0])
            self.assertEqual(m_up["cursor_version"], CURSOR_VERSION)
            upgraded = json.loads(legacy_json_ts.read_text(encoding="utf-8"))
            self.assertEqual(upgraded["version"], CURSOR_VERSION)

    def test_claude_and_codex_incremental_cursor_and_legacy_txt_cursor_compat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            # Claude session with incremental append carrying tool_use and model identity across window.
            claude_proj = tmp / "claude" / "proj"
            claude_proj.mkdir(parents=True)
            claude_file = claude_proj / "c1.jsonl"
            claude_file.write_text(
                "\n".join(map(json.dumps, [
                    {"type": "user", "message": {"role": "user", "content": "CLAUDE_CONTRACT: Fix parser."}},
                    {"type": "assistant", "message": {
                        "role": "assistant", "model": "vendor/claude-fast",
                        "content": [{"type": "tool_use", "id": "tu1", "name": "bash", "input": {"command": "pytest -q"}}],
                    }},
                    {"type": "user", "message": {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": "tu1", "is_error": False, "content": "ok"},
                    ]}},
                ])) + "\n",
                encoding="utf-8",
            )
            # Codex standalone rollouts: one allowed, one denied (denied path must NEVER enter cursor.json).
            codex_root = tmp / "codex"
            codex_root.mkdir()
            allowed_rollout = codex_root / "rollout-ok.jsonl"
            denied_rollout = codex_root / "rollout-denied.jsonl"
            allowed_rollout.write_text(
                "\n".join(map(json.dumps, [
                    {"type": "session_meta", "payload": {"id": "ok1", "cwd": "/repos/public"}},
                    {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "text": "CODEX_CONTRACT: Audit tests."}}},
                    {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "text": "First pass done."}}},
                ])) + "\n",
                encoding="utf-8",
            )
            denied_rollout.write_text(
                "\n".join(map(json.dumps, [
                    {"type": "session_meta", "payload": {"id": "no1", "cwd": "/repos/excluded"}},
                    {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "text": "SECRET_EXCLUDED"}}},
                ])) + "\n",
                encoding="utf-8",
            )

            cursor_json = tmp / "shared-cursor.json"
            out1 = tmp / "out1"
            self._run(
                "history", "extract",
                "--claude-root", str(tmp / "claude"),
                "--codex-root", str(codex_root),
                "--deny-regex", "excluded",
                "--cursor-file", str(cursor_json),
                "--attach-brief",
                "--out-dir", str(out1),
            )
            cur_data = json.loads(cursor_json.read_text(encoding="utf-8"))
            self.assertNotIn(str(denied_rollout.resolve()), cur_data["files"])
            self.assertIn(str(claude_file.resolve()), cur_data["files"])
            self.assertIn(str(allowed_rollout.resolve()), cur_data["files"])

            # Append tool_result referencing pre-window tool_use in Claude, and a resumed assistant turn in Codex.
            with claude_file.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps({
                    "type": "user", "message": {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": "tu1", "is_error": True, "content": "exit 1"},
                    ]},
                }) + "\n")
            with allowed_rollout.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps({
                    "type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "text": "Resumed codex fix."}},
                }) + "\n")

            out2 = tmp / "out2"
            self._run(
                "history", "extract",
                "--claude-root", str(tmp / "claude"),
                "--codex-root", str(codex_root),
                "--deny-regex", "excluded",
                "--cursor-file", str(cursor_json),
                "--attach-brief",
                "--out-dir", str(out2),
            )
            spans2 = {sp["runtime"]: sp for sp in self._rows(out2 / "spans.jsonl")}
            self.assertEqual(set(spans2), {"claude-code", "codex"})
            self.assertIn("CLAUDE_CONTRACT: Fix parser.", spans2["claude-code"]["text"])
            self.assertIn("TOOL_ERR bash(pytest -q)", spans2["claude-code"]["text"])
            self.assertEqual(spans2["claude-code"]["models"], ["claude-fast"])
            self.assertIn("CODEX_CONTRACT: Audit tests.", spans2["codex"]["text"])
            self.assertIn("Resumed codex fix.", spans2["codex"]["text"])
            self.assertEqual(spans2["codex"]["l_start"], 4)

            # Plain-timestamp .txt cursor compatibility remains intact.
            txt_cursor = tmp / "legacy-cursor.txt"
            out_txt1 = tmp / "out_txt1"
            m_txt1 = json.loads(self._run(
                "history", "extract",
                "--claude-root", str(tmp / "claude"),
                "--cursor-file", str(txt_cursor),
                "--out-dir", str(out_txt1),
            )[0])
            self.assertEqual(m_txt1["skeleton_count"], 1)
            self.assertNotIn("cursor_version", m_txt1)
            # Push file mtime strictly before cursor timestamp -> skipped on second run.
            os.utime(claude_file, (1_700_000_000, 1_700_000_000))
            out_txt2 = tmp / "out_txt2"
            m_txt2 = json.loads(self._run(
                "history", "extract",
                "--claude-root", str(tmp / "claude"),
                "--cursor-file", str(txt_cursor),
                "--out-dir", str(out_txt2),
            )[0])
            self.assertEqual(m_txt2["skeleton_count"], 0)

    def test_cross_cursor_read_streak_and_claude_multiblock_brief(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            # 1. Read-only streak crossing a JSON cursor boundary (24 pre-window + 1 appended = 25).
            proj = tmp / "omp" / "proj"
            proj.mkdir(parents=True)
            log = proj / "cross_streak.jsonl"
            cursor_path = tmp / "cursor.json"
            recs: list[dict] = [
                {"type": "session", "id": "cross"},
                {"type": "message", "message": {"role": "user", "content": "Inspect codebase"}},
            ]
            for i in range(1, 25):
                cid = f"r{i}"
                recs.append({"type": "message", "message": {
                    "role": "assistant", "content": [{"type": "toolCall", "id": cid, "name": "read", "arguments": {"path": f"src/f{i}.py"}}],
                }})
                recs.append({"type": "message", "message": {
                    "role": "toolResult", "toolCallId": cid, "toolName": "read", "isError": False,
                    "content": [{"type": "text", "text": "ok"}],
                }})
            log.write_text("\n".join(map(json.dumps, recs)) + "\n", encoding="utf-8")
            out1 = tmp / "out1"
            self._run("history", "extract", "--omp-root", str(tmp / "omp"), "--cursor-file", str(cursor_path), "--out-dir", str(out1))
            spans1 = self._rows(out1 / "spans.jsonl")
            self.assertTrue(all("long_read_streak" not in sp.get("pivot_kinds", []) for sp in spans1))

            # Append 25th read call -> resumed span MUST fire long_read_streak with total count 25.
            with log.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps({"type": "message", "message": {
                    "role": "assistant", "content": [{"type": "toolCall", "id": "r25", "name": "read", "arguments": {"path": "src/f25.py"}}],
                }}) + "\n")
                handle.write(json.dumps({"type": "message", "message": {
                    "role": "toolResult", "toolCallId": "r25", "toolName": "read", "isError": False,
                    "content": [{"type": "text", "text": "ok"}],
                }}) + "\n")
            out2 = tmp / "out2"
            self._run("history", "extract", "--omp-root", str(tmp / "omp"), "--cursor-file", str(cursor_path), "--out-dir", str(out2))
            sp2, = self._rows(out2 / "spans.jsonl")
            self.assertTrue(sp2["has_pivot"])
            self.assertIn("long_read_streak", sp2.get("pivot_kinds", []))
            self.assertIn("LONG_READ_STREAK: 25 consecutive read-only tool calls", sp2["text"])

            # 2. Claude multi-block first user message retains ALL text blocks in brief_excerpt (both full and incremental).
            c_proj = tmp / "claude" / "proj"
            c_proj.mkdir(parents=True)
            c_log = c_proj / "multi.jsonl"
            c_cursor = tmp / "claude-cursor.json"
            c_log.write_text(
                "\n".join(map(json.dumps, [
                    {"type": "user", "message": {"role": "user", "content": [
                        {"type": "text", "text": "Implement this feature:"},
                        {"type": "text", "text": "Requirements: preserve deterministic output and run tests."},
                    ]}},
                    {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Working on it."}]}},
                    {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Initial draft done."}]}},
                ])) + "\n",
                encoding="utf-8",
            )
            out_c1 = tmp / "out_c1"
            self._run(
                "history", "extract", "--claude-root", str(tmp / "claude"),
                "--cursor-file", str(c_cursor), "--attach-brief", "--out-dir", str(out_c1),
            )
            sk_c1, = self._rows(out_c1 / "skeletons.jsonl")
            self.assertIn("Implement this feature:", sk_c1["brief_excerpt"])
            self.assertIn("Requirements: preserve deterministic output and run tests.", sk_c1["brief_excerpt"])

            with c_log.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps({"type": "assistant", "message": {
                    "role": "assistant", "content": [{"type": "text", "text": "Resumed completion."}],
                }}) + "\n")
            out_c2 = tmp / "out_c2"
            self._run(
                "history", "extract", "--claude-root", str(tmp / "claude"),
                "--cursor-file", str(c_cursor), "--attach-brief", "--out-dir", str(out_c2),
            )
            sp_c2, = self._rows(out_c2 / "spans.jsonl")
            self.assertIn("Implement this feature:", sp_c2["text"])
            self.assertIn("Requirements: preserve deterministic output and run tests.", sp_c2["text"])
