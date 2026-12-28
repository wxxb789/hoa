"""Boundary regression tests for sources rotation safety and AGY SQLite/JSONL edge cases."""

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
from hoa_cli.history import cursor as cursor_mod
from hoa_cli.history import omp as omp_mod
from hoa_cli.history import sources as sources_mod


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


class HistoryAgyBoundaryRegressionTests(unittest.TestCase):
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

    def test_sources_rotation_between_probe_and_parse_does_not_skip_lines(self) -> None:
        """Rotating a JSONL file between probe and parse must never drop lines 1-2."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            log = tmp / "session.jsonl"
            cursor_path = tmp / "cursor.json"

            original = [
                {"type": "session", "id": "orig"},
                {
                    "type": "message",
                    "message": {"role": "user", "content": "ORIG_LINE_2"},
                },
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "ORIG_LINE_3"}],
                    },
                },
            ]
            log.write_text(
                "\n".join(map(json.dumps, original)) + "\n", encoding="utf-8"
            )

            cursor_state = cursor_mod.load_cursor(cursor_path)
            scope = sources_mod.Scope(cursor=cursor_state, min_lines=1)
            first = sources_mod.parse_with_cursor(log, scope, omp_mod.parse_omp_steps)
            self.assertIsNotNone(first)
            sources_mod.commit_cursor_update(first[0])

            with log.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(
                    json.dumps(
                        {
                            "type": "message",
                            "message": {
                                "role": "assistant",
                                "content": [{"type": "text", "text": "ORIG_LINE_4"}],
                            },
                        }
                    )
                    + "\n"
                )

            rotated = [
                {"type": "session", "id": "rotated"},
                {
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": "ROTATED_LINE_2_MUST_NOT_DROP",
                    },
                },
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "ROTATED_LINE_3"}],
                    },
                },
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "ROTATED_LINE_4"}],
                    },
                },
            ]
            rotated_bytes = ("\n".join(map(json.dumps, rotated)) + "\n").encode("utf-8")
            rotated_once = False
            orig_parse = omp_mod.parse_omp_steps

            def _parse_with_midflight_rotation(path: Path, *args, **kwargs):
                nonlocal rotated_once
                if not rotated_once:
                    rotated_once = True
                    tmp_rot = tmp / "rotated.tmp"
                    tmp_rot.write_bytes(rotated_bytes)
                    try:
                        os.replace(tmp_rot, path)
                    except PermissionError:
                        # Windows locks open files against replace; simulate an in-place rewrite on the
                        # same file so the open handle now reads rotated bytes on rewind and parse.
                        path.write_bytes(rotated_bytes)
                        stream_stats = kwargs.get("stream_stats")
                        if isinstance(stream_stats, dict) and "_stream" in stream_stats:
                            stream_stats["_stream"].seek(0)
                            kwargs["max_bytes"] = len(rotated_bytes)
                return orig_parse(path, *args, **kwargs)

            second = sources_mod.parse_with_cursor(
                log, scope, _parse_with_midflight_rotation
            )
            self.assertIsNotNone(second)
            meta2, steps2 = second
            sources_mod.commit_cursor_update(meta2)
            texts2 = "\n".join(s["text"] for s in steps2)
            if "ROTATED_LINE_2_MUST_NOT_DROP" in texts2:
                self.assertIn("ROTATED_LINE_2_MUST_NOT_DROP", texts2)
                self.assertIn("ROTATED_LINE_3", texts2)
            else:
                self.assertIn("ORIG_LINE_4", texts2)
                third = sources_mod.parse_with_cursor(
                    log, scope, omp_mod.parse_omp_steps
                )
                self.assertIsNotNone(third)
                _, steps3 = third
                texts3 = "\n".join(s["text"] for s in steps3)
                self.assertIn("ROTATED_LINE_2_MUST_NOT_DROP", texts3)
                self.assertIn("ROTATED_LINE_3", texts3)

    def test_agy_immutable_fallback_holds_sqlite_watermark_and_recovers_wal_records(
        self,
    ) -> None:
        """Falling back to immutable=1 on a live WAL store must NOT advance last_run_at."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-sessions" / "wal-store"
            db_path = store / "conversation_summaries.db"
            _create_agy_db(
                db_path,
                summaries=[
                    (
                        "conv-base",
                        "Base task",
                        "Base answer",
                        "2026-12-01T10:00:00Z",
                        "file:///repos/wal-app",
                        "IDLE",
                        "proj-wal",
                        "",
                        0,
                    ),
                ],
                fts_rows=[("conv-base", 0, 1, 2, "Base prompt", "Base reply")],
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
                        "conv-wal-new",
                        "WAL task",
                        "WAL preview",
                        "2026-12-10T10:00:00Z",
                        "file:///repos/wal-app",
                        "IDLE",
                        "proj-wal",
                        "",
                        0,
                    ),
                )
                writer.execute(
                    "INSERT INTO conversations_fts ("
                    "conversation_id, chunk_index, chunk_first_step, chunk_last_step, user_body, agent_body"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    ("conv-wal-new", 0, 1, 2, "WAL_USER_PROMPT", "WAL_AGENT_REPLY"),
                )
                writer.commit()

                cursor = tmp / "cursor.json"
                prior_wm = "2026-12-05T00:00:00+00:00"
                cursor.write_text(
                    json.dumps({"version": 2, "last_run_at": prior_wm, "files": {}})
                    + "\n",
                    encoding="utf-8",
                )

                real_connect = sqlite3.connect
                calls = {"n": 0}

                def _busy_then_immutable(database, *args, **kwargs):
                    if (
                        isinstance(database, str)
                        and "mode=ro" in database
                        and "immutable=1" not in database
                    ):
                        calls["n"] += 1
                        exc = sqlite3.OperationalError("database is locked")
                        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
                        raise exc
                    return real_connect(database, *args, **kwargs)

                out1 = tmp / "out1"
                with patch.object(
                    agy_mod.sqlite3, "connect", side_effect=_busy_then_immutable
                ):
                    stdout1, stderr1 = self._run(
                        "history",
                        "extract",
                        "--agy-root",
                        str(tmp / "agy-sessions"),
                        "--cursor-file",
                        str(cursor),
                        "--out-dir",
                        str(out1),
                    )
                self.assertGreaterEqual(calls["n"], 1)
                self.assertIn("immutable", stderr1)
                m1 = json.loads(stdout1)
                self.assertTrue(m1.get("cursor_watermark_held"))
                self.assertEqual(m1["cursor_written"], prior_wm)
                self.assertEqual(m1["skeleton_count"], 0)
                saved1 = json.loads(cursor.read_text(encoding="utf-8"))
                self.assertEqual(saved1["last_run_at"], prior_wm)

                out2 = tmp / "out2"
                stdout2, _ = self._run(
                    "history",
                    "extract",
                    "--agy-root",
                    str(tmp / "agy-sessions"),
                    "--cursor-file",
                    str(cursor),
                    "--out-dir",
                    str(out2),
                )
                m2 = json.loads(stdout2)
                self.assertNotIn("cursor_watermark_held", m2)
                self.assertEqual(m2["skeleton_count"], 1)
                (sk2,) = self._rows(out2 / "skeletons.jsonl")
                self.assertTrue(sk2["id"].endswith(":conv-wal-new"))
                self.assertIn("WAL_USER_PROMPT", sk2["text"])
                saved2 = json.loads(cursor.read_text(encoding="utf-8"))
                self.assertNotEqual(saved2["last_run_at"], prior_wm)

    def test_agy_since_mtime_filter_remains_active_with_json_cursor(self) -> None:
        """DB-linked AGY JSONL transcripts must honor explicit --since mtime filtering with a JSON cursor."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-sessions" / "since-store"
            db_path = store / "conversation_summaries.db"
            _create_agy_db(
                db_path,
                summaries=[
                    (
                        "conv-old-2009",
                        "Old task",
                        "Old preview",
                        "2026-12-01T10:00:00Z",
                        "file:///repos/demo-app",
                        "IDLE",
                        "proj-demo",
                        "",
                        0,
                    ),
                    (
                        "conv-fresh",
                        "Fresh task",
                        "Fresh preview",
                        "2026-12-10T10:00:00Z",
                        "file:///repos/demo-app",
                        "IDLE",
                        "proj-demo",
                        "",
                        0,
                    ),
                ],
            )
            for cid, label in (
                ("conv-old-2009", "OLD_2009_CONTENT"),
                ("conv-fresh", "FRESH_CONTENT"),
            ):
                tr = (
                    store
                    / "brain"
                    / cid
                    / ".system_generated"
                    / "logs"
                    / "transcript_full.jsonl"
                )
                tr.parent.mkdir(parents=True)
                tr.write_text(
                    "\n".join(
                        map(
                            json.dumps,
                            [
                                {
                                    "step_index": 0,
                                    "type": "USER_INPUT",
                                    "status": "DONE",
                                    "content": label,
                                },
                                {
                                    "step_index": 1,
                                    "type": "PLANNER_RESPONSE",
                                    "status": "DONE",
                                    "content": f"Reply {label}",
                                },
                            ],
                        )
                    )
                    + "\n",
                    encoding="utf-8",
                )
            old_tr = (
                store
                / "brain"
                / "conv-old-2009"
                / ".system_generated"
                / "logs"
                / "transcript_full.jsonl"
            )
            os.utime(old_tr, (1_234_567_890, 1_234_567_890))

            out = tmp / "out"
            cursor = tmp / "cursor.json"
            stdout, _ = self._run(
                "history",
                "extract",
                "--agy-root",
                str(tmp / "agy-sessions"),
                "--cursor-file",
                str(cursor),
                "--since",
                "2026-01-01",
                "--out-dir",
                str(out),
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 1)
            (sk,) = self._rows(out / "skeletons.jsonl")
            self.assertTrue(sk["id"].endswith(":conv-fresh"))
            self.assertNotIn("OLD_2009_CONTENT", sk["text"])

    def test_agy_error_and_interruption_statuses_emit_anomaly_pivot_notes(self) -> None:
        """Upstream step status: ERROR is a failure; CANCELED, INTERRUPTED, HALTED interrupt."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            tr = tmp / "anomalies.jsonl"
            tr.write_text(
                "\n".join(
                    map(
                        json.dumps,
                        [
                            {
                                "step_index": 0,
                                "type": "USER_INPUT",
                                "status": "DONE",
                                "content": "Run job",
                            },
                            {
                                "step_index": 1,
                                "type": "PLANNER_RESPONSE",
                                "status": "ERROR",
                                "content": "Partial output",
                            },
                            {
                                "step_index": 2,
                                "type": "PLANNER_RESPONSE",
                                "status": "INTERRUPTED",
                            },
                            {
                                "step_index": 3,
                                "type": "PLANNER_RESPONSE",
                                "status": "CANCELED",
                            },
                            {
                                "step_index": 4,
                                "type": "PLANNER_RESPONSE",
                                "status": "FAILED",
                            },
                        ],
                    )
                )
                + "\n",
                encoding="utf-8",
            )
            meta, steps = agy_mod.parse_agy_transcript_steps(tr)
            self.assertEqual(meta["stop_anomalies"], 3)
            failed_step = next(s for s in steps if s["line"] == 2)
            cancelled_step = next(s for s in steps if s["line"] == 3)
            canceled_step = next(s for s in steps if s["line"] == 4)
            self.assertTrue(failed_step["pivot"])
            self.assertIn("stop=error: error", failed_step["text"])
            self.assertTrue(cancelled_step["pivot"])
            self.assertEqual(cancelled_step["kind"], "assistant_stop")
            self.assertIn("stop=aborted: interrupted", cancelled_step["text"])
            self.assertTrue(canceled_step["pivot"])
            self.assertIn("stop=aborted: canceled", canceled_step["text"])
            # FAILED is not an upstream step status.
            self.assertFalse(any(s["line"] == 5 for s in steps))

    def test_agy_show_minimal_schema_without_preview_and_ordinal_bounds(self) -> None:
        """read_agy_evidence / show must work on minimal schemas missing preview and respect start..end."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-sessions" / "minimal-store"
            db_path = store / "conversation_summaries.db"
            db_path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(db_path)) as db:
                db.execute(
                    "CREATE TABLE conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, "
                    "title TEXT, "
                    "workspace_uris TEXT, "
                    "status TEXT)"
                )
                db.execute(
                    "INSERT INTO conversation_summaries (conversation_id, title, workspace_uris, status) "
                    "VALUES (?, ?, ?, ?)",
                    ("conv-min", "Minimal title", "file:///repos/min-app", "ERROR"),
                )
                db.commit()

            out = tmp / "out"
            stdout, _ = self._run(
                "history",
                "extract",
                "--agy-root",
                str(tmp / "agy-sessions"),
                "--out-dir",
                str(out),
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 1)
            (span,) = self._rows(out / "spans.jsonl")
            show_out, _ = self._run(
                "history",
                "show",
                "--spans",
                str(out / "spans.jsonl"),
                span["id"],
            )
            self.assertIn("0\tTITLE\tMinimal title", show_out)
            self.assertIn("1\tSTATUS\tERROR", show_out)
            self.assertEqual(
                list(agy_mod.read_agy_evidence(db_path, "conv-min", 0, 0)),
                [(0, "TITLE", "Minimal title")],
            )
            self.assertEqual(
                list(agy_mod.read_agy_evidence(db_path, "conv-min", 1, 1)),
                [(1, "STATUS", "ERROR")],
            )
            self.assertEqual(
                list(agy_mod.read_agy_evidence(db_path, "conv-min", 2, 2)),
                [],
            )
            self.assertEqual(
                list(agy_mod.read_agy_evidence(db_path, "conv-min", 5, 10)),
                [],
            )
            self.assertEqual(
                list(agy_mod.read_agy_evidence(db_path, "conv-min", -2, -1)),
                [],
            )
            self.assertEqual(
                list(agy_mod.read_agy_evidence(db_path, "conv-min", 2, 0)),
                [],
            )

    def test_agy_show_status_only_schema_emits_status_at_ordinal_zero(self) -> None:
        """Status-only SQLite summary schemas must emit STATUS at ordinal 0 in both span and show."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-sessions" / "status-only-store"
            db_path = store / "conversation_summaries.db"
            db_path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(db_path)) as db:
                db.execute(
                    "CREATE TABLE conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, "
                    "workspace_uris TEXT, "
                    "status TEXT)"
                )
                db.execute(
                    "INSERT INTO conversation_summaries (conversation_id, workspace_uris, status) "
                    "VALUES (?, ?, ?)",
                    ("conv-status-only", "file:///repos/status-app", "CANCELED"),
                )
                db.commit()

            out = tmp / "out"
            stdout, _ = self._run(
                "history",
                "extract",
                "--agy-root",
                str(tmp / "agy-sessions"),
                "--out-dir",
                str(out),
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 1)
            (span,) = self._rows(out / "spans.jsonl")
            self.assertEqual(span["l_start"], 0)
            self.assertEqual(span["l_end"], 0)
            show_out, _ = self._run(
                "history",
                "show",
                "--spans",
                str(out / "spans.jsonl"),
                span["id"],
            )
            self.assertIn("0\tSTATUS\tCANCELED", show_out)
            self.assertEqual(
                list(agy_mod.read_agy_evidence(db_path, "conv-status-only", 0, 0)),
                [(0, "STATUS", "CANCELED")],
            )

    def test_agy_explicit_since_immutable_fallback_lowers_watermark_for_cursor_recovery(
        self,
    ) -> None:
        """An explicit --since earlier than stored last_run_at under immutable=1 must lower the watermark so cursor-only recovery catches missed WAL rows."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            store = tmp / "agy-sessions" / "backfill-wal-store"
            db_path = store / "conversation_summaries.db"
            _create_agy_db(
                db_path,
                summaries=[
                    (
                        "conv-old",
                        "Old task",
                        "Old answer",
                        "2026-11-01T10:00:00Z",
                        "file:///repos/backfill-app",
                        "IDLE",
                        "proj-bf",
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
                        "conv-wal-between",
                        "Backfill WAL task",
                        "Backfill WAL preview",
                        "2026-12-03T10:00:00Z",
                        "file:///repos/backfill-app",
                        "IDLE",
                        "proj-bf",
                        "",
                        0,
                    ),
                )
                writer.execute(
                    "INSERT INTO conversations_fts ("
                    "conversation_id, chunk_index, chunk_first_step, chunk_last_step, user_body, agent_body"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "conv-wal-between",
                        0,
                        1,
                        2,
                        "BACKFILL_WAL_PROMPT",
                        "BACKFILL_WAL_REPLY",
                    ),
                )
                writer.commit()

                cursor = tmp / "cursor.json"
                newer_wm = "2026-12-10T00:00:00+00:00"
                backfill_since = "2026-12-01T00:00:00+00:00"
                cursor.write_text(
                    json.dumps({"version": 2, "last_run_at": newer_wm, "files": {}})
                    + "\n",
                    encoding="utf-8",
                )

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
                        str(cursor),
                        "--since",
                        backfill_since,
                        "--out-dir",
                        str(out1),
                    )
                m1 = json.loads(stdout1)
                self.assertTrue(m1.get("cursor_watermark_held"))
                self.assertEqual(m1["cursor_written"], backfill_since)
                self.assertEqual(m1["skeleton_count"], 0)
                saved1 = json.loads(cursor.read_text(encoding="utf-8"))
                self.assertEqual(saved1["last_run_at"], backfill_since)

                # Subsequent cursor-only run (no --since) must recover the WAL row between --since and newer_wm.
                out2 = tmp / "out2"
                stdout2, _ = self._run(
                    "history",
                    "extract",
                    "--agy-root",
                    str(tmp / "agy-sessions"),
                    "--cursor-file",
                    str(cursor),
                    "--out-dir",
                    str(out2),
                )
                m2 = json.loads(stdout2)
                self.assertNotIn("cursor_watermark_held", m2)
                self.assertEqual(m2["skeleton_count"], 1)
                (sk2,) = self._rows(out2 / "skeletons.jsonl")
                self.assertTrue(sk2["id"].endswith(":conv-wal-between"))
                self.assertIn("BACKFILL_WAL_PROMPT", sk2["text"])

    def test_sources_same_size_and_mtime_rotation_triggers_full_reread(self) -> None:
        """Replacing a file with identical byte size and mtime_ns but a different first line must trigger a full re-read."""
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            log = tmp / "session.jsonl"
            cursor_path = tmp / "cursor.json"

            orig = [
                {"type": "session", "id": "sess-AAAA"},
                {
                    "type": "message",
                    "message": {"role": "user", "content": "ORIG_PROMPT_1111"},
                },
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "ORIG_REPLY_1111"}],
                    },
                },
            ]
            repl = [
                {"type": "session", "id": "sess-BBBB"},
                {
                    "type": "message",
                    "message": {"role": "user", "content": "REPL_PROMPT_2222"},
                },
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "REPL_REPLY_2222"}],
                    },
                },
            ]
            orig_bytes = ("\n".join(map(json.dumps, orig)) + "\n").encode("utf-8")
            repl_bytes = ("\n".join(map(json.dumps, repl)) + "\n").encode("utf-8")
            self.assertEqual(len(orig_bytes), len(repl_bytes))

            log.write_bytes(orig_bytes)
            stat1 = log.stat()

            cursor_state = cursor_mod.load_cursor(cursor_path)
            scope = sources_mod.Scope(cursor=cursor_state, min_lines=1)
            first = sources_mod.parse_with_cursor(log, scope, omp_mod.parse_omp_steps)
            self.assertIsNotNone(first)
            sources_mod.commit_cursor_update(first[0])

            # Replace with identical size and exact same mtime_ns.
            log.write_bytes(repl_bytes)
            os.utime(log, ns=(stat1.st_atime_ns, stat1.st_mtime_ns))
            stat2 = log.stat()
            self.assertEqual(stat2.st_size, stat1.st_size)
            self.assertEqual(stat2.st_mtime_ns, stat1.st_mtime_ns)

            second = sources_mod.parse_with_cursor(log, scope, omp_mod.parse_omp_steps)
            self.assertIsNotNone(second)
            meta2, steps2 = second
            texts2 = "\n".join(s["text"] for s in steps2)
            self.assertIn("REPL_PROMPT_2222", texts2)
            self.assertIn("REPL_REPLY_2222", texts2)
            self.assertEqual(meta2["brief_excerpt"], "REPL_PROMPT_2222")


if __name__ == "__main__":
    unittest.main()
