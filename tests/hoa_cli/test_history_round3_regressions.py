"""Round 3 regression tests for legacy cursor immutable=1 fallback and AGY prefix-strip ordinals."""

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


def _create_agy_db(
    db_path: Path,
    *,
    summaries: list[tuple[str, str, str, str, str, str, str, str, int]],
    fts_rows: list[tuple[str, int, int, int, str, str]] = (),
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
        db.commit()


class HistoryRound3RegressionTests(unittest.TestCase):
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

    def test_legacy_txt_cursor_not_advanced_on_immutable_fallback_with_explicit_since(
        self,
    ) -> None:
        """Legacy timestamp cursors must not advance past prior watermark on immutable=1 fallback."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-sessions" / "legacy-wal-store"
            db_path = store / "conversation_summaries.db"
            _create_agy_db(
                db_path,
                summaries=[
                    (
                        "conv-old",
                        "Old task",
                        "Old answer",
                        "2026-11-01T10:00:00Z",
                        "file:///repos/legacy-app",
                        "IDLE",
                        "proj-leg",
                        "",
                        0,
                    ),
                ],
                fts_rows=[("conv-old", 0, 1, 2, "Old prompt", "Old reply")],
            )
            with closing(sqlite3.connect(db_path)) as writer:
                writer.execute("PRAGMA journal_mode=WAL").fetchone()
                writer.execute("PRAGMA wal_autocheckpoint=0").fetchone()
                writer.execute(
                    "INSERT INTO conversation_summaries ("
                    "conversation_id, title, preview, last_modified_time, workspace_uris, "
                    "status, project_id, parent_conversation_id, nesting_depth"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "conv-wal-missed",
                        "Missed WAL task",
                        "Missed WAL preview",
                        "2026-12-06T10:00:00Z",
                        "file:///repos/legacy-app",
                        "IDLE",
                        "proj-leg",
                        "",
                        0,
                    ),
                )
                writer.execute(
                    "INSERT INTO conversations_fts ("
                    "conversation_id, chunk_index, chunk_first_step, chunk_last_step, user_body, agent_body"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "conv-wal-missed",
                        0,
                        1,
                        2,
                        "LEGACY_WAL_PROMPT",
                        "LEGACY_WAL_REPLY",
                    ),
                )
                writer.commit()

                legacy_cursor = tmp / "cursor.txt"
                prior_wm = "2026-12-05T00:00:00+00:00"
                later_since = "2026-12-08T00:00:00+00:00"
                legacy_cursor.write_text(prior_wm + "\n", encoding="utf-8")

                real_connect = sqlite3.connect

                def _busy_then_immutable(database, *args, **kwargs):
                    if (
                        isinstance(database, str)
                        and "mode=ro" in database
                        and "immutable=1" not in database
                    ):
                        exc = sqlite3.OperationalError("database is locked")
                        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
                        raise exc
                    return real_connect(database, *args, **kwargs)

                # Case 1: existing legacy .txt cursor + later --since under immutable=1 stays at prior_wm.
                out1 = tmp / "out1"
                with patch.object(
                    agy_mod.sqlite3, "connect", side_effect=_busy_then_immutable
                ):
                    stdout1, _ = self._run(
                        "history",
                        "extract",
                        "--agy-root",
                        str(tmp / "agy-sessions"),
                        "--cursor-file",
                        str(legacy_cursor),
                        "--since",
                        later_since,
                        "--out-dir",
                        str(out1),
                    )
                m1 = json.loads(stdout1)
                self.assertTrue(m1.get("cursor_watermark_held"))
                self.assertEqual(m1["cursor_written"], prior_wm)
                self.assertEqual(
                    legacy_cursor.read_text(encoding="utf-8").strip(), prior_wm
                )

                # Subsequent cursor-only recovery catches the WAL row at 2026-12-06.
                out2 = tmp / "out2"
                stdout2, _ = self._run(
                    "history",
                    "extract",
                    "--agy-root",
                    str(tmp / "agy-sessions"),
                    "--cursor-file",
                    str(legacy_cursor),
                    "--out-dir",
                    str(out2),
                )
                m2 = json.loads(stdout2)
                self.assertNotIn("cursor_watermark_held", m2)
                self.assertEqual(m2["skeleton_count"], 1)
                (sk2,) = self._rows(out2 / "skeletons.jsonl")
                self.assertTrue(sk2["id"].endswith(":conv-wal-missed"))
                self.assertIn("LEGACY_WAL_PROMPT", sk2["text"])

                # Case 2: nonexistent legacy cursor + --since under immutable=1 must NOT write --since.
                fresh_cursor = tmp / "fresh-cursor.txt"
                out3 = tmp / "out3"
                with patch.object(
                    agy_mod.sqlite3, "connect", side_effect=_busy_then_immutable
                ):
                    stdout3, _ = self._run(
                        "history",
                        "extract",
                        "--agy-root",
                        str(tmp / "agy-sessions"),
                        "--cursor-file",
                        str(fresh_cursor),
                        "--since",
                        later_since,
                        "--out-dir",
                        str(out3),
                    )
                m3 = json.loads(stdout3)
                self.assertTrue(m3.get("cursor_watermark_held"))
                self.assertIsNone(m3["cursor_written"])
                self.assertFalse(fresh_cursor.exists())

                # Case 3: legacy .txt cursor with earlier --since under immutable=1 clamps to min(prior, --since).
                backfill_cursor = tmp / "backfill-cursor.txt"
                backfill_cursor.write_text(later_since + "\n", encoding="utf-8")
                out4 = tmp / "out4"
                with patch.object(
                    agy_mod.sqlite3, "connect", side_effect=_busy_then_immutable
                ):
                    stdout4, _ = self._run(
                        "history",
                        "extract",
                        "--agy-root",
                        str(tmp / "agy-sessions"),
                        "--cursor-file",
                        str(backfill_cursor),
                        "--since",
                        prior_wm,
                        "--out-dir",
                        str(out4),
                    )
                m4 = json.loads(stdout4)
                self.assertTrue(m4.get("cursor_watermark_held"))
                self.assertEqual(m4["cursor_written"], prior_wm)
                self.assertEqual(
                    backfill_cursor.read_text(encoding="utf-8").strip(), prior_wm
                )

                # Case 4: corrupt legacy cursor + --since remains tolerated and does not advance on immutable=1.
                corrupt_cursor = tmp / "corrupt-cursor.txt"
                corrupt_cursor.write_text("not-a-timestamp\n", encoding="utf-8")
                out5 = tmp / "out5"
                with patch.object(
                    agy_mod.sqlite3, "connect", side_effect=_busy_then_immutable
                ):
                    stdout5, _ = self._run(
                        "history",
                        "extract",
                        "--agy-root",
                        str(tmp / "agy-sessions"),
                        "--cursor-file",
                        str(corrupt_cursor),
                        "--since",
                        later_since,
                        "--out-dir",
                        str(out5),
                    )
                m5 = json.loads(stdout5)
                self.assertTrue(m5.get("cursor_watermark_held"))
                self.assertIsNone(m5["cursor_written"])

                # Case 5: fresh JSON cursor + --since under immutable=1 keeps last_run_at=None (never advances).
                fresh_json = tmp / "fresh-cursor.json"
                out6 = tmp / "out6"
                with patch.object(
                    agy_mod.sqlite3, "connect", side_effect=_busy_then_immutable
                ):
                    stdout6, _ = self._run(
                        "history",
                        "extract",
                        "--agy-root",
                        str(tmp / "agy-sessions"),
                        "--cursor-file",
                        str(fresh_json),
                        "--since",
                        later_since,
                        "--out-dir",
                        str(out6),
                    )
                m6 = json.loads(stdout6)
                self.assertTrue(m6.get("cursor_watermark_held"))
                self.assertIsNone(m6["cursor_written"])
                self.assertIsNone(
                    json.loads(fresh_json.read_text(encoding="utf-8"))["last_run_at"]
                )

    def test_agy_strip_prefix_regex_keeps_sqlite_show_ordinals_aligned(self) -> None:
        """Stripping an FTS user entry completely via --strip-prefix-regex must keep span and show ordinals aligned."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-sessions" / "strip-store"
            db_path = store / "conversation_summaries.db"
            _create_agy_db(
                db_path,
                summaries=[
                    (
                        "conv-strip-only-user",
                        "Fallback title text",
                        "Fallback preview text",
                        "2026-12-10T10:00:00Z",
                        "file:///repos/strip-app",
                        "FAILED",
                        "proj-strip",
                        "",
                        0,
                    ),
                    (
                        "conv-strip-user-with-agent",
                        "Title with agent",
                        "Preview with agent",
                        "2026-12-10T10:01:00Z",
                        "file:///repos/strip-app",
                        "FAILED",
                        "proj-strip",
                        "",
                        0,
                    ),
                    (
                        "conv-strip-only-user-idle",
                        "Fallback title idle",
                        "Fallback preview idle",
                        "2026-12-10T10:02:00Z",
                        "file:///repos/strip-app",
                        "IDLE",
                        "proj-strip",
                        "",
                        0,
                    ),
                ],
                fts_rows=[
                    # User text is stripped completely by --strip-prefix-regex; agent_body is empty.
                    ("conv-strip-only-user", 0, 0, 0, "[WRAPPER_ONLY]", ""),
                    # User text is stripped completely, while agent_body survives alongside abnormal STATUS.
                    (
                        "conv-strip-user-with-agent",
                        0,
                        0,
                        1,
                        "[WRAPPER_ONLY]",
                        "Surviving agent reply",
                    ),
                    # User text is stripped completely and status is IDLE -> no span emitted (no mismatched fallback).
                    ("conv-strip-only-user-idle", 0, 0, 0, "[WRAPPER_ONLY]", ""),
                ],
            )

            out = tmp / "out"
            stdout, _ = self._run(
                "history",
                "extract",
                "--agy-root",
                str(tmp / "agy-sessions"),
                "--strip-prefix-regex",
                r"^\[WRAPPER_ONLY\]\s*",
                "--out-dir",
                str(out),
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 2)
            self.assertEqual(manifest["coverage"]["agy"][0]["skipped_conversations"], 1)
            spans = {
                sp["session_id"].split(":")[-1]: sp
                for sp in self._rows(out / "spans.jsonl")
            }
            self.assertNotIn("conv-strip-only-user-idle", spans)

            # conv-strip-only-user: FTS had 1 raw row (ordinal 0), so STATUS is at ordinal 1 in both span and show.
            sp_only = spans["conv-strip-only-user"]
            self.assertEqual((sp_only["l_start"], sp_only["l_end"]), (1, 1))
            self.assertIn("[L1 ASST_STOP stop=failed]", sp_only["text"])
            show_only, _ = self._run(
                "history",
                "show",
                "--spans",
                str(out / "spans.jsonl"),
                sp_only["id"],
            )
            self.assertIn("1\tSTATUS\tFAILED", show_only)

            # conv-strip-user-with-agent: FTS had 2 raw rows (USER_BODY at 0, AGENT_BODY at 0),
            # so STATUS is at ordinal 2 in both span and show.
            sp_agent = spans["conv-strip-user-with-agent"]
            self.assertEqual((sp_agent["l_start"], sp_agent["l_end"]), (0, 2))
            self.assertIn("[L0 ASST] Surviving agent reply", sp_agent["text"])
            self.assertIn("[L2 ASST_STOP stop=failed]", sp_agent["text"])
            show_agent, _ = self._run(
                "history",
                "show",
                "--spans",
                str(out / "spans.jsonl"),
                sp_agent["id"],
            )
            self.assertIn("0\tAGENT_BODY\tSurviving agent reply", show_agent)
            self.assertIn("2\tSTATUS\tFAILED", show_agent)


if __name__ == "__main__":
    unittest.main()
