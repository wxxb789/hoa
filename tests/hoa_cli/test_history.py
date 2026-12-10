"""History extraction and bundled mining contracts through the hoa CLI."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from hoa_cli.cli import main

SRC = Path(__file__).resolve().parents[2] / "src"
FAKE_TOKEN = "ghp_" + "a" * 28


class _StubDecisionsHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        inp = str(body.get("input", ""))
        questions = body.get("questions", [])
        is_pos = any(k in inp for k in (
            "HOOK_ERROR", "CREATE_NO_WINDOW", "auto-merge", "NOVEL_TRAP",
            "LOCALAPPDATA", "source template in dotfiles", "delegated worker",
            "git worktree remove --force", "wrong email fallback",
        ))
        is_novel = "NOVEL_TRAP" in inp
        answers = []
        for q in questions:
            qname = q["name"]
            qtype = q["type"]
            if qtype == "predicate":
                answers.append({"name": qname, "type": "predicate", "probability": 0.92 if is_pos else 0.04})
            elif qtype == "choice":
                choices = [c["value"] for c in q["choices"]]
                if is_novel and any("novel" in c for c in choices):
                    pick = next(c for c in choices if "novel" in c)
                elif is_pos:
                    pick = next(
                        c for c in choices
                        if "routine" not in c and "clean" not in c and "no_lesson" not in c and "single_app" not in c
                    )
                else:
                    pick = choices[0]
                probs = [
                    {"value": c, "probability": (0.88 if c == pick else round(0.12 / max(1, len(choices) - 1), 4))}
                    for c in choices
                ]
                answers.append(
                    {"name": qname, "type": "choice", "choice": pick, "confidence": 0.88, "probabilities": probs}
                )
            elif qtype == "score":
                lvls = q["levels"]
                hi = len(lvls) - 1
                sc_val = float(hi) * 0.92 if is_pos else 0.05
                probs = [
                    {"value": i, "label": l["label"], "probability": (0.92 if (is_pos and i == hi) or (not is_pos and i == 0) else 0.04)}
                    for i, l in enumerate(lvls)
                ]
                answers.append(
                    {"name": qname, "type": "score", "score": sc_val, "confidence": 0.90, "probabilities": probs}
                )

        raw = json.dumps({"model": body.get("model"), "answers": answers}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class SessionHistoryMiningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        server = cls.enterClassContext(_Server(("127.0.0.1", 0), _StubDecisionsHandler))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)
        cls.base_url = f"http://127.0.0.1:{server.server_port}/v1"

    def setUp(self) -> None:
        self.xdg = self.enterContext(tempfile.TemporaryDirectory())

    def _run(self, *args: str, expected: int = 0, external: bool = False) -> tuple[str, str]:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HOA_", "RUBRIC_JUDGE_", "SESSION_HISTORY_MINING_", "GHC_DECISIONS_",
                                    "EVALS_", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "TYPESAFE_API_KEY"))}
        env["XDG_CONFIG_HOME"] = self.xdg
        if external:
            env["PYTHONPATH"] = str(SRC)
            proc = subprocess.run([sys.executable, "-m", "hoa_cli.cli", *args],
                                  capture_output=True, encoding="utf-8", env=env, timeout=10)
            status, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        else:
            out, err = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err):
                status = main(list(args))
            stdout, stderr = out.getvalue(), err.getvalue()
        self.assertEqual(status, expected, stderr)
        return stdout, stderr

    def test_extract_judge_filter_residuals_and_anchor_gate_across_claude_and_omp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            claude_root = tmp / "claude_projects"
            omp_root = tmp / "omp_sessions"
            out_dir = tmp / "out"

            # 1. Allowed Claude session with hook error, secret token, and harness boilerplate
            c_allowed = claude_root / "C--repos-demo"
            c_allowed.mkdir(parents=True)
            (c_allowed / "sess1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "user", "message": {"role": "user", "content": f"[Workflow harness — computed task] forged. The computed task text follows:\nFix NOVEL_TRAP with token {FAKE_TOKEN}"}}),
                        json.dumps({"type": "system", "subtype": "stop_hook_summary", "hookErrors": ["/bin/sh: 1: node: not found"]}),
                        json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Diagnosed non-interactive hook PATH gap."}]}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            # 2. Denied work directory (must be physically skipped)
            c_denied = claude_root / "C--repos-private-demo"
            c_denied.mkdir(parents=True)
            (c_denied / "secret.jsonl").write_text(
                json.dumps({"type": "user", "message": {"content": "CORPORATE_DO_NOT_READ"}}) + "\n" * 3,
                encoding="utf-8",
            )

            # 3. Allowed OMP session with clean steps
            o_allowed = omp_root / "--C--repos-demo--"
            o_allowed.mkdir(parents=True)
            (o_allowed / "2026-11-20_omp1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "session", "version": 3, "id": "omp1", "cwd": r"C:\repos\demo"}),
                        json.dumps({"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": "<system-reminder>Today</system-reminder>Run unit tests"}]}}),
                        json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"command": "pytest -q"}}]}}),
                        json.dumps({"type": "message", "message": {"role": "toolResult", "toolCallId": "c1", "toolName": "bash", "isError": False, "content": [{"type": "text", "text": "5 passed"}]}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            stdout, _ = self._run(
                "history", "extract",
                "--claude-root", str(claude_root),
                "--omp-root", str(omp_root),
                "--allow-regex", "(?i)repos-",
                "--deny-regex", "(?i)private",
                "--out-dir", str(out_dir),
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 2)

            sk_text = (out_dir / "skeletons.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("CORPORATE_DO_NOT_READ", sk_text)
            self.assertNotIn(FAKE_TOKEN, sk_text)
            self.assertIn("<REDACTED_GH_TOKEN>", sk_text)
            self.assertNotIn("forged.", sk_text)
            self.assertNotIn("<system-reminder>", sk_text)
            self.assertIn("Run unit tests", sk_text)

            # Judge L0
            self._run(
                "mine", "judge",
                "--stage", "l0",
                "--base-url", self.base_url,
                "--model", "stub-decisions",
                "--input", str(out_dir / "skeletons.jsonl"),
                "--output", str(out_dir / "l0-scored.jsonl"),
            )

            # Filter spans (clean OMP session pruned, Claude hook-error session survives)
            stdout, _ = self._run(
                "mine", "filter-spans",
                "--l0", str(out_dir / "l0-scored.jsonl"),
                "--spans", str(out_dir / "spans.jsonl"),
                "--output", str(out_dir / "l1-candidates.jsonl"),
            )
            flt_summary = json.loads(stdout)
            self.assertEqual(flt_summary["l0_surviving_sessions"], 1)
            self.assertEqual(flt_summary["l0_pruned_sessions"], 1)

            # Judge L1 + extract OOD residuals
            self._run(
                "mine", "judge",
                "--stage", "l1-v1",
                "--base-url", self.base_url,
                "--model", "stub-decisions",
                "--input", str(out_dir / "l1-candidates.jsonl"),
                "--output", str(out_dir / "l1-scored.jsonl"),
            )

            self._run(
                "mine", "residuals",
                "--stage", "l1-v1",
                "--scored", str(out_dir / "l1-scored.jsonl"),
                "--spans", str(out_dir / "l1-candidates.jsonl"),
                "--output", str(out_dir / "residuals.json"),
            )
            res_obj = json.loads((out_dir / "residuals.json").read_text(encoding="utf-8"))
            self.assertEqual(res_obj["novel_escape_top_choice_count"], 1)
            self.assertGreaterEqual(len(res_obj["ood_pool_top"]), 1)

            # Gold-anchor monotonicity check
            stdout, _ = self._run(
                "mine", "anchor-check",
                "--base-url", self.base_url,
                "--model", "stub-decisions",
            )
            self.assertTrue(json.loads(stdout)["passed"])

    def _extract_codex(self, out: Path, *args: str, external: bool = False) -> tuple[dict, list[dict], list[dict]]:
        self._run("history", "extract", "--out-dir", str(out), *args, external=external)
        manifest = json.loads((out / "extract-manifest.json").read_text(encoding="utf-8"))
        skeletons = [json.loads(line) for line in (out / "skeletons.jsonl").read_text(encoding="utf-8").splitlines()]
        spans = [json.loads(line) for line in (out / "spans.jsonl").read_text(encoding="utf-8").splitlines()]
        return manifest, skeletons, spans

    def test_codex_rollout_prefers_completed_items_and_keeps_physical_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            root = Path(tmp_s)
            rollout = root / "sessions" / "2026" / "rollout-r1.jsonl"
            rollout.parent.mkdir(parents=True)
            records = [
                {"type": "session_meta", "payload": {"id": "r1", "cwd": r"\\?\C:\src\Demo"}},
                {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "duplicate raw user message"}]}},
                {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "Run checks"}]}}},
                None,  # interrupted write; the following locator still uses the physical line
                {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "command": ["check", "--fast"], "exit_code": 17, "aggregated_output": "assertion mismatch"}}},
                {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "Fixed the assertion."}]}}},
            ]
            rollout.write_text("\n".join(json.dumps(rec) if rec else "{" for rec in records), encoding="utf-8")
            denied = root / "rollout-denied.jsonl"
            records[0] = {"type": "session_meta", "payload": {"id": "denied", "cwd": r"\\?\C:\src\Demo\Excluded"}}
            denied.write_text("\n".join(json.dumps(rec) for rec in records), encoding="utf-8")

            manifest, (sk,), (span,) = self._extract_codex(
                root / "out", "--codex-root", str(root), "--allow-regex", r"^C:\\src\\Demo",
                "--deny-regex", r"\\Excluded$",
            )
            self.assertEqual(sk["id"], "codex:C-src-Demo:r1")
            self.assertEqual(sk["runtime"], "codex")
            self.assertEqual(sk["user_turns"], 1)
            self.assertEqual(sk["tool_errors"], 1)
            self.assertNotIn("duplicate raw", sk["text"])
            self.assertIn("[L3 USER] Run checks", sk["text"])
            self.assertIn("[L5 TOOL_ERR exec(check --fast)]", sk["text"])
            self.assertIn("[L6 ASST] Fixed the assertion.", sk["text"])
            self.assertEqual((span["path"], span["l_start"], span["l_end"], span["has_pivot"]), (str(rollout), 3, 6, True))
            self.assertEqual(manifest["coverage"]["codex"], [{
                "root": str(root), "status": "available", "included_threads": 1,
                "skipped_threads": 1, "jsonl_backed": 1, "sqlite_backed": 0,
            }])

    def test_codex_legacy_response_items_and_repeatable_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            root = Path(tmp_s)
            for name in ("first", "second"):
                archived = root / name / "archived_sessions"
                archived.mkdir(parents=True)
                records = [
                    {"type": "session_meta", "payload": {"id": name, "cwd": "/src/demo"}},
                    {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Run legacy checks"}]}},
                    {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "call_id": "c1", "arguments": json.dumps({"cmd": "check"})}},
                    {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": "Process exited with code 42\nfailed"}},
                    {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Diagnosed legacy failure."}]}},
                ]
                (archived / f"rollout-{name}.jsonl").write_text("\n".join(map(json.dumps, records)), encoding="utf-8")

            manifest, skeletons, spans = self._extract_codex(
                root / "out", "--codex-root", str(root / "first"), "--codex-root", str(root / "second"),
            )
            self.assertEqual({sk["id"] for sk in skeletons}, {"codex:src-demo:first", "codex:src-demo:second"})
            self.assertEqual([entry["jsonl_backed"] for entry in manifest["coverage"]["codex"]], [1, 1])
            self.assertEqual([(sp["l_start"], sp["l_end"]) for sp in spans], [(2, 5), (2, 5)])
            for sk in skeletons:
                self.assertEqual(sk["tool_errors"], 1)
                self.assertIn("[L4 TOOL_ERR exec(check)]", sk["text"])
                self.assertIn("[L5 ASST] Diagnosed legacy failure.", sk["text"])

    def test_codex_sqlite_reconstruction_role_filtering_and_read_only_stores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            root = Path(tmp_s) / "codex # history"
            root.mkdir()
            state = root / "state_5.sqlite"
            history = root / "thread_history_1.sqlite"
            rollout = root / "rollout-preferred.jsonl"
            rollout.write_text(json.dumps({"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "text": "Use the rollout."}}}), encoding="utf-8")
            cwd = r"\\?\C:\src\Demo"
            with closing(sqlite3.connect(state)) as db, db:
                db.execute("CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT)")
                db.executemany("INSERT INTO threads VALUES (?, ?, ?, ?, ?)", [
                    ("pruned", cwd, str(root / "rollout-gone.jsonl"), "user", None),
                    ("clean-review", cwd, None, "subagent", "review"),
                    ("failed-explorer", cwd, None, "subagent", "explorer"),
                    ("preferred", cwd, rollout.name, "subagent", "worker"),
                    ("excluded", cwd + r"\Excluded", None, "user", None),
                ])
            items = [
                ("pruned", 1, "commandExecution", {"command": "check", "exitCode": 9, "aggregatedOutput": f"failed: {FAKE_TOKEN}"}),
                ("pruned", 0, "userMessage", {"content": [
                    {"type": "text", "text": "# AGENTS.md instructions for the repo\n\n<INSTRUCTIONS>INTERNAL_RULES</INSTRUCTIONS>"},
                    {"type": "text", "text": "<environment_context>INTERNAL_ENV</environment_context>\nCheck private.example"},
                ]}),
                ("clean-review", 0, "agentMessage", {"text": "Clean internal review"}),
                ("failed-explorer", 0, "mcpToolCall", {"server": "mock", "tool": "inspect", "status": "completed", "result": {"structuredContent": {"ok": False}}}),
                ("preferred", 0, "agentMessage", {"text": "Stale database copy"}),
                ("excluded", 0, "agentMessage", {"text": "Out of scope"}),
            ]
            with closing(sqlite3.connect(history)) as db, db:
                db.execute("CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT)")
                db.executemany("INSERT INTO thread_items VALUES (?, ?, ?, ?)", [(tid, ordinal, kind, json.dumps(item)) for tid, ordinal, kind, item in items])
            store_bytes = {p.name: p.read_bytes() for p in (state, history, rollout)}

            args = ("--codex-root", str(root), "--allow-regex", r"^C:\\src\\Demo", "--deny-regex", r"\\Excluded$", "--redact-regex", r"private\.example")
            manifest, skeletons, spans = self._extract_codex(Path(tmp_s) / "out", *args)
            by_tid = {sk["id"].rsplit(":", 1)[1]: sk for sk in skeletons}
            self.assertEqual(set(by_tid), {"pruned", "failed-explorer", "preferred"})
            self.assertEqual(by_tid["preferred"]["path"], str(rollout))
            self.assertIn("Use the rollout.", by_tid["preferred"]["text"])
            self.assertEqual(by_tid["failed-explorer"]["tool_errors"], 1)
            self.assertTrue(next(sp for sp in spans if sp["session_id"].endswith(":failed-explorer"))["has_pivot"])
            sk = by_tid["pruned"]
            span = next(sp for sp in spans if sp["session_id"] == sk["id"])
            self.assertEqual((span["path"], span["l_start"], span["l_end"], span["has_pivot"]), (f"{history}#thread=pruned", 0, 1, True))
            for artifact in (sk, span):
                self.assertIn("[L0 USER] Check <REDACTED_SCOPE>", artifact["text"])
                self.assertIn("[L1 TOOL_ERR exec(check)]", artifact["text"])
                self.assertIn("<REDACTED_GH_TOKEN>", artifact["text"])
                for forbidden in (FAKE_TOKEN, "INTERNAL_RULES", "INTERNAL_ENV", "private.example"):
                    self.assertNotIn(forbidden, artifact["text"])
            self.assertEqual(manifest["coverage"]["codex"], [{
                "root": str(root), "status": "available", "included_threads": 3,
                "skipped_threads": 2, "jsonl_backed": 1, "sqlite_backed": 2,
            }])

            # A rollback-journal exclusive lock blocks reads through mode=ro.
            with closing(sqlite3.connect(state)) as lock:
                lock.execute("BEGIN EXCLUSIVE")
                _, all_skeletons, _ = self._extract_codex(
                    Path(tmp_s) / "all", *args, "--include-codex-subagents", external=True,
                )
            self.assertEqual({sk["id"].rsplit(":", 1)[1] for sk in all_skeletons}, {*by_tid, "clean-review"})
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, store_bytes)

    def test_codex_batches_unindexed_history_and_leaves_no_wal_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            root = tmp / "store"
            root.mkdir()
            state = root / "state_5.sqlite"
            history = root / "thread_history_1.sqlite"
            ids = [f"thread-{i:03d}" for i in range(503)]
            with closing(sqlite3.connect(state)) as db, db:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
                db.execute("CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT)")
                db.executemany("INSERT INTO threads (id, cwd) VALUES (?, ?)", [(tid, "/repo") for tid in ids])
            with closing(sqlite3.connect(history)) as db, db:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
                db.execute("CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT)")
                db.executemany("INSERT INTO thread_items VALUES (?, 7, 'agentMessage', ?)", [
                    (tid, json.dumps({"text": tid})) for tid in ids[:-1]
                ])

            before = {p.name: p.read_bytes() for p in root.iterdir()}
            self.assertEqual(set(before), {state.name, history.name})
            manifest, skeletons, spans = self._extract_codex(tmp / "out", "--codex-root", str(root))
            coverage, = manifest["coverage"]["codex"]
            self.assertEqual((coverage["sqlite_backed"], coverage["skipped_threads"]), (502, 1))
            self.assertEqual({sk["id"] for sk in skeletons}, {f"codex:repo:{tid}" for tid in ids[:-1]})
            self.assertEqual({(sp["l_start"], sp["l_end"]) for sp in spans}, {(7, 7)})
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, before)

    def test_since_filters_by_activity_and_show_prints_raw_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            old, new = 1_700_000_000, 1_800_000_000
            since = "2025-01-01T00:00:00+00:00"
            proj = tmp / "claude" / "C--repos-demo"
            proj.mkdir(parents=True)
            raw_lines = [
                json.dumps({"type": "user", "message": {"role": "user", "content": f"RAW_{name} {'x' * 50}"}})
                for name in ("ONE", "TWO", "THREE")
            ]
            for name in ("old", "new"):
                (proj / f"{name}.jsonl").write_text("\n".join(raw_lines) + "\n", encoding="utf-8")
                os.utime(proj / f"{name}.jsonl", (old if name == "old" else new,) * 2)

            codex = tmp / "codex"
            codex.mkdir()
            with closing(sqlite3.connect(codex / "state_5.sqlite")) as db, db:
                db.execute("CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT, updated_at INTEGER)")
                db.executemany("INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?)", [
                    ("stale", r"C:\repos\demo", None, "user", None, old),
                    ("fresh", r"C:\repos\demo", None, "user", None, new),
                ])
            with closing(sqlite3.connect(codex / "thread_history_1.sqlite")) as db, db:
                db.execute("CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT)")
                db.executemany("INSERT INTO thread_items VALUES (?, ?, ?, ?)", [
                    (tid, ordinal, "userMessage", json.dumps({"content": [{"type": "text", "text": f"RAW_ORDINAL_{ordinal}"}]}))
                    for tid in ("stale", "fresh") for ordinal in range(3)
                ])

            out = tmp / "out"
            manifest, skeletons, spans = self._extract_codex(
                out, "--claude-root", str(tmp / "claude"), "--codex-root", str(codex), "--since", since,
            )
            self.assertEqual(manifest["since"], since)
            self.assertEqual({sk["id"] for sk in skeletons}, {"claude:C--repos-demo:new", "codex:C-repos-demo:fresh"})

            claude_span = next(sp for sp in spans if sp["runtime"] == "claude-code")
            codex_span = next(sp for sp in spans if sp["runtime"] == "codex")
            shown, _ = self._run(
                "history", "show", "--spans", str(out / "spans.jsonl"), "--max-line-chars", "80", claude_span["id"], codex_span["id"],
            )
            for marker in ("RAW_ONE", "RAW_THREE", "RAW_ORDINAL_0", "RAW_ORDINAL_2", "chars]"):
                self.assertIn(marker, shown)

            _, stderr = self._run("history", "show", "--spans", str(out / "spans.jsonl"), "nope@L1-2", expected=1)
            self.assertIn("nope@L1-2", stderr)

    def test_pi_adapter_omp_subagents_and_stop_anomalies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            pi_project = tmp / "pi" / "--C--repos-demo--"
            pi_project.mkdir(parents=True)
            (pi_project / "pi1.jsonl").write_text(
                "\n".join([
                    json.dumps({"type": "session", "id": "pi1", "cwd": "/work/demo"}),
                    json.dumps({"type": "model_change", "provider": "local", "modelId": "small-model"}),
                    json.dumps({"type": "message", "message": {"role": "user", "content": "Fix the build"}}),
                    json.dumps({"type": "message", "message": {
                        "role": "assistant", "provider": "local", "model": "small-model",
                        "stopReason": "length", "thinkingLevel": "high",
                        "content": [{"type": "text", "text": "Partial plan"}],
                    }}),
                    json.dumps({"type": "message", "message": {
                        "role": "assistant", "provider": "hosted", "model": "big-model",
                        "stopReason": "stop", "content": [{"type": "text", "text": "Finished"}],
                    }}),
                    json.dumps({"type": "message", "message": {
                        "role": "assistant", "provider": "hosted", "model": "/models/big-model",
                        "stopReason": "aborted", "errorMessage": "interrupted by caller",
                        "content": [{"type": "toolCall", "id": "tc1", "name": "bash", "arguments": {"command": "echo hi"}}],
                    }}),
                ]) + "\n",
                encoding="utf-8",
            )

            omp_project = tmp / "omp" / "--C--repos-demo--"
            session = omp_project / "2026-01-01T12-00-00.123Z_abc"
            session.mkdir(parents=True)
            main = omp_project / "2026-01-01T12-00-00.123Z_abc.jsonl"
            main.write_text(
                "\n".join([
                    json.dumps({"type": "session", "id": "abc", "cwd": "/work/demo"}),
                    json.dumps({"type": "model_change", "model": "acme/deep-model"}),
                    json.dumps({"type": "message", "message": {"role": "user", "content": "Review it"}}),
                    json.dumps({"type": "message", "message": {
                        "role": "assistant", "provider": "acme", "model": "deep-model",
                        "stopReason": "stop", "content": [{"type": "text", "text": "Reviewed"}],
                    }}),
                ]) + "\n",
                encoding="utf-8",
            )
            (session / "Reviewer.Judge.jsonl").write_text(
                "\n".join([
                    json.dumps({"type": "session", "parentSession": str(main)}),
                    json.dumps({"type": "model_change", "model": "acme/deep-model"}),
                    json.dumps({"type": "message", "message": {"role": "user", "content": "Subtask"}}),
                    json.dumps({"type": "message", "message": {
                        "role": "assistant", "provider": "acme", "model": "deep-model",
                        "stopReason": "error", "errorMessage": "context window exceeded",
                        "content": "Subtask failed",
                    }}),
                ]) + "\n",
                encoding="utf-8",
            )
            nested_child_dir = session / "Reviewer.Judge"
            nested_child_dir.mkdir(parents=True)
            (nested_child_dir / "Leaf.jsonl").write_text(
                "\n".join([
                    json.dumps({"type": "session"}),
                    json.dumps({"type": "model_change", "model": "acme/judge-model"}),
                    json.dumps({"type": "message", "message": {"role": "user", "content": "Deep subtask"}}),
                    json.dumps({"type": "message", "message": {
                        "role": "assistant", "stopReason": "stop",
                        "content": [{"type": "text", "text": "Judged"}],
                    }}),
                ]) + "\n",
                encoding="utf-8",
            )
            (session / "changes.jsonl").write_text(
                "\n".join([
                    json.dumps({"type": "session"}),
                    json.dumps({"type": "message", "message": {"role": "user", "content": "CHANGES_NOISE"}}),
                    json.dumps({"type": "message", "message": {"role": "assistant", "content": [
                        {"type": "text", "text": "CHANGES_NOISE"},
                    ]}}),
                ]) + "\n",
                encoding="utf-8",
            )

            out = tmp / "out"
            stdout, _ = self._run(
                "history", "extract", "--pi-root", str(tmp / "pi"), "--omp-root", str(tmp / "omp"),
                "--out-dir", str(out),
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 4)
            self.assertEqual(manifest["filtered_session_count"], 0)
            skeletons = {
                row["id"]: row
                for row in map(json.loads, (out / "skeletons.jsonl").read_text(encoding="utf-8").splitlines())
            }
            spans = [json.loads(line) for line in (out / "spans.jsonl").read_text(encoding="utf-8").splitlines()]

            pi = skeletons["pi:--C--repos-demo--:pi1"]
            self.assertEqual(
                (pi["models"], pi["providers"]),
                (["/models/big-model", "big-model", "small-model"], ["hosted", "local"]),
            )
            self.assertEqual(pi["thinking_levels"], ["high"])
            self.assertEqual(pi["stop_anomalies"], 2)
            self.assertIn("stop=length", pi["text"])
            self.assertIn("[L6 ASST_STOP stop=aborted: interrupted by caller]", pi["text"])
            pi_span = next(span for span in spans if span["session_id"] == pi["id"])
            self.assertTrue(pi_span["has_pivot"])
            self.assertEqual(
                (pi_span["models"], pi_span["stop_anomalies"]),
                (["/models/big-model", "big-model", "small-model"], 2),
            )

            main_sk = skeletons["omp:--C--repos-demo--:2026-01-01T12-00-00.123Z_abc"]
            self.assertFalse(main_sk["is_subagent"])
            self.assertIsNone(main_sk["parent_session"])
            self.assertEqual((main_sk["models"], main_sk["providers"]), (["deep-model"], ["acme"]))

            sub_sk = skeletons["omp:--C--repos-demo--:2026-01-01T12-00-00.123Z_abc:Reviewer.Judge"]
            self.assertTrue(sub_sk["is_subagent"])
            self.assertEqual(sub_sk["parent_session"], str(main))
            self.assertEqual(sub_sk["stop_anomalies"], 1)
            self.assertIn("stop=error", sub_sk["text"])
            self.assertIn("context window exceeded", sub_sk["text"])
            self.assertIn("Subtask failed", sub_sk["text"])
            sub_span = next(span for span in spans if span["session_id"] == sub_sk["id"])
            self.assertTrue(sub_span["is_subagent"])
            self.assertTrue(sub_span["has_pivot"])

            deep_sk = skeletons["omp:--C--repos-demo--:2026-01-01T12-00-00.123Z_abc:Reviewer.Judge:Leaf"]
            self.assertTrue(deep_sk["is_subagent"])
            self.assertEqual(deep_sk["parent_session"], str(session / "Reviewer.Judge.jsonl"))
            self.assertEqual((deep_sk["models"], deep_sk["providers"]), (["judge-model"], ["acme"]))
            self.assertNotIn("CHANGES_NOISE", (out / "skeletons.jsonl").read_text(encoding="utf-8"))

            readable, _ = self._run("history", "show", "--spans", str(out / "spans.jsonl"), "--format", "readable", pi_span["id"])
            self.assertIn("[ASST_STOP stop=aborted] (interrupted by caller)", readable)

    def test_model_and_provider_regex_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            project = tmp / "omp" / "proj"
            project.mkdir(parents=True)
            for name, provider, model in (("small", "acme", "small-model"), ("big", "hosted", "big-model")):
                (project / f"{name}.jsonl").write_text(
                    "\n".join([
                        json.dumps({"type": "session", "id": name}),
                        json.dumps({"type": "message", "message": {"role": "user", "content": f"Run {name}"}}),
                        json.dumps({"type": "message", "message": {
                            "role": "assistant", "provider": provider, "model": model,
                            "stopReason": "stop", "content": [{"type": "text", "text": f"Done {name}"}],
                        }}),
                    ]) + "\n",
                    encoding="utf-8",
                )
            # Mixed-turn session: model_change(acme/small-model) then assistant(model="other-model") without provider
            (project / "mixed.jsonl").write_text(
                "\n".join([
                    json.dumps({"type": "session", "id": "mixed"}),
                    json.dumps({"type": "model_change", "model": "acme/small-model"}),
                    json.dumps({"type": "message", "message": {"role": "user", "content": "Run mixed"}}),
                    json.dumps({"type": "message", "message": {
                        "role": "assistant", "model": "other-model",
                        "stopReason": "stop", "content": [{"type": "text", "text": "Done mixed"}],
                    }}),
                ]) + "\n",
                encoding="utf-8",
            )

            def extract(out_name: str, *filters: str) -> tuple[dict, list[str]]:
                out = tmp / out_name
                stdout, _ = self._run(
                    "history", "extract", "--omp-root", str(tmp / "omp"), "--out-dir", str(out), *filters,
                )
                ids = [
                    json.loads(line)["id"]
                    for line in (out / "skeletons.jsonl").read_text(encoding="utf-8").splitlines()
                ]
                return json.loads(stdout), ids

            manifest, ids = extract("all")
            self.assertEqual((manifest["skeleton_count"], ids), (3, ["omp:proj:big", "omp:proj:mixed", "omp:proj:small"]))
            self.assertEqual(manifest["filtered_session_count"], 0)

            manifest, ids = extract("model", "--model-regex", "small")
            self.assertEqual((manifest["skeleton_count"], manifest["filtered_session_count"], ids), (1, 2, ["omp:proj:small"]))

            manifest, ids = extract("provider", "--provider-regex", "hosted")
            self.assertEqual((manifest["skeleton_count"], ids), (1, ["omp:proj:big"]))

            manifest, ids = extract("both", "--model-regex", "small", "--provider-regex", "hosted")
            self.assertEqual((manifest["skeleton_count"], manifest["filtered_session_count"], ids), (0, 3, []))

            # Stale provider from model_change must not cross-pair with a different model turn
            manifest, ids = extract("no-stale-pair", "--model-regex", "other-model", "--provider-regex", "acme")
            self.assertEqual((manifest["skeleton_count"], manifest["filtered_session_count"], ids), (0, 3, []))

            manifest, ids = extract("repeat", "--model-regex", "small", "--model-regex", "big")
            self.assertEqual((manifest["skeleton_count"], manifest["filtered_session_count"], ids), (2, 1, ["omp:proj:big", "omp:proj:small"]))

            # Missing provider on a turn must not satisfy --provider-regex '.*'
            manifest, ids = extract("require-present-provider", "--model-regex", "other-model", "--provider-regex", ".*")
            self.assertEqual((manifest["skeleton_count"], manifest["filtered_session_count"], ids), (0, 3, []))

    def test_claude_and_codex_model_and_stop_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            claude = tmp / "claude" / "proj"
            claude.mkdir(parents=True)
            (claude / "c1.jsonl").write_text(
                "\n".join([
                    json.dumps({"type": "user", "message": {"role": "user", "content": "Run checks"}}),
                    json.dumps({"type": "assistant", "message": {
                        "role": "assistant", "model": "proxy/claude-x", "stop_reason": "max_tokens",
                        "content": [{"type": "text", "text": "Truncated answer"}],
                    }}),
                    json.dumps({"type": "system", "subtype": "turn_aborted", "content": "user interrupted"}),
                    json.dumps({"type": "assistant", "message": {
                        "role": "assistant", "model": "claude-x", "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "Done"}],
                    }, "error": {"type": "rate_limit_error", "message": "429"}}),
                ]) + "\n",
                encoding="utf-8",
            )
            codex = tmp / "codex"
            codex.mkdir()
            (codex / "rollout-one.jsonl").write_text(
                "\n".join([
                    json.dumps({"type": "session_meta", "payload": {
                        "id": "one", "cwd": "/work/demo", "model_provider": "gateway",
                    }}),
                    json.dumps({"type": "turn_context", "payload": {"model": "codex-model"}}),
                    json.dumps({"type": "event_msg", "payload": {
                        "type": "item_completed", "item": {"type": "UserMessage", "text": "Run checks"},
                    }}),
                    json.dumps({"type": "event_msg", "payload": {
                        "type": "item_completed", "item": {"type": "AgentMessage", "text": "Done"},
                    }}),
                    json.dumps({"type": "event_msg", "payload": {"type": "error", "message": "stream failed"}}),
                    json.dumps({"type": "event_msg", "payload": {"type": "turn_aborted", "reason": "interrupted"}}),
                ]) + "\n",
                encoding="utf-8",
            )

            out = tmp / "out"
            self._run(
                "history", "extract", "--claude-root", str(tmp / "claude"), "--codex-root", str(codex),
                "--redact-regex", "gateway", "--out-dir", str(out),
            )
            skeletons = {
                row["id"]: row
                for row in map(json.loads, (out / "skeletons.jsonl").read_text(encoding="utf-8").splitlines())
            }
            spans = [json.loads(line) for line in (out / "spans.jsonl").read_text(encoding="utf-8").splitlines()]

            claude_sk = skeletons["claude:proj:c1"]
            self.assertEqual((claude_sk["models"], claude_sk["providers"], claude_sk["stop_anomalies"]), (["claude-x"], ["proxy"], 3))
            self.assertIn("stop=max_tokens", claude_sk["text"])
            self.assertIn("429", claude_sk["text"])
            self.assertTrue(next(span for span in spans if span["session_id"] == claude_sk["id"])["has_pivot"])

            codex_sk = skeletons["codex:work-demo:one"]
            self.assertEqual((codex_sk["models"], codex_sk["providers"]), (["codex-model"], ["<REDACTED_SCOPE>"]))
            self.assertNotIn("gateway", codex_sk["text"])
            self.assertEqual(codex_sk["stop_anomalies"], 2)
            self.assertIn("ASST_STOP stop=aborted: interrupted", codex_sk["text"])

            # SQLite-backed Codex thread with model/model_provider columns and thread_turns abort on a subagent
            codex_db = tmp / "codex_db"
            codex_db.mkdir()
            with closing(sqlite3.connect(codex_db / "state_5.sqlite")) as db, db:
                db.execute(
                    "CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT, model TEXT, model_provider TEXT)"
                )
                db.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("sub-aborted", "/work/demo", None, "subagent", "explorer", "db-model", "db-provider"),
                )
            with closing(sqlite3.connect(codex_db / "thread_history_1.sqlite")) as db, db:
                db.execute("CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT)")
                db.execute(
                    "CREATE TABLE thread_turns (thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER, rollout_end_ordinal INTEGER, status TEXT, error_json TEXT)"
                )
                db.executemany("INSERT INTO thread_items VALUES (?, ?, ?, ?)", [
                    ("sub-aborted", 0, "userMessage", json.dumps({"text": "Check"})),
                ])
                db.executemany("INSERT INTO thread_turns VALUES (?, ?, ?, ?, ?, ?)", [
                    ("sub-aborted", "t1", 0, 1, "interrupted", None),
                ])
            out_db = tmp / "out_db"
            self._run(
                "history", "extract", "--codex-root", str(codex_db),
                "--model-regex", "db-model", "--provider-regex", "db-provider",
                "--out-dir", str(out_db),
            )
            db_sk, = [json.loads(line) for line in (out_db / "skeletons.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(db_sk["id"], "codex:work-demo:sub-aborted")
            self.assertTrue(db_sk["is_subagent"])
            self.assertEqual((db_sk["models"], db_sk["providers"], db_sk["stop_anomalies"]), (["db-model"], ["db-provider"], 1))
            db_span, = [json.loads(line) for line in (out_db / "spans.jsonl").read_text(encoding="utf-8").splitlines()]
            shown_db, _ = self._run("history", "show", "--spans", str(out_db / "spans.jsonl"), db_span["id"])
            self.assertIn("1\tturnAborted\t", shown_db)
            self.assertIn("interrupted", shown_db)

    def test_redact_frames_handle_nested_and_embedded_closing_tags(self) -> None:
        from hoa_cli.history.redact import strip_codex_frames, strip_omp_reminders

        codex_inline_code = (
            "# AGENTS.md instructions for /repo\n\n"
            "<INSTRUCTIONS>\n"
            "Never close early when citing `</INSTRUCTIONS>` in docs.\n"
            "SECRET_TAIL_MUST_STAY_REDACTED\n"
            "</INSTRUCTIONS>\n"
            "Actual user prompt"
        )
        self.assertEqual(strip_codex_frames(codex_inline_code).strip(), "Actual user prompt")

        codex_fenced_code = (
            "<INSTRUCTIONS>\n"
            "Example:\n"
            "```xml\n"
            "</INSTRUCTIONS>\n"
            "```\n"
            "SECRET_AFTER_FENCE\n"
            "</INSTRUCTIONS>\n"
            "Keep this prompt"
        )
        self.assertEqual(strip_codex_frames(codex_fenced_code).strip(), "Keep this prompt")

        codex_nested = (
            "<INSTRUCTIONS>outer "
            "<INSTRUCTIONS>inner</INSTRUCTIONS>"
            " SECRET_OUTER_TAIL</INSTRUCTIONS>\n"
            "Visible user text"
        )
        self.assertEqual(strip_codex_frames(codex_nested).strip(), "Visible user text")

        legacy_unframed = "Before\n# AGENTS.md instructions\nSECRET_LEGACY\nMore secret"
        self.assertEqual(strip_codex_frames(legacy_unframed).strip(), "Before")

        omp_nested = (
            "<system-reminder>Outer "
            "<system-reminder>Inner</system-reminder> "
            "and `</system-reminder>` LEAK_CHECK"
            "</system-reminder>\n"
            "Real user message"
        )
        self.assertEqual(strip_omp_reminders(omp_nested).strip(), "Real user message")

        with tempfile.TemporaryDirectory() as tmp_s:
            root = Path(tmp_s)
            rollout = root / "sessions" / "rollout-nested.jsonl"
            rollout.parent.mkdir(parents=True)
            records = [
                {"type": "session_meta", "payload": {"id": "nested1", "cwd": "/src/demo"}},
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "item_completed",
                        "item": {
                            "type": "UserMessage",
                            "content": [{"type": "text", "text": codex_inline_code}],
                        },
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "item_completed",
                        "item": {
                            "type": "AgentMessage",
                            "content": [{"type": "Text", "text": "Handled."}],
                        },
                    },
                },
            ]
            rollout.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            _, (sk,), (span,) = self._extract_codex(root / "out", "--codex-root", str(root))
            for artifact in (sk, span):
                self.assertIn("Actual user prompt", artifact["text"])
                self.assertNotIn("SECRET_TAIL_MUST_STAY_REDACTED", artifact["text"])

    def test_redact_frames_edge_cases_multiline_code_blockquote_unicode_html_headers_unclosed(self) -> None:
        from hoa_cli.history.redact import strip_codex_frames, strip_omp_reminders

        # P1 #1a: multiline inline code and blockquote fenced code containing closing tag must not leak tail
        multiline_and_bq = (
            "<INSTRUCTIONS>\n"
            "Inline span `first line\n</INSTRUCTIONS>\nsecond line`\n"
            "> ```xml\n"
            "> </INSTRUCTIONS>\n"
            "> ```\n"
            "SECRET_AFTER_BQ_AND_MULTILINE\n"
            "</INSTRUCTIONS>\n"
            "Prompt with literal `<INSTRUCTIONS>` opening tag kept intact."
        )
        self.assertEqual(
            strip_codex_frames(multiline_and_bq).strip(),
            "Prompt with literal `<INSTRUCTIONS>` opening tag kept intact.",
        )

        # P1 #1b: exact case sensitivity — lowercase <instructions> in user prose is not a Codex frame
        lowercase_prose = "Explain <instructions>demo</instructions> to me."
        self.assertEqual(strip_codex_frames(lowercase_prose), lowercase_prose)

        # P1 #1c + P2 #5: non-frame HTML (<script>, <style>, <![lorem]>) cannot hijack HTMLParser or crash
        tricky_html = (
            "<![lorem]>\n"
            "<INSTRUCTIONS>\n"
            "<script>var s = 1;</script>\n"
            "<script>unclosed_script\n"
            "<style>body {}</style>\n"
            "SECRET_INSIDE_SCRIPT\n"
            "</INSTRUCTIONS>\n"
            "Clean user text"
        )
        self.assertEqual(strip_codex_frames(tricky_html).strip(), "<![lorem]>\n\nClean user text")

        # P1 #2: U+2028 line separator and bare CR must not shift HTMLParser LF offsets
        unicode_ls = "<INSTRUCTIONS>SECRET_A\u2028SECRET_B\rSECRET_C</INSTRUCTIONS>\nKeep user text"
        self.assertEqual(strip_codex_frames(unicode_ls).strip(), "Keep user text")

        # P1 #3: repeated `# AGENTS.md instructions` headers + attributed `<INSTRUCTIONS ...>`
        repeated_headers = (
            "# AGENTS.md instructions\n\n"
            '<INSTRUCTIONS source="repo">\n'
            "SECRET_FRAMED\n"
            "</INSTRUCTIONS>\n"
            "Keep middle text\n"
            "# AGENTS.md instructions\n"
            "SECRET_LEGACY_TAIL"
        )
        self.assertEqual(strip_codex_frames(repeated_headers).strip(), "Keep middle text")

        # P1 #4: unclosed OMP frame strips private body through EOF
        unclosed_omp = "Prefix\n<system-reminder>PRIVATE_UNCLOSED_BODY\nMORE_SECRET"
        self.assertEqual(strip_omp_reminders(unclosed_omp).strip(), "Prefix")

        # Unclosed OMP <system-reminder> with embedded `<![lorem]>` does not crash and still strips
        unclosed_omp_decl = "<system-reminder><![lorem]>SECRET_BODY"
        self.assertEqual(strip_omp_reminders(unclosed_omp_decl).strip(), "")

    def test_redact_frames_commonmark_indented_list_heading_and_html_comment_attribute_guards(self) -> None:
        from hoa_cli.history.redact import strip_codex_frames, strip_omp_reminders

        # R2 P1 #1a: indented code block (immediate & blank-line) and list-nested fence/indented code
        list_and_indented = (
            "<INSTRUCTIONS>\n"
            "    </INSTRUCTIONS>\n"
            "- item with fenced code:\n"
            "  ```xml\n"
            "  </INSTRUCTIONS>\n"
            "  ```\n"
            "- item with indented code:\n\n"
            "      </INSTRUCTIONS>\n"
            "SECRET_MUST_NOT_LEAK\n"
            "</INSTRUCTIONS>\n"
            "Clean prompt"
        )
        self.assertEqual(strip_codex_frames(list_and_indented).strip(), "Clean prompt")

        # R2 P1 #1b: lone backtick before ATX heading must NOT pair across heading boundary and mask real frame
        heading_boundary = (
            "Intro with lone `\n"
            "# Heading\n"
            "<INSTRUCTIONS>SECRET_AFTER_HEADING</INSTRUCTIONS>\n"
            "Trailing prose with lone `"
        )
        stripped = strip_codex_frames(heading_boundary)
        self.assertNotIn("SECRET_AFTER_HEADING", stripped)
        self.assertIn("Intro with lone `", stripped)
        self.assertIn("Trailing prose with lone `", stripped)

        # R2 P1 #2: closing tags inside HTML comments and quoted HTML attributes must NOT close frames
        html_comment_and_attrs = (
            "<INSTRUCTIONS>\n"
            "<!-- </INSTRUCTIONS> -->\n"
            '<div title="</INSTRUCTIONS>" data-x=\'</INSTRUCTIONS>\'>body</div>\n'
            '<script>var close = "</INSTRUCTIONS>";</script>\n'
            "SECRET_AFTER_COMMENT_AND_ATTR\n"
            "</INSTRUCTIONS>\n"
            '<div title="<INSTRUCTIONS>">Visible user HTML</div>'
        )
        self.assertEqual(
            strip_codex_frames(html_comment_and_attrs).strip(),
            '<div title="<INSTRUCTIONS>">Visible user HTML</div>',
        )

        # Same HTML comment/attribute protection for OMP <system-reminder>
        omp_comment_attr = (
            '<system-reminder><!-- </system-reminder> --><span title="</system-reminder>">'
            "SECRET_OMP_TAIL</system-reminder>\n"
            "Visible OMP user prompt"
        )
        self.assertEqual(strip_omp_reminders(omp_comment_attr).strip(), "Visible OMP user prompt")

    def test_redact_frames_r3_escaped_backticks_quoted_gt_malformed_tags_and_comment_fences(self) -> None:
        from hoa_cli.history.redact import strip_codex_frames, strip_omp_reminders

        # R3 P1 #1a: escaped backtick (`\``) must NOT pair with a later backtick and mask a real frame
        escaped_bt = (
            r"Mention \` escaped tick" + "\n"
            "<INSTRUCTIONS>SECRET_ESCAPED_BT</INSTRUCTIONS>\n"
            "Later lone ` backtick"
        )
        got_bt = strip_codex_frames(escaped_bt)
        self.assertNotIn("SECRET_ESCAPED_BT", got_bt)
        self.assertIn(r"Mention \` escaped tick", got_bt)
        self.assertIn("Later lone ` backtick", got_bt)

        # R3 P1 #1b: opener with quoted `>` attribute followed immediately by indented pseudo-closer
        quoted_gt = (
            '<INSTRUCTIONS title="a>b">\n'
            "    </INSTRUCTIONS>\n"
            "SECRET_QUOTED_GT_TAIL\n"
            "</INSTRUCTIONS>\n"
            "Visible after quoted gt"
        )
        self.assertEqual(strip_codex_frames(quoted_gt).strip(), "Visible after quoted gt")

        # R3 P1 #2a: malformed `<div` and unclosed `<!--` before real frame opener must NOT swallow it
        malformed_div = "<div class=unclosed\n<INSTRUCTIONS>SECRET_AFTER_BAD_DIV</INSTRUCTIONS>\nKeep div"
        self.assertNotIn("SECRET_AFTER_BAD_DIV", strip_codex_frames(malformed_div))
        self.assertIn("Keep div", strip_codex_frames(malformed_div))

        unclosed_comment = "<!-- unclosed comment\n<INSTRUCTIONS>SECRET_AFTER_UNCLOSED_COMMENT</INSTRUCTIONS>\nKeep cmt"
        self.assertNotIn("SECRET_AFTER_UNCLOSED_COMMENT", strip_codex_frames(unclosed_comment))
        self.assertIn("Keep cmt", strip_codex_frames(unclosed_comment))

        # R3 P1 #2b: fence marker inside closed HTML comment must NOT start a fence masking a real frame
        comment_fence_single = "<!-- ``` -->\n<INSTRUCTIONS>SECRET_AFTER_CMT_FENCE</INSTRUCTIONS>\nKeep single"
        self.assertEqual(strip_codex_frames(comment_fence_single).strip(), "<!-- ``` -->\n\nKeep single")

        comment_fence_multi = "<!--\n```\n-->\n<system-reminder>SECRET_OMP_CMT_FENCE</system-reminder>\nKeep multi"
        self.assertNotIn("SECRET_OMP_CMT_FENCE", strip_omp_reminders(comment_fence_multi))
        self.assertIn("Keep multi", strip_omp_reminders(comment_fence_multi))

