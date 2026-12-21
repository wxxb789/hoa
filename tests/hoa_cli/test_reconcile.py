"""Unit tests for chunked L3 rule indexing and multi-channel BM25 retrieval."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from hoa_cli.cli import main
from hoa_cli.decisions.rubric import DEFAULT_MINING_RUBRICS, load_stage
from hoa_cli.rubrics.reconcile import (
    _TAXONOMY_HINTS,
    RuleRetriever,
    build_baseline_index,
    is_baseline_index,
)

FAKE_SECRET = "ghp_" + "z" * 28


class ReconcileTaxonomyTests(unittest.TestCase):
    RULE_TOPICS = {
        "agent_delegation_skills_memory": "authoring installers",
        "config_ownership_drift": "bootstrap templates",
        "delegation_memory_contract": "acceptance contracts",
        "delegation_skills_memory": "subagent consolidation",
        "delivery_ci_git_worktree": "billing runners",
        "env_os_shell_hooks": "shell shims",
        "env_os_shell_isolation": "filesystem junctions",
        "idempotent_config_ownership": "idempotency wedge",
        "novel_systemic_lesson": "systemic guardrails",
        "os_shell_hook_subprocess": "subprocess spawn",
        "pr_ci_merge_worktree": "automerge races",
        "shared_tree_cli_hygiene": "ansi escapes",
        "unclassified_novel_friction": "hidden failures",
        "unclassified_novel_lesson": "reusable rules",
    }

    def test_taxonomy_hint_keys_match_active_nonroutine_labels(self) -> None:
        active_labels = set()
        for stage_name in ("l0", "l1-v1", "l1-v2"):
            stage = load_stage(DEFAULT_MINING_RUBRICS, stage_name, require_axes=True)
            axis = next(
                q for q in stage["questions"] if q["name"] == stage["mech_question"]
            )
            active_labels.update(
                {choice["value"] for choice in axis["choices"]} - set(stage["routine_labels"])
            )
        self.assertEqual(set(_TAXONOMY_HINTS), active_labels)
        self.assertEqual(set(self.RULE_TOPICS), active_labels)

    def test_taxonomy_boost_reranks_relevant_rule_for_each_active_label(self) -> None:
        for label, topic in self.RULE_TOPICS.items():
            with self.subTest(label=label):
                # The distractor has more literal query hits; only the taxonomy can
                # add topic evidence for the relevant rule.
                chunks = [
                    {
                        "id": locator,
                        "path": f"{locator}.md",
                        "role": "target",
                        "repo": "test",
                        "heading": "",
                        "l_start": 1,
                        "text": text,
                    }
                    for locator, text in (
                        ("distractor", "orchard orchard quartz"),
                        ("relevant", f"orchard {topic}"),
                    )
                ]
                retriever = RuleRetriever({"chunks": chunks})
                baseline, _ = retriever.retrieve({"text": "orchard"}, top_k=2)
                boosted, _ = retriever.retrieve(
                    {"text": "orchard", "l1_taxonomy": label}, top_k=2
                )
                self.assertEqual([c["id"] for c in baseline], ["distractor", "relevant"])
                self.assertEqual([c["id"] for c in boosted], ["relevant", "distractor"])
                self.assertGreater(boosted[0]["score"], baseline[1]["score"])


class _CaptureStateHandler(BaseHTTPRequestHandler):
    captured_states: list[str] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.__class__.captured_states.append(str(body.get("input", "")))
        answers = []
        for q in body.get("questions", []):
            if q["type"] == "choice":
                pick = q["choices"][0]["value"]
                answers.append({
                    "name": q["name"],
                    "type": "choice",
                    "choice": pick,
                    "confidence": 0.9,
                    "probabilities": [{"value": c["value"], "probability": 0.9 if c["value"] == pick else 0.05} for c in q["choices"]],
                })
            elif q["type"] == "score":
                answers.append({
                    "name": q["name"],
                    "type": "score",
                    "score": 0.1,
                    "confidence": 0.9,
                    "probabilities": [{"value": i, "label": lvl["label"], "probability": 0.9 if i == 0 else 0.05} for i, lvl in enumerate(q["levels"])],
                })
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


class ReconcileIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        server = cls.enterClassContext(_Server(("127.0.0.1", 0), _CaptureStateHandler))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)
        cls.base_url = f"http://127.0.0.1:{server.server_port}/v1"

    def setUp(self) -> None:
        self.xdg = self.enterContext(tempfile.TemporaryDirectory())
        _CaptureStateHandler.captured_states.clear()

    def _run(self, *args: str, expected: int = 0) -> tuple[str, str]:
        env = {
            k: v for k, v in os.environ.items()
            if not k.startswith(("HOA_", "RUBRIC_JUDGE_", "SESSION_HISTORY_MINING_", "GHC_DECISIONS_",
                                 "EVALS_", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "TYPESAFE_API_KEY"))
        }
        env["XDG_CONFIG_HOME"] = self.xdg
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err):
            status = main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return out.getvalue(), err.getvalue()

    def _make_sample_repos(self, root: Path) -> tuple[Path, Path]:
        target = root / "target-repo"
        sibling = root / "sibling-dotfiles"
        (target / "skills" / "ops" / "demo-skill" / "references").mkdir(parents=True)
        (target / "scripts").mkdir(parents=True)
        (target / "docs" / "plans").mkdir(parents=True)
        (sibling / "docs").mkdir(parents=True)

        # Long AGENTS.md where the critical rule lives past 4,000 chars (would be truncated by static baseline)
        filler = "\n\n".join(f"Paragraph {i}: routine guidance about formatting and naming." for i in range(45))
        (target / "AGENTS.md").write_text(
            f"# Target Governance\n\n## Intro\n{filler}\n\n"
            f"## Windows Subprocess Guard\n"
            f"Always pass `creationflags=subprocess.CREATE_NO_WINDOW` to prevent black console flash on Windows.\n"
            f"Never leak token {FAKE_SECRET}.\n",
            encoding="utf-8",
        )
        # Deep skill + reference with bilingual frontmatter
        (target / "skills" / "ops" / "demo-skill" / "SKILL.md").write_text(
            "---\n"
            "name: demo-skill\n"
            "metadata:\n"
            "  summary: \"guard hook PATH and non-interactive shell shims\"\n"
            "  summary_zh: \"防止非交互式 hook 丢失 PATH 与垫片\"\n"
            "---\n"
            "# Demo Skill\n\n## Hook PATH\nHooks execute under `/bin/sh` without `.zshrc` shims.\n",
            encoding="utf-8",
        )
        (target / "skills" / "ops" / "demo-skill" / "references" / "deep.md").write_text(
            "# Deep Reference\n\n## Sandbox Isolation\n"
            "Override both `HOME` and `LOCALAPPDATA` when smoke-testing Windows installers.\n",
            encoding="utf-8",
        )
        # Mechanical Python gate script
        (target / "scripts" / "check_privacy.py").write_text(
            '"""Public repository privacy gate checking leaked tokens and work hosts."""\n'
            'FORBIDDEN_PATTERN = r"ghp_[A-Za-z0-9]{20,}"\n\n'
            'def check_tree(paths):\n'
            '    """Fail if any tracked file contains private tokens."""\n'
            '    raise SystemExit("privacy gate failed: leaked secret token")\n',
            encoding="utf-8",
        )
        # Historical plan must be skipped
        (target / "docs" / "plans" / "old-plan.md").write_text(
            "# Old Plan\n\nCREATE_NO_WINDOW should not come from docs/plans.\n",
            encoding="utf-8",
        )
        # Sibling repo rule for route_to_sibling_repo
        (sibling / "AGENTS.md").write_text("# Sibling Dotfiles\n\n## Templates\nOwned by dotfiles.\n", encoding="utf-8")
        (sibling / "docs" / "chezmoi.md").write_text(
            "# Chezmoi Templates\n\n## Source vs Target\n"
            "Never edit generated `~/.claude/settings.json`; edit the chezmoi source template instead.\n"
            "中文提示：禁止直接修改生成的配置文件，必须修改模板源文件。\n",
            encoding="utf-8",
        )
        return target, sibling

    def test_chunking_preserves_tails_extracts_ast_gates_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            target, sibling = self._make_sample_repos(Path(tmp_s))
            index = build_baseline_index([target], sibling_repos=[sibling], chunk_max_chars=900)
            self.assertTrue(is_baseline_index(index))
            self.assertEqual(index["target_repos"], ["target-repo"])
            self.assertEqual(index["sibling_repos"], ["sibling-dotfiles"])

            blob = json.dumps(index, ensure_ascii=False)
            self.assertNotIn(FAKE_SECRET, blob)
            self.assertIn("<REDACTED_GH_TOKEN>", blob)
            # Tail of long AGENTS.md must survive intact (no truncation)
            self.assertIn("CREATE_NO_WINDOW", blob)
            # Deep skill reference and AST gate must be indexed
            paths = {c["path"] for c in index["chunks"]}
            self.assertIn("skills/ops/demo-skill/references/deep.md", paths)
            self.assertIn("scripts/check_privacy.py", paths)
            self.assertNotIn("docs/plans/old-plan.md", paths)
            # Bilingual summary_zh must appear in shared digest
            self.assertIn("防止非交互式 hook 丢失 PATH 与垫片", index["shared_digest"])

            # Determinism: building twice yields identical JSON
            index2 = build_baseline_index([target], sibling_repos=[sibling], chunk_max_chars=900)
            self.assertEqual(json.dumps(index, sort_keys=True), json.dumps(index2, sort_keys=True))

    def test_multichannel_bm25_retrieves_identifiers_cjk_and_sibling_chunks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            target, sibling = self._make_sample_repos(Path(tmp_s))
            index = build_baseline_index([target], sibling_repos=[sibling], chunk_max_chars=900)
            retriever = RuleRetriever(index)

            # 1. Exact identifier in long tail of AGENTS.md
            chunks_win, meta_win = retriever.retrieve({
                "id": "s1",
                "text": "[L10 USER] Black cmd windows flash!\n[L12 ASST] Pass CREATE_NO_WINDOW to subprocess.run.",
                "l1_taxonomy": "os_shell_hook_subprocess",
            })
            self.assertTrue(any(c["path"] == "AGENTS.md" and "CREATE_NO_WINDOW" in c["text"] for c in chunks_win[:2]))
            self.assertFalse(meta_win["low_lexical_overlap"])

            # 2. Deep skill reference via env var identifier
            chunks_ref, _ = retriever.retrieve({
                "id": "s2",
                "text": "[L10 TOOL_ERR] Installer overwrote live junction because LOCALAPPDATA was not overridden.",
            })
            self.assertEqual(chunks_ref[0]["path"], "skills/ops/demo-skill/references/deep.md")

            # 3. CJK-only query matching sibling repo rule
            chunks_zh, _ = retriever.retrieve({
                "id": "s3",
                "text": "[L10 USER] 禁止直接修改生成的配置文件，每次 apply 都会覆盖，必须改模板源文件。",
            })
            self.assertTrue(any(c["role"] == "sibling" and c["path"] == "docs/chezmoi.md" for c in chunks_zh[:2]))

            # 4. AST-extracted Python gate
            chunks_py, _ = retriever.retrieve({
                "id": "s4",
                "text": "[L10 TOOL_ERR] privacy gate failed: leaked secret token in tracked file.",
            })
            self.assertTrue(any(c["path"] == "scripts/check_privacy.py" for c in chunks_py[:2]))

    def test_cli_baseline_index_and_judge_shared_prefix_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            tmp = Path(tmp_s)
            target, sibling = self._make_sample_repos(tmp)
            idx_path = tmp / "baseline-index.json"
            spans_path = tmp / "l3-candidates.jsonl"
            out_path = tmp / "l3-scored.jsonl"
            cache_dir = tmp / "cache"

            stdout, _ = self._run(
                "mine", "baseline",
                "--repo", str(target),
                "--sibling-repo", str(sibling),
                "--output", str(idx_path),
            )
            report = json.loads(stdout)
            self.assertEqual(report["format"], "index")
            self.assertGreaterEqual(report["chunk_count"], 5)

            spans_path.write_text(
                "\n".join([
                    json.dumps({"id": "sp1", "text": "[L1 USER] Pass CREATE_NO_WINDOW to subprocess.run"}),
                    json.dumps({"id": "sp2", "text": "[L1 USER] Override LOCALAPPDATA in installer smoke test"}),
                ]) + "\n",
                encoding="utf-8",
            )
            stdout, _ = self._run(
                "mine", "judge",
                "--stage", "l3-novelty",
                "--base-url", self.base_url,
                "--model", "stub-decisions",
                "--baseline-file", str(idx_path),
                "--cache-dir", str(cache_dir),
                "--input", str(spans_path),
                "--output", str(out_path),
            )
            judge_report = json.loads(stdout)
            self.assertEqual(judge_report["baseline_mode"], "chunked_index")
            self.assertEqual(judge_report["ok"], 2)
            self.assertEqual(len(_CaptureStateHandler.captured_states), 2)

            # Both requests share the exact byte-identical Shared Digest prefix
            prefix = json.loads(idx_path.read_text(encoding="utf-8"))["shared_digest"]
            for state in _CaptureStateHandler.captured_states:
                self.assertTrue(state.startswith(prefix))
                self.assertNotIn(FAKE_SECRET, state)

            # Output JSONL attaches retrieval locators
            scored = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()]
            self.assertIn("retrieval", scored[0])
            self.assertTrue(scored[0]["retrieval"]["top_chunks"][0]["locator"].startswith("target:target-repo/"))

            # Second run hits cache with zero new HTTP requests
            _CaptureStateHandler.captured_states.clear()
            self._run(
                "mine", "judge",
                "--stage", "l3-novelty",
                "--base-url", self.base_url,
                "--model", "stub-decisions",
                "--baseline-file", str(idx_path),
                "--cache-dir", str(cache_dir),
                "--input", str(spans_path),
                "--output", str(out_path),
            )
            self.assertEqual(len(_CaptureStateHandler.captured_states), 0)

    def test_git_ls_files_handles_non_ascii_paths_and_enforces_chunk_and_retrieval_budgets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_s:
            repo = Path(tmp_s) / "unicode-repo"
            (repo / "docs").mkdir(parents=True)
            (repo / "docs" / "规则.md").write_text(
                "# 中文规则\n\n## 长行切片\n" + ("ALPHA_RULE " * 300) + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "docs/规则.md"], check=True)

            index = build_baseline_index([repo], chunk_max_chars=500)
            paths = {c["path"] for c in index["chunks"]}
            self.assertIn("docs/规则.md", paths)
            self.assertGreater(len(index["chunks"]), 1)
            self.assertTrue(all(len(c["text"]) <= 500 for c in index["chunks"]))

            retriever = RuleRetriever(index)
            # Budget smaller than the first chunk must enforce max_chars strictly (return 0 chunks).
            tiny, _ = retriever.retrieve({"id": "q1", "text": "ALPHA_RULE"}, max_chars=200)
            self.assertEqual(tiny, [])
            # Budget large enough for one chunk returns bounded chunks within max_chars.
            bounded, _ = retriever.retrieve({"id": "q2", "text": "ALPHA_RULE"}, max_chars=700)
            self.assertEqual(len(bounded), 1)
            self.assertLessEqual(len(bounded[0]["text"]), 500)

    def test_frontmatter_uses_yaml_safe_load_for_quoted_multiline_and_malformed_yaml(self) -> None:
        from hoa_cli.rubrics.reconcile import chunk_markdown

        md_complex = (
            "---\n"
            'name: "quoted: with colon"\n'
            "description: >-\n"
            "  Folded summary with\n"
            "  nested details.\n"
            "metadata:\n"
            "  summary: 'single ''escaped'' quote'\n"
            '  summary_zh: "中文：带冒号和\\"引号\\""\n'
            "---\n"
            "# Heading\n\nBody text.\n"
        )
        chunks, summary = chunk_markdown(
            md_complex, role="target", repo="demo", rel_path="skills/a/SKILL.md", tier=2,
        )
        self.assertEqual(summary["name"], "quoted: with colon")
        self.assertEqual(summary["summary"], "single 'escaped' quote")
        self.assertEqual(summary["summary_zh"], '中文：带冒号和"引号"')
        self.assertEqual(chunks[0]["l_start"], 10)

        md_bad = "---\nname: [unclosed: yaml\n---\n# Fallback\n\nStill indexed.\n"
        bad_chunks, bad_summary = chunk_markdown(
            md_bad, role="target", repo="demo", rel_path="skills/bad/SKILL.md", tier=2,
        )
        self.assertEqual(bad_summary["name"], "")
        self.assertEqual(len(bad_chunks), 1)
        self.assertIn("Still indexed.", bad_chunks[0]["text"])

    def test_frontmatter_bom_empty_ellipsis_invalid_date_cycle_and_typed_fields(self) -> None:
        from hoa_cli.rubrics.reconcile import _parse_frontmatter, chunk_markdown

        # UTF-8 BOM + YAML `...` closer + `---Heading` inside body not mistaken for closer
        md_bom = (
            "\ufeff---\r\n"
            "name: bom-skill\r\n"
            "metadata:\r\n"
            "  summary: uses ellipsis closer\r\n"
            "  flag: true\r\n"
            "...\r\n"
            "---Heading\r\n\r\nBody after BOM.\r\n"
        )
        meta, body, start_line = _parse_frontmatter(md_bom)
        self.assertEqual(meta, {"name": "bom-skill", "summary": "uses ellipsis closer"})
        self.assertNotIn("flag", meta)
        self.assertEqual(start_line, 7)
        self.assertTrue(body.startswith("---Heading"))

        # `---Heading` immediately after opening `---` must not close frontmatter prematurely
        md_dash_heading = "---\nname: real\n---Heading\n---\n# Title\n"
        meta_dh, _, start_dh = _parse_frontmatter(md_dash_heading)
        # Invalid YAML due to `---Heading` inside block falls back cleanly while preserving body line
        self.assertEqual(meta_dh, {})
        self.assertEqual(start_dh, 5)

        # Empty frontmatter block
        md_empty = "---\n---\n# Empty FM\n\nBody.\n"
        meta_e, body_e, start_e = _parse_frontmatter(md_empty)
        self.assertEqual(meta_e, {})
        self.assertEqual(start_e, 3)
        self.assertTrue(body_e.startswith("# Empty FM"))

        # Invalid YAML date raises ValueError inside PyYAML constructor — must be caught cleanly
        md_bad_date = "---\nname: bad-date\ndate: 2026-02-30\n---\n# After Date\n\nStill indexed.\n"
        chunks_d, summary_d = chunk_markdown(
            md_bad_date, role="target", repo="demo", rel_path="skills/d/SKILL.md", tier=2,
        )
        self.assertEqual(summary_d["name"], "")
        self.assertEqual(len(chunks_d), 1)
        self.assertIn("Still indexed.", chunks_d[0]["text"])

        # Circular YAML alias must not cause RecursionError
        md_cycle = "---\nname: cyclic\nmetadata: &m\n  summary: ok\n  metadata: *m\n---\n# Cycle\n\nBody.\n"
        meta_c, _, _ = _parse_frontmatter(md_cycle)
        self.assertEqual(meta_c, {"name": "cyclic", "summary": "ok"})

        # R2 P2 #4: schema hierarchy & strict scalar types:
        # - metadata.name must NEVER overwrite top-level name (and must not populate name if absent)
        # - list-typed values for scalar fields (name/description/summary) must be rejected
        md_hierarchy = (
            "---\n"
            "name: top-level-name\n"
            "description:\n"
            "  - not\n"
            "  - a scalar\n"
            "metadata:\n"
            "  name: nested-should-not-win\n"
            "  summary: valid scalar summary\n"
            "  summary_zh:\n"
            "    - list\n"
            "    - rejected\n"
            "---\n"
            "# Body\n"
        )
        meta_h, _, _ = _parse_frontmatter(md_hierarchy)
        self.assertEqual(meta_h, {"name": "top-level-name", "summary": "valid scalar summary"})

        md_nested_only_name = "---\nmetadata:\n  name: wrong-level\n---\n# Body\n"
        meta_n, _, _ = _parse_frontmatter(md_nested_only_name)
        self.assertNotIn("name", meta_n)

        # R3 P2 #6: list-typed metadata.summary must NOT silently fall back to top-level summary
        md_no_fallback = (
            "---\n"
            "name: strict-precedence\n"
            "summary: top-level-fallback-must-not-leak\n"
            "metadata:\n"
            "  summary:\n"
            "    - invalid\n"
            "    - list\n"
            "---\n"
            "# Body\n"
        )
        meta_nf, _, _ = _parse_frontmatter(md_no_fallback)
        self.assertEqual(meta_nf, {"name": "strict-precedence"})
        self.assertNotIn("summary", meta_nf)
