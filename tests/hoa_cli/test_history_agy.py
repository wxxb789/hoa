"""Offline unit tests for streaming pre-window extraction, AGY SQLite/JSONL adapter, and neutral readable skip list."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hoa_cli.cli import main
from hoa_cli.history import agy as agy_mod
from hoa_cli.history import claude as claude_mod
from hoa_cli.history import omp as omp_mod
from hoa_cli.history import steps as steps_mod
from hoa_cli.history.trajectory import (
    DEFAULT_READABLE_SKIP_PREFIXES,
    _format_readable_record,
)

FAKE_TOKEN = "ghp_" + "c" * 28


def _create_agy_db(
    db_path: Path,
    *,
    summaries: list[tuple[str, str, str, str, str, str, str, str, int]],
    fts_rows: list[tuple[str, int, int, int, str, str]] = (),
    parents: list[tuple[str, str]] = (),
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, "
            "title TEXT NOT NULL DEFAULT '', "
            "preview TEXT NOT NULL DEFAULT '', "
            "step_count INTEGER NOT NULL DEFAULT 0, "
            "last_modified_time DATETIME NOT NULL, "
            "workspace_uris TEXT NOT NULL, "
            "status TEXT NOT NULL DEFAULT '', "
            "source TEXT NOT NULL DEFAULT '', "
            "project_id TEXT NOT NULL DEFAULT '', "
            "parent_conversation_id TEXT NOT NULL DEFAULT '', "
            "nesting_depth INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE conversations_fts ("
            "conversation_id TEXT, chunk_index INTEGER, chunk_first_step INTEGER, "
            "chunk_last_step INTEGER, user_body TEXT, agent_body TEXT)"
        )
        db.execute(
            "CREATE TABLE conversation_parents ("
            "conversation_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL)"
        )
        for row in summaries:
            cid, title, preview, modified, ws, status, proj_id, parent_id, depth = row
            db.execute(
                "INSERT INTO conversation_summaries ("
                "conversation_id, title, preview, last_modified_time, workspace_uris, "
                "status, project_id, parent_conversation_id, nesting_depth"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, title, preview, modified, ws, status, proj_id, parent_id, depth),
            )
        for row in fts_rows:
            db.execute(
                "INSERT INTO conversations_fts ("
                "conversation_id, chunk_index, chunk_first_step, chunk_last_step, user_body, agent_body"
                ") VALUES (?, ?, ?, ?, ?, ?)",
                row,
            )
        for cid, pid in parents:
            db.execute(
                "INSERT INTO conversation_parents (conversation_id, parent_id) VALUES (?, ?)",
                (cid, pid),
            )
        db.commit()


class StreamingAndAgyHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.xdg = self.enterContext(tempfile.TemporaryDirectory())

    def _run(
        self, *args: str, expected: int = 0, extra_env: dict[str, str] | None = None
    ) -> tuple[str, str]:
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
        if extra_env:
            env.update(extra_env)
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            status = main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return out.getvalue(), err.getvalue()

    def _rows(self, path: Path) -> list[dict]:
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_streaming_pre_window_skips_redact_and_matches_multi_chunk_streaks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            omp_proj = tmp / "omp" / "proj"
            omp_proj.mkdir(parents=True)
            omp_log = omp_proj / "stream.jsonl"
            claude_proj = tmp / "claude" / "proj"
            claude_proj.mkdir(parents=True)
            claude_log = claude_proj / "cstream.jsonl"

            # Chunk 1: user brief + 20 read-only calls (with sensitive text that must NOT be redacted when skipped).
            omp_chunk1: list[dict] = [
                {"type": "session", "id": "stream1"},
                {
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": "Investigate streaming cursor",
                    },
                },
            ]
            claude_chunk1: list[dict] = [
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": "Investigate claude streaming",
                    },
                },
            ]
            for i in range(1, 21):
                cid = f"r{i}"
                omp_chunk1.append(
                    {
                        "type": "message",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "toolCall",
                                    "id": cid,
                                    "name": "read",
                                    "arguments": {"path": f"src/f{i}.py"},
                                }
                            ],
                        },
                    }
                )
                omp_chunk1.append(
                    {
                        "type": "message",
                        "message": {
                            "role": "toolResult",
                            "toolCallId": cid,
                            "toolName": "read",
                            "isError": False,
                            "content": [
                                {
                                    "type": "text",
                                    "text": f"PRE_WINDOW_OMP_BODY_{i} {FAKE_TOKEN}",
                                }
                            ],
                        },
                    }
                )
                claude_chunk1.append(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": cid,
                                    "name": "read",
                                    "input": {"path": f"src/c{i}.py"},
                                }
                            ],
                        },
                    }
                )
                claude_chunk1.append(
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": cid,
                                    "is_error": False,
                                    "content": f"PRE_WINDOW_CLAUDE_BODY_{i} {FAKE_TOKEN}",
                                }
                            ],
                        },
                    }
                )
            omp_log.write_text(
                "\n".join(map(json.dumps, omp_chunk1)) + "\n", encoding="utf-8"
            )
            claude_log.write_text(
                "\n".join(map(json.dumps, claude_chunk1)) + "\n", encoding="utf-8"
            )

            cursor = tmp / "cursor.json"
            self._run(
                "history",
                "extract",
                "--omp-root",
                str(tmp / "omp"),
                "--claude-root",
                str(tmp / "claude"),
                "--cursor-file",
                str(cursor),
                "--out-dir",
                str(tmp / "out1"),
            )

            # Chunk 2: append 3 more read-only calls (streak = 23, below default 25).
            def _append_reads(start_i: int, end_i: int) -> None:
                with omp_log.open("a", encoding="utf-8", newline="\n") as fh:
                    for i in range(start_i, end_i + 1):
                        cid = f"r{i}"
                        fh.write(
                            json.dumps(
                                {
                                    "type": "message",
                                    "message": {
                                        "role": "assistant",
                                        "content": [
                                            {
                                                "type": "toolCall",
                                                "id": cid,
                                                "name": "read",
                                                "arguments": {"path": f"src/f{i}.py"},
                                            }
                                        ],
                                    },
                                }
                            )
                            + "\n"
                        )
                        fh.write(
                            json.dumps(
                                {
                                    "type": "message",
                                    "message": {
                                        "role": "toolResult",
                                        "toolCallId": cid,
                                        "toolName": "read",
                                        "isError": False,
                                        "content": [
                                            {"type": "text", "text": f"IN_WIN_OMP_{i}"}
                                        ],
                                    },
                                }
                            )
                            + "\n"
                        )
                with claude_log.open("a", encoding="utf-8", newline="\n") as fh:
                    for i in range(start_i, end_i + 1):
                        cid = f"r{i}"
                        fh.write(
                            json.dumps(
                                {
                                    "type": "assistant",
                                    "message": {
                                        "role": "assistant",
                                        "content": [
                                            {
                                                "type": "tool_use",
                                                "id": cid,
                                                "name": "read",
                                                "input": {"path": f"src/c{i}.py"},
                                            }
                                        ],
                                    },
                                }
                            )
                            + "\n"
                        )
                        fh.write(
                            json.dumps(
                                {
                                    "type": "user",
                                    "message": {
                                        "role": "user",
                                        "content": [
                                            {
                                                "type": "tool_result",
                                                "tool_use_id": cid,
                                                "is_error": False,
                                                "content": f"IN_WIN_CLAUDE_{i}",
                                            }
                                        ],
                                    },
                                }
                            )
                            + "\n"
                        )

            _append_reads(21, 23)
            self._run(
                "history",
                "extract",
                "--omp-root",
                str(tmp / "omp"),
                "--claude-root",
                str(tmp / "claude"),
                "--cursor-file",
                str(cursor),
                "--out-dir",
                str(tmp / "out2"),
            )
            spans2 = self._rows(tmp / "out2" / "spans.jsonl")
            self.assertTrue(
                all(
                    "long_read_streak" not in sp.get("pivot_kinds", []) for sp in spans2
                )
            )

            # Chunk 3: append 2 more read-only calls -> total streak reaches 25 across 3 chunks!
            # Spy on redact_text and verify ZERO pre-window tool outputs are ever passed to redact_text.
            _append_reads(24, 25)
            redacted_inputs: list[str] = []
            orig_redact = steps_mod.redact_text

            def _spy_redact(text: str, extra=None) -> str:
                redacted_inputs.append(text)
                return orig_redact(text, extra)

            with (
                patch.object(steps_mod, "redact_text", side_effect=_spy_redact),
                patch.object(claude_mod, "redact_text", side_effect=_spy_redact),
            ):
                self._run(
                    "history",
                    "extract",
                    "--omp-root",
                    str(tmp / "omp"),
                    "--claude-root",
                    str(tmp / "claude"),
                    "--cursor-file",
                    str(cursor),
                    "--out-dir",
                    str(tmp / "out3"),
                )

            # Verify redact_text was NEVER called on any skipped pre-window tool result body!
            self.assertFalse(
                any(
                    "PRE_WINDOW_OMP_BODY_" in s or "PRE_WINDOW_CLAUDE_BODY_" in s
                    for s in redacted_inputs
                ),
                f"redact_text was called on skipped pre-window lines: {[s for s in redacted_inputs if 'PRE_WINDOW_' in s][:3]}",
            )
            spans3 = {
                sp["runtime"]: sp for sp in self._rows(tmp / "out3" / "spans.jsonl")
            }
            self.assertEqual(set(spans3), {"omp", "claude-code"})
            for runtime, sp in spans3.items():
                self.assertTrue(sp["has_pivot"], runtime)
                self.assertIn("long_read_streak", sp.get("pivot_kinds", []), runtime)
                self.assertIn(
                    "LONG_READ_STREAK: 25 consecutive read-only tool calls",
                    sp["text"],
                    runtime,
                )

            # Verify direct parse_omp_steps / parse_claude_steps pre-window error resets streak without redact_text.
            err_log = omp_proj / "err_reset.jsonl"
            err_log.write_text(
                "\n".join(
                    map(
                        json.dumps,
                        [
                            {"type": "session", "id": "err_reset"},
                            {
                                "type": "message",
                                "message": {
                                    "role": "assistant",
                                    "content": [
                                        {
                                            "type": "toolCall",
                                            "id": "a1",
                                            "name": "read",
                                            "arguments": {"path": "a.py"},
                                        }
                                    ],
                                },
                            },
                            {
                                "type": "message",
                                "message": {
                                    "role": "toolResult",
                                    "toolCallId": "a1",
                                    "toolName": "read",
                                    "isError": False,
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": "Exit code: 2 PRE_ERR_BODY",
                                        }
                                    ],
                                },
                            },
                            {
                                "type": "message",
                                "message": {
                                    "role": "assistant",
                                    "stopReason": "error",
                                    "errorMessage": "PRE_STOP_ERR_SECRET",
                                },
                            },
                            {
                                "type": "message",
                                "message": {
                                    "role": "assistant",
                                    "content": [{"type": "text", "text": "Recovered."}],
                                },
                            },
                        ],
                    )
                )
                + "\n",
                encoding="utf-8",
            )
            seen_direct: list[str] = []
            with patch.object(
                steps_mod,
                "redact_text",
                side_effect=lambda t, e=None: (
                    seen_direct.append(t),
                    orig_redact(t, e),
                )[1],
            ):
                meta_err, _ = omp_mod.parse_omp_steps(err_log, start_line=5)
            self.assertEqual(meta_err["pre_window_read_streak"], 0)
            self.assertFalse(
                any(
                    "PRE_ERR_BODY" in s or "PRE_STOP_ERR_SECRET" in s
                    for s in seen_direct
                )
            )

    def test_agy_sqlite_and_jsonl_adapter_extract_show_and_env_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            # Container layout (like Orca agy-sessions/<store>/) with two conversations:
            # 1) JSONL-backed transcript with tool_calls, GENERIC exit_code error, and redaction.
            # 2) SQLite-only conversation backed by conversations_fts + parent link.
            # 3) Denied workspace skipped by --deny-regex.
            store = tmp / "agy-sessions" / "sess-hash-01"
            db_path = store / "conversation_summaries.db"
            _create_agy_db(
                db_path,
                summaries=[
                    (
                        "conv-jsonl-1",
                        "Fix parser",
                        "Fixed it",
                        "2026-12-01T10:00:00Z",
                        "file:///repos/demo-app",
                        "IDLE",
                        "proj-demo",
                        "",
                        0,
                    ),
                    (
                        "conv-sqlite-2",
                        "Audit cache",
                        "Cache report",
                        "2026-12-02T10:00:00Z",
                        "file:///repos/demo-app",
                        "IDLE",
                        "proj-demo",
                        "conv-jsonl-1",
                        1,
                    ),
                    (
                        "conv-denied-3",
                        "Private task",
                        "Secret body",
                        "2026-12-02T12:00:00Z",
                        "file:///repos/private-vault",
                        "IDLE",
                        "proj-priv",
                        "",
                        0,
                    ),
                ],
                fts_rows=[
                    (
                        "conv-sqlite-2",
                        0,
                        1,
                        2,
                        "Audit cache invalidation",
                        "Verified TTL and bounds.",
                    ),
                ],
            )
            tr_path = (
                store
                / "brain"
                / "conv-jsonl-1"
                / ".system_generated"
                / "logs"
                / "transcript.jsonl"
            )
            tr_path.parent.mkdir(parents=True)
            tr_path.write_text(
                "\n".join(
                    map(
                        json.dumps,
                        [
                            {
                                "step_index": 0,
                                "type": "USER_INPUT",
                                "status": "DONE",
                                "content": f"Fix parser token {FAKE_TOKEN}",
                            },
                            {
                                "step_index": 1,
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "model": "google/gemini-pro",
                                "tool_calls": [
                                    {
                                        "name": "run_command",
                                        "args": {"command": "pytest -q"},
                                    }
                                ],
                            },
                            {
                                "step_index": 2,
                                "type": "GENERIC",
                                "status": "DONE",
                                "exit_code": 1,
                                "content": "FAILED test_parser.py",
                            },
                            {
                                "step_index": 3,
                                "type": "PLANNER_RESPONSE",
                                "status": "DONE",
                                "model": "google/gemini-pro",
                                "content": "Fixed parser bug.",
                            },
                        ],
                    )
                )
                + "\n",
                encoding="utf-8",
            )

            out = tmp / "out"
            stdout, _ = self._run(
                "history",
                "extract",
                "--deny-regex",
                "private-vault",
                "--out-dir",
                str(out),
                extra_env={agy_mod.AGY_DIR_ENV: str(tmp / "agy-sessions")},
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 2)
            agy_cov = manifest["coverage"]["agy"][0]
            self.assertEqual(agy_cov["status"], "available")
            self.assertEqual(agy_cov["stores"], 1)
            self.assertEqual(agy_cov["included_conversations"], 2)
            self.assertEqual(agy_cov["skipped_conversations"], 1)
            self.assertEqual(agy_cov["jsonl_backed"], 1)
            self.assertEqual(agy_cov["sqlite_backed"], 1)

            skeletons = {sk["id"]: sk for sk in self._rows(out / "skeletons.jsonl")}
            self.assertEqual(len(skeletons), 2)
            jsonl_sk = next(
                sk for sk in skeletons.values() if sk["id"].endswith(":conv-jsonl-1")
            )
            sqlite_sk = next(
                sk for sk in skeletons.values() if sk["id"].endswith(":conv-sqlite-2")
            )
            self.assertEqual(jsonl_sk["runtime"], "agy")
            self.assertEqual(jsonl_sk["tool_errors"], 1)
            self.assertEqual(jsonl_sk["models"], ["gemini-pro"])
            self.assertEqual(jsonl_sk["providers"], ["google"])
            self.assertNotIn(FAKE_TOKEN, jsonl_sk["text"])
            self.assertIn("<REDACTED_GH_TOKEN>", jsonl_sk["text"])
            self.assertIn("TOOL_ERR", jsonl_sk["text"])
            self.assertEqual(sqlite_sk["parent_session"], "conv-jsonl-1")
            self.assertTrue(sqlite_sk["is_subagent"])
            self.assertIn("Audit cache invalidation", sqlite_sk["text"])

            # `hoa history show` works for SQLite-backed `#conversation=` spans too.
            spans = self._rows(out / "spans.jsonl")
            sqlite_span = next(
                sp for sp in spans if sp["session_id"].endswith(":conv-sqlite-2")
            )
            show_out, _ = self._run(
                "history",
                "show",
                "--spans",
                str(out / "spans.jsonl"),
                sqlite_span["id"],
            )
            self.assertIn("USER_BODY\tAudit cache invalidation", show_out)
            self.assertIn("AGENT_BODY\tVerified TTL and bounds.", show_out)

            # default_agy_dir() honors HOA_HISTORY_AGY_DIR and falls back cleanly without hardcoded personal paths.
            self.assertEqual(
                agy_mod.default_agy_dir({agy_mod.AGY_DIR_ENV: str(store)}), store
            )
            self.assertEqual(
                agy_mod.default_agy_dir({}),
                Path.home() / ".gemini" / "antigravity-cli",
            )

    def test_show_readable_formats_jsonl_backed_agy_transcript_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-store"
            _create_agy_db(
                store / "conversation_summaries.db",
                summaries=[
                    (
                        "conv-readable",
                        "Readable AGY span",
                        "Readable preview",
                        "2026-12-03T10:00:00Z",
                        "file:///repos/demo",
                        "IDLE",
                        "proj-demo",
                        "",
                        0,
                    ),
                ],
            )
            transcript = (
                store
                / "brain"
                / "conv-readable"
                / ".system_generated"
                / "logs"
                / "transcript.jsonl"
            )
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text(
                "\n".join(
                    json.dumps(row)
                    for row in [
                        {
                            "step_index": 0,
                            "type": "USER_INPUT",
                            "status": "DONE",
                            "content": "Investigate AGY readable output",
                        },
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "model": "google/gemini-pro",
                            "content": "Running targeted test suite.",
                            "tool_calls": [
                                {
                                    "name": "run_command",
                                    "args": {"command": "pytest -q tests/test_demo.py"},
                                }
                            ],
                        },
                        {
                            "step_index": 2,
                            "type": "GENERIC",
                            "status": "DONE",
                            "tool_name": "run_command",
                            "exit_code": 1,
                            "content": "FAILED tests/test_demo.py::test_case",
                        },
                        {
                            "step_index": 3,
                            "type": "ERROR",
                            "status": "ERROR",
                            "content": "Backend transport timeout",
                        },
                        {
                            "step_index": 4,
                            "type": "PLANNER_RESPONSE",
                            "status": "ABORTED",
                            "error": "interrupted by user",
                            "content": "Stopping before retry.",
                        },
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            out = tmp / "out"
            self._run(
                "history",
                "extract",
                "--agy-root",
                str(store),
                "--out-dir",
                str(out),
            )
            spans = self._rows(out / "spans.jsonl")
            agy_span = next(
                sp for sp in spans if sp["session_id"].endswith(":conv-readable")
            )
            readable, _ = self._run(
                "history",
                "show",
                "--spans",
                str(out / "spans.jsonl"),
                "--format",
                "readable",
                agy_span["id"],
            )
            self.assertIn("L1\t[USER] Investigate AGY readable output", readable)
            self.assertIn("L2\t[ASSISTANT] Running targeted test suite.", readable)
            self.assertIn("L2\t[TOOL_CALL] run_command(command)", readable)
            self.assertIn(
                "L3\t[TOOL_ERR run_command] exit=1 FAILED tests/test_demo.py::test_case",
                readable,
            )
            self.assertIn("L4\t[SYS:error] Backend transport timeout", readable)
            self.assertIn("L5\t[ASSISTANT] Stopping before retry.", readable)
            self.assertIn(
                "L5\t[ASST_STOP stop=aborted] (interrupted by user)", readable
            )

    def test_readable_record_has_no_paseo_coupling_and_supports_custom_skip_prefixes(
        self,
    ) -> None:
        self.assertEqual(DEFAULT_READABLE_SKIP_PREFIXES, ("<system-",))
        raw_sys = json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "user",
                    "content": "<system-note>skip</system-note>",
                },
            }
        )
        raw_host = json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "user",
                    "content": "<paseo-system>visible by default</paseo-system>",
                },
            }
        )
        self.assertEqual(_format_readable_record(1, raw_sys), [])
        # Neutral core does NOT hardcode host-specific `<paseo-system` framing.
        self.assertEqual(
            _format_readable_record(2, raw_host),
            ["L2\t[USER] <paseo-system>visible by default</paseo-system>"],
        )
        # Callers can still supply custom skip_prefixes if desired.
        self.assertEqual(
            _format_readable_record(
                2, raw_host, skip_prefixes=("<system-", "<paseo-system")
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
