"""Unit tests for OMP-scoped eval/PTC adoption and bash-bypass telemetry."""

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
from hoa_cli.history import omp as omp_mod
from hoa_cli.history.sources import Scope
from hoa_cli.history.trajectory import extract_all


def _assistant_tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "type": "message",
        "message": {
            "role": "assistant",
            "provider": "acme",
            "model": "fixture-model",
            "content": [{"type": "toolCall", "id": call_id, "name": name, "arguments": arguments}],
        },
    }


def _tool_result(call_id: str, name: str, text: str = "ok") -> dict:
    return {
        "type": "message",
        "message": {
            "role": "toolResult",
            "toolCallId": call_id,
            "toolName": name,
            "isError": False,
            "content": [{"type": "text", "text": text}],
        },
    }


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class OmpEvalPtcTelemetryTests(unittest.TestCase):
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

    def test_default_off_omits_telemetry_and_skips_classifiers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            _write_jsonl(
                tmp / "omp" / "proj-default" / "sess1.jsonl",
                [
                    {"type": "session", "version": 3, "id": "omp-default-1"},
                    {"type": "message", "message": {"role": "user", "content": "Run eval and bash"}},
                    _assistant_tool_call("e1", "eval", {"language": "py", "code": "await tool.grep({'pattern': 'x'})"}),
                    _tool_result("e1", "eval", "ok"),
                    _assistant_tool_call("e2", "eval", {"language": "js", "code": "const out = await sh`git status`;"}),
                    _tool_result("e2", "eval", "clean"),
                    _assistant_tool_call("b1", "bash", {"command": "python -c 'print(1)'"}),
                    _tool_result("b1", "bash", "1"),
                ],
            )

            with (
                patch.object(omp_mod, "_classify_omp_tool_call") as m_classify,
                patch.object(omp_mod, "_split_shell_commands") as m_split,
                patch.object(omp_mod, "_detect_eval_features_py") as m_py,
                patch.object(omp_mod, "_detect_eval_features") as m_eval,
            ):
                # 1. Direct extract_omp_root default (omp_eval_telemetry=False)
                emitted_metas: list[dict] = []
                omp_mod.extract_omp_root(
                    tmp / "omp",
                    Scope(),
                    lambda _sid, _rt, _proj, _path, meta, _steps: emitted_metas.append(meta) or True,
                )
                self.assertEqual(len(emitted_metas), 1)
                self.assertNotIn("omp_eval_telemetry", emitted_metas[0])

                # 2. Direct extract_all default (omp_eval_telemetry=False)
                out_api = tmp / "out_api"
                summary = extract_all(out_api, omp_roots=(tmp / "omp",))
                self.assertNotIn("omp_eval_telemetry", summary)
                manifest_api = json.loads((out_api / "extract-manifest.json").read_text(encoding="utf-8"))
                self.assertNotIn("omp_eval_telemetry", manifest_api)
                skeletons_api = self._rows(out_api / "skeletons.jsonl")
                self.assertEqual(len(skeletons_api), 1)
                self.assertNotIn("omp_eval_telemetry", skeletons_api[0])

                # 3. CLI default without --omp-eval-telemetry
                out_cli = tmp / "out_cli"
                stdout, _ = self._run("history", "extract", "--omp-root", str(tmp / "omp"), "--out-dir", str(out_cli))
                manifest_cli = json.loads(stdout)
                self.assertNotIn("omp_eval_telemetry", manifest_cli)
                skeleton_cli, = self._rows(out_cli / "skeletons.jsonl")
                self.assertNotIn("omp_eval_telemetry", skeleton_cli)
                self.assertTrue(all("omp_eval_telemetry" not in sp for sp in self._rows(out_cli / "spans.jsonl")))

                # Zero-overhead proof: none of the classifiers ran in any default path
                m_classify.assert_not_called()
                m_split.assert_not_called()
                m_py.assert_not_called()
                m_eval.assert_not_called()

            # 4. Contrast against default manifests produces zero OMP telemetry noise
            def _scored_row(row_id: str) -> dict:
                return {
                    "id": row_id,
                    "session_id": row_id.split("@")[0],
                    "judgment": {
                        "ok": True,
                        "answers": {
                            "anomaly_probe": {"type": "predicate", "value": True, "probability": 0.9},
                            "failure_mechanism": {"type": "choice", "value": "patch_thrash"},
                        },
                    },
                }

            focal_scored = tmp / "focal.jsonl"
            control_scored = tmp / "control.jsonl"
            _write_jsonl(focal_scored, [_scored_row("omp:proj-default:sess1@L1-8")])
            _write_jsonl(control_scored, [_scored_row("omp:proj-default:sess1@L1-8")])
            contrast_json, _ = self._run(
                "mine", "contrast",
                "--focal", str(focal_scored),
                "--control", str(control_scored),
                "--focal-manifest", str(out_cli / "extract-manifest.json"),
                "--control-manifest", str(out_api / "extract-manifest.json"),
            )
            self.assertNotIn("omp_eval_telemetry", json.loads(contrast_json))
            contrast_md, _ = self._run(
                "mine", "contrast",
                "--focal", str(focal_scored),
                "--control", str(control_scored),
                "--focal-manifest", str(out_cli / "extract-manifest.json"),
                "--control-manifest", str(out_api / "extract-manifest.json"),
                "--format", "markdown",
            )
            self.assertNotIn("OMP eval/PTC", contrast_md)

    def test_opt_in_python_api_enables_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            _write_jsonl(
                tmp / "omp" / "proj-optin" / "sess1.jsonl",
                [
                    {"type": "session", "version": 3, "id": "omp-optin-1"},
                    {"type": "message", "message": {"role": "user", "content": "Check opt-in"}},
                    _assistant_tool_call("e1", "eval", {"language": "py", "code": "await tool.read({'path': 'a.py'})"}),
                    _tool_result("e1", "eval", "ok"),
                    _assistant_tool_call("b1", "bash", {"command": "python -c 'print(1)'"}),
                    _tool_result("b1", "bash", "1"),
                ],
            )

            emitted_metas: list[dict] = []
            omp_mod.extract_omp_root(
                tmp / "omp",
                Scope(),
                lambda _sid, _rt, _proj, _path, meta, _steps: emitted_metas.append(meta) or True,
                omp_eval_telemetry=True,
            )
            self.assertEqual(len(emitted_metas), 1)
            self.assertEqual(emitted_metas[0]["omp_eval_telemetry"]["eval_ptc_calls"], 1)
            self.assertEqual(emitted_metas[0]["omp_eval_telemetry"]["bash_inline_bypass_calls"], 1)

            out_api = tmp / "out_api"
            summary = extract_all(out_api, omp_roots=(tmp / "omp",), omp_eval_telemetry=True)
            self.assertEqual(summary["omp_eval_telemetry"]["omp_sessions"], 1)
            self.assertEqual(summary["omp_eval_telemetry"]["eval_bypass_ratio"], 0.5)
            self.assertEqual(summary["omp_eval_telemetry"]["ptc_adoption"], 0.5)
            skeleton, = self._rows(out_api / "skeletons.jsonl")
            self.assertEqual(skeleton["omp_eval_telemetry"]["eval_calls"], 1)

    def test_omp_eval_ptc_commit_and_bash_inline_bypasses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            omp_proj = tmp / "omp" / "proj-a"
            records: list[dict] = [
                {"type": "session", "version": 3, "id": "omp-eval-1"},
                {"type": "message", "message": {"role": "user", "content": "Inspect and patch files"}},
                # 1. Plain eval (neither PTC nor commit)
                _assistant_tool_call("c1", "eval", {"language": "py", "code": "print(1 + 2)"}),
                _tool_result("c1", "eval", "3"),
                # 1b. Plain Python eval with method `.read()` and bridge name inside string literal (must NOT count as PTC)
                _assistant_tool_call(
                    "c1b",
                    "eval",
                    {
                        "language": "py",
                        "code": "with open('x.txt') as f:\n    print(f.read(), 'read(x) tool.grep commit.draft')",
                    },
                ),
                _tool_result("c1b", "eval", "contents"),
                # 1c. Plain JS eval with method `.read()` and comment/string mentioning `tool.grep` (must NOT count as PTC)
                _assistant_tool_call(
                    "c1c",
                    "eval",
                    {
                        "language": "js",
                        "code": "const s = 'read(x) tool.grep'; // sh('ls')\nconsole.log(stream.read());",
                    },
                ),
                _tool_result("c1c", "eval", "ok"),
                # 2. Eval with tool.* PTC bridge
                _assistant_tool_call("c2", "eval", {"language": "py", "code": "res = await tool.grep({'pattern': 'foo'})"}),
                _tool_result("c2", "eval", "matches"),
                # 3. Eval with PTC helper (judge_batch) + commit.*
                _assistant_tool_call(
                    "c3",
                    "eval",
                    {
                        "language": "py",
                        "code": "out = judge_batch(items)\nd = await commit.draft()\nawait d.commit('feat: test')",
                    },
                ),
                _tool_result("c3", "eval", "committed"),
                # 4. Eval with JS host bridge helper (read / judgeBatch / workpool)
                _assistant_tool_call("c4", "eval", {"language": "js", "code": "const txt = await read('a.txt'); await workpool(jobs);"}),
                _tool_result("c4", "eval", "done"),
                # 4b. Eval with JS tagged template `sh` host bridge call
                _assistant_tool_call("c4b", "eval", {"language": "js", "code": "const out = await sh`git status`;"}),
                _tool_result("c4b", "eval", "clean"),
                # 5. Bash bypass: python -c
                _assistant_tool_call("c5", "bash", {"command": "python -c \"import json; print(json.dumps({'a': 1}))\""}),
                _tool_result("c5", "bash", '{"a": 1}'),
                # 6. Bash bypass: python3 - <<'PY'
                _assistant_tool_call("c6", "bash", {"command": "python3 - <<'PY'\nprint('hi')\nPY"}),
                _tool_result("c6", "bash", "hi"),
                # 7. Bash bypass: bun -e
                _assistant_tool_call("c7", "bash", {"command": "bun -e 'console.log(1)'"}),
                _tool_result("c7", "bash", "1"),
                # 8. Bash bypass: node -e (chained after cd &&)
                _assistant_tool_call("c8", "bash", {"command": "cd src && node -e \"console.log('ok')\""}),
                _tool_result("c8", "bash", "ok"),
                # 8b. Bash bypass: Windows-style path to python.exe -c
                _assistant_tool_call("c8b", "bash", {"command": r".venv\Scripts\python.exe -c 'print(2)'"}),
                _tool_result("c8b", "bash", "2"),
                # 9. Normal bash (NOT a bypass: script file, pytest, python -m)
                _assistant_tool_call("c9", "bash", {"command": "python -m pytest -q && python scripts/check.py"}),
                _tool_result("c9", "bash", "10 passed"),
                # 9b. Normal bash mentioning `python -c` in quoted arg / comment / cat heredoc (NOT a bypass)
                _assistant_tool_call(
                    "c9b",
                    "bash",
                    {"command": "# use python -c for this task\nrg 'use python -c' README.md && git status"},
                ),
                _tool_result("c9b", "bash", "clean"),
                # 9c. Normal bash heredoc into cat containing `python -c` text (NOT a bypass)
                _assistant_tool_call(
                    "c9c",
                    "bash",
                    {"command": "cat <<'EOF'\npython -c 'print(1)'\nnode -e 'console.log(2)'\nEOF"},
                ),
                _tool_result("c9c", "bash", "printed"),
                # 10. Non-bash/non-eval tool call (read)
                _assistant_tool_call("c10", "read", {"path": "README.md"}),
                _tool_result("c10", "read", "# readme"),
            ]
            _write_jsonl(omp_proj / "sess1.jsonl", records)

            out = tmp / "out"
            stdout, _ = self._run(
                "history", "extract", "--omp-root", str(tmp / "omp"), "--omp-eval-telemetry", "--out-dir", str(out),
            )
            manifest = json.loads(stdout)
            skeleton, = self._rows(out / "skeletons.jsonl")

            # 7 eval calls (4 PTC: c2, c3, c4, c4b; 1 commit: c3; 3 plain: c1, c1b, c1c),
            # 5 bash bypasses (c5..c8b), 3 normal bash (c9, c9b, c9c), 1 read (c10) = 16 total tool calls.
            expected = {
                "eval_bypass_ratio": round(5 / 12, 4),  # 5 / (7 + 5)
                "ptc_adoption": round(4 / 16, 4),       # 4 / 16
                "ptc_eval_share": round(4 / 7, 4),      # 4 / 7
                "eval_calls": 7,
                "eval_ptc_calls": 4,
                "eval_commit_calls": 1,
                "bash_inline_bypass_calls": 5,
                "total_tool_calls": 16,
            }
            self.assertEqual(skeleton["omp_eval_telemetry"], expected)
            self.assertEqual(
                manifest["omp_eval_telemetry"],
                {"omp_sessions": 1, **expected},
            )
            # Spans must not duplicate session-level eval telemetry.
            spans = self._rows(out / "spans.jsonl")
            self.assertTrue(spans)
            self.assertTrue(all("omp_eval_telemetry" not in span for span in spans))

    def test_non_omp_sessions_excluded_zero_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            # Pi session with bash `python -c` and even a hypothetical `eval` call: must NOT emit OMP metrics.
            pi_proj = tmp / "pi" / "proj-pi"
            _write_jsonl(
                pi_proj / "pi1.jsonl",
                [
                    {"type": "session", "version": 3, "id": "pi1"},
                    {"type": "message", "message": {"role": "user", "content": "Run script"}},
                    _assistant_tool_call("p1", "bash", {"command": "python -c 'print(1)'"}),
                    _tool_result("p1", "bash", "1"),
                    _assistant_tool_call("p2", "eval", {"language": "py", "code": "read('a.txt')"}),
                    _tool_result("p2", "eval", "ok"),
                ],
            )
            # Claude session with bash `node -e`: must NOT emit OMP metrics.
            claude_proj = tmp / "claude" / "proj-claude"
            _write_jsonl(
                claude_proj / "cl1.jsonl",
                [
                    {"type": "user", "message": {"role": "user", "content": "Check output"}},
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "node -e 'console.log(1)'"}},
                            ],
                        },
                    },
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "1"}],
                        },
                    },
                ],
            )

            out = tmp / "out"
            stdout, _ = self._run(
                "history", "extract",
                "--pi-root", str(tmp / "pi"),
                "--claude-root", str(tmp / "claude"),
                "--omp-eval-telemetry",
                "--out-dir", str(out),
            )
            manifest = json.loads(stdout)
            skeletons = self._rows(out / "skeletons.jsonl")
            self.assertEqual(len(skeletons), 2)
            self.assertNotIn("omp_eval_telemetry", manifest)
            for sk in skeletons:
                self.assertNotIn("omp_eval_telemetry", sk)

    def test_zero_division_edge_case_zero_eval_zero_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            omp_proj = tmp / "omp" / "proj-zero"
            # Session 1: OMP with only non-eval, non-bypass tool calls (0 eval + 0 bypass, 2 tools)
            _write_jsonl(
                omp_proj / "s1.jsonl",
                [
                    {"type": "session", "version": 3, "id": "z1"},
                    {"type": "message", "message": {"role": "user", "content": "Read file"}},
                    _assistant_tool_call("r1", "read", {"path": "foo.py"}),
                    _tool_result("r1", "read", "code"),
                    _assistant_tool_call("b1", "bash", {"command": "git status"}),
                    _tool_result("b1", "bash", "clean"),
                ],
            )
            # Session 2: OMP with zero tool calls at all (0 tools, 0 eval, 0 bypass)
            _write_jsonl(
                omp_proj / "s2.jsonl",
                [
                    {"type": "session", "version": 3, "id": "z2"},
                    {"type": "message", "message": {"role": "user", "content": "Explain design"}},
                    {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "Here is the design."}]}},
                ],
            )

            out = tmp / "out"
            stdout, _ = self._run(
                "history", "extract", "--omp-root", str(tmp / "omp"), "--omp-eval-telemetry", "--out-dir", str(out),
            )
            manifest = json.loads(stdout)
            by_id = {sk["id"]: sk for sk in self._rows(out / "skeletons.jsonl")}

            self.assertEqual(
                by_id["omp:proj-zero:s1"]["omp_eval_telemetry"],
                {
                    "eval_bypass_ratio": None,
                    "ptc_adoption": 0.0,
                    "ptc_eval_share": None,
                    "eval_calls": 0,
                    "eval_ptc_calls": 0,
                    "eval_commit_calls": 0,
                    "bash_inline_bypass_calls": 0,
                    "total_tool_calls": 2,
                },
            )
            self.assertEqual(
                by_id["omp:proj-zero:s2"]["omp_eval_telemetry"],
                {
                    "eval_bypass_ratio": None,
                    "ptc_adoption": None,
                    "ptc_eval_share": None,
                    "eval_calls": 0,
                    "eval_ptc_calls": 0,
                    "eval_commit_calls": 0,
                    "bash_inline_bypass_calls": 0,
                    "total_tool_calls": 0,
                },
            )
            self.assertEqual(
                manifest["omp_eval_telemetry"],
                {
                    "omp_sessions": 2,
                    "eval_bypass_ratio": None,
                    "ptc_adoption": 0.0,
                    "ptc_eval_share": None,
                    "eval_calls": 0,
                    "eval_ptc_calls": 0,
                    "eval_commit_calls": 0,
                    "bash_inline_bypass_calls": 0,
                    "total_tool_calls": 2,
                },
            )

    def test_mixed_omp_and_pi_aggregate_and_contrast_surface(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            # OMP session in focal root: 1 eval (PTC), 1 bash bypass, 3 total tools
            _write_jsonl(
                tmp / "omp" / "proj" / "o1.jsonl",
                [
                    {"type": "session", "version": 3, "id": "o1"},
                    {"type": "message", "message": {"role": "user", "content": "Run check"}},
                    _assistant_tool_call("e1", "eval", {"language": "py", "code": "sh('git status')"}),
                    _tool_result("e1", "eval", "ok"),
                    _assistant_tool_call("b1", "bash", {"command": "python -c 'print(42)'"}),
                    _tool_result("b1", "bash", "42"),
                    _assistant_tool_call("r1", "read", {"path": "x.py"}),
                    _tool_result("r1", "read", "pass"),
                ],
            )
            # Pi session in same extraction: 2 bash bypasses -> must NOT pollute OMP aggregate
            _write_jsonl(
                tmp / "pi" / "proj" / "p1.jsonl",
                [
                    {"type": "session", "version": 3, "id": "p1"},
                    {"type": "message", "message": {"role": "user", "content": "Run script"}},
                    _assistant_tool_call("pb1", "bash", {"command": "python -c 'print(1)'"}),
                    _tool_result("pb1", "bash", "1"),
                    _assistant_tool_call("pb2", "bash", {"command": "node -e 'console.log(2)'"}),
                    _tool_result("pb2", "bash", "2"),
                ],
            )

            focal_out = tmp / "focal_out"
            stdout, _ = self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--pi-root", str(tmp / "pi"),
                "--omp-eval-telemetry",
                "--out-dir", str(focal_out),
            )
            manifest = json.loads(stdout)
            self.assertEqual(manifest["skeleton_count"], 2)
            self.assertEqual(manifest["omp_eval_telemetry"]["omp_sessions"], 1)
            self.assertEqual(manifest["omp_eval_telemetry"]["bash_inline_bypass_calls"], 1)
            self.assertEqual(manifest["omp_eval_telemetry"]["eval_calls"], 1)
            self.assertEqual(manifest["omp_eval_telemetry"]["eval_bypass_ratio"], 0.5)
            self.assertEqual(manifest["omp_eval_telemetry"]["ptc_adoption"], round(1 / 3, 4))

            # Control cohort manifest with zero OMP sessions (Pi-only)
            control_out = tmp / "control_out"
            self._run(
                "history", "extract", "--pi-root", str(tmp / "pi"), "--omp-eval-telemetry", "--out-dir", str(control_out),
            )

            # Minimal scored ledgers for contrast
            def _scored_row(row_id: str, bucket: str) -> dict:
                return {
                    "id": row_id,
                    "session_id": row_id.split("@")[0],
                    "judgment": {
                        "ok": True,
                        "answers": {
                            "anomaly_probe": {"type": "predicate", "value": True, "probability": 0.9},
                            "failure_mechanism": {"type": "choice", "value": bucket},
                        },
                    },
                }

            focal_scored = tmp / "focal.jsonl"
            control_scored = tmp / "control.jsonl"
            _write_jsonl(focal_scored, [_scored_row("omp:proj:o1@L1-8", "patch_thrash")])
            _write_jsonl(control_scored, [_scored_row("pi:proj:p1@L1-6", "patch_thrash")])

            contrast_json_str, _ = self._run(
                "mine", "contrast",
                "--focal", str(focal_scored),
                "--control", str(control_scored),
                "--focal-manifest", str(focal_out / "extract-manifest.json"),
                "--control-manifest", str(control_out / "extract-manifest.json"),
            )
            contrast_report = json.loads(contrast_json_str)
            self.assertIn("omp_eval_telemetry", contrast_report)
            self.assertIn("focal", contrast_report["omp_eval_telemetry"])
            self.assertNotIn("control", contrast_report["omp_eval_telemetry"])
            self.assertEqual(contrast_report["omp_eval_telemetry"]["focal"]["eval_bypass_ratio"], 0.5)

            contrast_md, _ = self._run(
                "mine", "contrast",
                "--focal", str(focal_scored),
                "--control", str(control_scored),
                "--focal-manifest", str(focal_out / "extract-manifest.json"),
                "--control-manifest", str(control_out / "extract-manifest.json"),
                "--format", "markdown",
            )
            self.assertIn("OMP eval/PTC", contrast_md)
            self.assertIn("eval_bypass_ratio=50.0%", contrast_md)
            self.assertIn("ptc_adoption=33.3%", contrast_md)

    def test_incremental_cursor_counts_only_in_window_tool_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            sess = tmp / "omp" / "proj" / "inc.jsonl"
            initial = [
                {"type": "session", "version": 3, "id": "inc"},
                {"type": "message", "message": {"role": "user", "content": "Part 1"}},
                _assistant_tool_call("c1", "bash", {"command": "python -c 'print(1)'"}),
                _tool_result("c1", "bash", "1"),
            ]
            _write_jsonl(sess, initial)
            cursor = tmp / "cursor.json"

            out1 = tmp / "out1"
            stdout1, _ = self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--cursor-file", str(cursor),
                "--omp-eval-telemetry",
                "--out-dir", str(out1),
            )
            m1 = json.loads(stdout1)
            self.assertEqual(m1["omp_eval_telemetry"]["bash_inline_bypass_calls"], 1)
            self.assertEqual(m1["omp_eval_telemetry"]["eval_calls"], 0)

            # Append an eval PTC call and re-extract incrementally; pre-window bypass must not double-count.
            appended = initial + [
                _assistant_tool_call("c2", "eval", {"language": "py", "code": "await tool.read({'path': 'a.py'})"}),
                _tool_result("c2", "eval", "ok"),
            ]
            _write_jsonl(sess, appended)

            out2 = tmp / "out2"
            stdout2, _ = self._run(
                "history", "extract",
                "--omp-root", str(tmp / "omp"),
                "--cursor-file", str(cursor),
                "--omp-eval-telemetry",
                "--out-dir", str(out2),
            )
            m2 = json.loads(stdout2)
            self.assertEqual(m2["omp_eval_telemetry"]["bash_inline_bypass_calls"], 0)
            self.assertEqual(m2["omp_eval_telemetry"]["eval_calls"], 1)
            self.assertEqual(m2["omp_eval_telemetry"]["eval_ptc_calls"], 1)
            self.assertEqual(m2["omp_eval_telemetry"]["eval_bypass_ratio"], 0.0)
            self.assertEqual(m2["omp_eval_telemetry"]["ptc_adoption"], 1.0)


if __name__ == "__main__":
    unittest.main()
