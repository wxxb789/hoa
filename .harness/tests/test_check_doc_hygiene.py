"""Unit tests for .harness/checks/check_doc_hygiene.py (must-fail and must-pass fixtures)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
ROOT = HARNESS_DIR.parent
SCRIPT = HARNESS_DIR / "checks" / "check_doc_hygiene.py"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class CheckDocHygieneTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
            creationflags=NO_WINDOW,
        )

    def _make_clean_repo(self, root: Path) -> None:
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "guide.md").write_text("# Guide\n\nSee [home](../README.md).\n", encoding="utf-8")
        (root / "README.md").write_text("# Demo\n\nRead [guide](docs/guide.md#guide).\n", encoding="utf-8")
        (root / "AGENTS.md").write_text(
            "# Agents\n\nFollow [the guide](docs/guide.md) and https://example.com.\n",
            encoding="utf-8",
        )

    def test_must_pass_clean_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["findings"], [])
            self.assertEqual(len(data["agent_stats"]), 1)
            self.assertEqual(data["agent_stats"][0]["path"], "AGENTS.md")

    def test_must_pass_symlinked_claude_md_deduplicated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            try:
                (root / "CLAUDE.md").symlink_to(root / "AGENTS.md")
            except OSError:
                self.skipTest("symlinks require elevated privileges in this environment")
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(len(data["agent_stats"]), 1)

    def test_must_pass_fenced_code_and_external_urls_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "examples.md").write_text(
                "\n".join(
                    [
                        "# Examples",
                        "",
                        "External [site](https://example.org/missing), [mail](mailto:dev@example.com), [top](#examples).",
                        "Inline code `[not a link](docs/does-not-exist.md)` is skipped.",
                        "",
                        "```markdown",
                        "[broken inside fence](docs/never-existed.md)",
                        "```",
                        "",
                        "~~~markdown",
                        "[broken inside tilde fence](docs/also-missing.md)",
                        "~~~",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["findings"], [])

    def test_must_pass_balanced_and_escaped_parentheses_in_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "guide(v2).md").write_text("# Guide v2\n", encoding="utf-8")
            (root / "README.md").write_text(
                "\n".join(
                    [
                        "# Demo",
                        "Balanced: [v2](docs/guide(v2).md).",
                        r"Escaped: [v2 esc](docs/guide\(v2\).md).",
                        "Angle: [v2 angle](<docs/guide(v2).md>).",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["findings"], [])

    def test_must_fail_oversized_agents_md_lines_and_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "AGENTS.md").write_text(
                "\n".join(f"rule {i}: " + ("x" * 90) for i in range(200)) + "\n",
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertFalse(data["ok"])
            kinds = {f["kind"] for f in data["findings"]}
            self.assertIn("agent-line-budget", kinds)
            self.assertIn("agent-byte-budget", kinds)
            for finding in data["findings"]:
                self.assertEqual(finding["file"], "AGENTS.md")
                self.assertIn("docs/<topic>.md", finding["fix"])

    def test_must_fail_broken_relative_link_and_anchor_stripped_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "guide.md").write_text(
                "\n".join(
                    [
                        "# Guide",
                        "",
                        "Broken [plain](missing.md).",
                        "Broken [anchored](no-such-doc.md#section-2).",
                        "Escaping [outside](../../outside-repo.md).",
                        "Valid [local](/docs/guide.md?view=full#section) and [bare](#section).",
                        "External [remote](//example.com/docs/missing.md) and [mailto](mailto:team@example.com).",
                        "Invalid [encoding](%FF.md) and [drive](%43%3A/elsewhere.md).",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertFalse(data["ok"])
            targets = {f["target"] for f in data["findings"]}
            self.assertEqual(targets, {
                "missing.md", "no-such-doc.md#section-2", "../../outside-repo.md", "%FF.md", "%43%3A/elsewhere.md",
            })
            lines = {f["target"]: f["line"] for f in data["findings"]}
            self.assertEqual(lines["missing.md"], 3)
            self.assertEqual(lines["no-such-doc.md#section-2"], 4)
            self.assertEqual(lines["../../outside-repo.md"], 5)

    def test_must_fail_broken_code_citation_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "scripts").mkdir()
            (root / "scripts" / "real.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "docs" / "guide.md").write_text(
                "Valid `scripts/real.py`, broken `scripts/ghost.py`.\n",
                encoding="utf-8",
            )
            # Disabled by default
            off = self.run_cli("--repo", str(root))
            self.assertEqual(off.returncode, 0, off.stderr + off.stdout)
            # Enabled via flag
            on = self.run_cli("--repo", str(root), "--check-code-citations", "--json")
            self.assertEqual(on.returncode, 1)
            data = json.loads(on.stdout)
            self.assertEqual(len(data["findings"]), 1)
            self.assertEqual(data["findings"][0]["kind"], "broken-code-citation")
            self.assertEqual(data["findings"][0]["target"], "scripts/ghost.py")

    def test_uri_path_segments_and_explicit_authorities_do_not_change_target_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "guide #v2.md").write_text("# Guide v2\n", encoding="utf-8")
            (root / "README.md").write_text(
                "[encoded name](docs/guide%20%23v2.md?x=y#topic)\n"
                "[encoded slash](docs%2Fguide.md) and [encoded backslash](docs%5Cguide.md)\n"
                "[encoded root](docs/%2F/README.md) and [double root](missing/%2F%2F/README.md)\n"
                "[empty authority](///docs/guide.md) and [bare authority](//)\n"
                "[remote](//example.com/docs/guide.md) and [here](#topic)\n",
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            found = json.loads(proc.stdout)["findings"]
            self.assertEqual({(item["kind"], item["target"]) for item in found}, {
                ("broken-link", "docs%2Fguide.md"),
                ("broken-link", "docs%5Cguide.md"),
                ("broken-link", "docs/%2F/README.md"),
                ("broken-link", "missing/%2F%2F/README.md"),
                ("broken-link", "///docs/guide.md"),
                ("broken-link", "//"),
            })

    def test_literal_tabs_cannot_change_markdown_uri_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "has space.md").touch()
            (root / "docs" / "literal%2F.md").touch()
            (root / "README.md").write_text(
                "[nonexistent path](</\t/NOT-HERE.md>)\n"
                "[not the root README](</\t//README.md>)\n"
                "[root](/README.md) and [space](<docs/has space.md>)\n"
                "[existing escapes](docs/has%20space.md) and [literal percent](docs/literal%252F.md)\n"
                "[external scheme](https://example.com/missing.md) and [external host](//example.com/missing.md)\n",
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 1, proc.stderr + proc.stdout)
            found = json.loads(proc.stdout)["findings"]
            self.assertEqual(
                [(item["kind"], item["line"], item["target"]) for item in found],
                [
                    ("broken-link", 1, "/\t/NOT-HERE.md"),
                    ("broken-link", 2, "/\t//README.md"),
                ],
            )

    def test_code_citation_preserves_leading_dot_and_rejects_escaping_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / ".harness").mkdir()
            (root / ".harness" / "check.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "docs" / "guide.md").write_text(
                "Dotdir `.harness/check.py`, dot-slash `./.harness/check.py`, escape `../../outside.py`.\n",
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--check-code-citations", "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            got = [(f["kind"], f["target"]) for f in data["findings"]]
            self.assertEqual(got, [("broken-code-citation", "../../outside.py")])

    def test_allow_gitignored_emits_visible_notice_instead_of_silent_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            init = subprocess.run(
                ["git", "init", "-q"],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
                creationflags=NO_WINDOW,
            )
            if init.returncode != 0:
                self.skipTest("git init unavailable")
            (root / ".gitignore").write_text("docs/generated.md\n", encoding="utf-8")
            (root / "README.md").write_text("See [gen](docs/generated.md).\n", encoding="utf-8")

            strict = self.run_cli("--repo", str(root))
            self.assertEqual(strict.returncode, 1)

            allowed = self.run_cli("--repo", str(root), "--allow-gitignored", "--json")
            self.assertEqual(allowed.returncode, 0, allowed.stderr + allowed.stdout)
            data = json.loads(allowed.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(len(data["notices"]), 1)
            self.assertEqual(data["notices"][0]["kind"], "gitignored-target")
            self.assertEqual(data["notices"][0]["target"], "docs/generated.md")

    def test_allow_gitignored_reports_failed_git_as_setup_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("See [gen](generated.md).\n", encoding="utf-8")
            (root / ".git").write_text("invalid gitfile with private marker\n", encoding="utf-8")
            result = self.run_cli("--repo", str(root), "--allow-gitignored", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("git check-ignore failed", result.stderr)
        self.assertNotIn("private marker", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_repo_config_file_and_cli_override_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "AGENTS.md").write_text("line\n" * 10, encoding="utf-8")
            (root / ".doc-hygiene.json").write_text(
                json.dumps({"max_agent_lines": 5}),
                encoding="utf-8",
            )
            # Config cap triggers failure
            fail = self.run_cli("--repo", str(root))
            self.assertEqual(fail.returncode, 1)
            # CLI flag overrides config cap
            ok = self.run_cli("--repo", str(root), "--max-agent-lines", "20")
            self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)

    def test_nested_fences_and_odd_backtick_runs_parsed_via_commonmark(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "edge.md").write_text(
                "\n".join(
                    [
                        "# Edge Cases",
                        "",
                        "````markdown",
                        "```",
                        "[still inside outer 4-backtick fence](docs/missing-nested.md)",
                        "```",
                        "````",
                        "",
                        "Odd backtick run ``contains ` [not-a-link](docs/missing-inline.md) `` then [real](guide.md).",
                        "Unmatched ```triple ticks with [real broken](docs/truly-missing.md).",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            targets = [(f["target"], f["line"]) for f in data["findings"]]
            self.assertEqual(targets, [("docs/truly-missing.md", 10)])

    def test_indented_code_block_and_multiline_code_span_line_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "multiline.md").write_text(
                "\n".join(
                    [
                        "# Multiline",
                        "",
                        "    [indented code block](docs/missing-indented.md)",
                        "",
                        "Span `scripts/missing_one.py` and",
                        "`multi",
                        "line` then [broken after](docs/missing-after.md).",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--check-code-citations", "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            got = {(f["kind"], f["target"], f["line"]) for f in data["findings"]}
            self.assertEqual(
                got,
                {
                    ("broken-code-citation", "scripts/missing_one.py", 5),
                    ("broken-link", "docs/missing-after.md", 7),
                },
            )

    def test_unused_duplicate_refs_multiline_title_lines_and_percent_encoded_literal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "refs.md").write_text(
                "\n".join(
                    [
                        "# Refs and Line Accuracy",
                        "",
                        '![alt](guide.md',
                        '"multiline',
                        'title") [after-img](missing-after-img.md)',
                        "",
                        "<span",
                        '  data-k="v">hi</span> [after-html](missing-after-html.md)',
                        "",
                        "Encoded literal [star](docs/%2A.md) and broken [ph](docs/<topic>.md).",
                        "",
                        "[used][r1]",
                        "",
                        "[r1]: guide.md",
                        "[r2]: unused-missing.md",
                        "[r1]: dup-missing.md",
                        "",
                        "```markdown",
                        "A template [example](docs/<child>.md).",
                        "```",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            got = {(f["target"], f["line"]) for f in data["findings"]}
            self.assertEqual(
                got,
                {
                    ("missing-after-img.md", 5),
                    ("missing-after-html.md", 8),
                    ("docs/%2A.md", 10),
                    ("docs/<topic>.md", 10),
                    ("unused-missing.md", 15),
                    ("dup-missing.md", 16),
                },
            )

    def test_images_nested_images_autolinks_and_links_inside_image_text_are_citations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_clean_repo(root)
            (root / "docs" / "images.md").write_text(
                "\n".join(
                    [
                        "# Images",
                        "",
                        "![outer ![inner](missing-inner.png)](missing-outer.png)",
                        "![alt [inside](missing-inside.md) text](guide.md)",
                        "<https://example.com/kept-external> and [ok](guide.md)",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            proc = self.run_cli("--repo", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            got = {(f["target"], f["line"]) for f in data["findings"]}
            self.assertEqual(
                got,
                {
                    ("missing-inner.png", 3),
                    ("missing-outer.png", 3),
                    ("missing-inside.md", 4),
                },
            )


if __name__ == "__main__":
    unittest.main()
