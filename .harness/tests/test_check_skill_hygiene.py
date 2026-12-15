"""Unit tests for .harness/checks/check_skill_hygiene.py."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
ROOT = HARNESS_DIR.parent
SCRIPT = HARNESS_DIR / "checks" / "check_skill_hygiene.py"


def _make_skill(
    root: Path, rel_dir: str, body: str, ref_body: str | None = None
) -> None:
    d = root / rel_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(body, encoding="utf-8")
    if ref_body is not None:
        (d / "references").mkdir(exist_ok=True)
        (d / "references" / "guide.md").write_text(ref_body, encoding="utf-8")


class CheckSkillHygieneTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_real_repo_curated_skills_pass_and_report_visible_frontmatter_budget(
        self,
    ) -> None:
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("skill hygiene clean:", proc.stdout)
        self.assertIn("visible frontmatter:", proc.stdout)
        self.assertIn("/12000 bytes", proc.stdout)

        proc_json = self.run_cli("--json")
        self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
        payload = json.loads(proc_json.stdout)
        self.assertTrue(payload["ok"])
        self.assertGreater(payload["visible_skills_count"], 0)
        self.assertGreater(payload["visible_frontmatter_bytes"], 0)
        self.assertLessEqual(payload["visible_frontmatter_bytes"], 12000)
        self.assertEqual(payload["max_visible_frontmatter_bytes"], 12000)

    def test_must_fail_on_hardcoded_forbidden_path_in_skill_or_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_skill(
                root,
                "skills/engineering/bad-skill",
                "---\nname: bad-skill\n---\nWrite outputs to ./.tmp-artifacts/out/.\n",
                ref_body="Also do not put worktrees in .claude/worktrees/foo.\n",
            )
            proc = self.run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            rules = {f["rule"] for f in payload["findings"]}
            self.assertIn("repo-internal-tmp-artifacts", rules)
            self.assertIn("repo-internal-claude-worktrees", rules)

    def test_must_fail_on_line_and_byte_budget_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bloated = "---\nname: bloated\n---\n" + ("x" * 100 + "\n") * 200
            _make_skill(root, "skills/engineering/bloated", bloated)

            proc = self.run_cli(
                "--root",
                str(root),
                "--max-lines",
                "180",
                "--max-bytes",
                "12288",
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            rules = {f["rule"] for f in payload["findings"]}
            self.assertIn("skill-md-line-budget", rules)
            self.assertIn("skill-md-byte-budget", rules)

    def test_visible_frontmatter_byte_ratchet_excludes_hidden_and_hermes_skills(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_skill(
                root,
                "skills/engineering/vis-a",
                "---\nname: vis-a\ndescription: " + ("a" * 60) + "\n---\nBody\n",
            )
            _make_skill(
                root,
                "skills/engineering/vis-b",
                "---\nname: vis-b\ndescription: " + ("b" * 60) + "\n---\nBody\n",
            )
            _make_skill(
                root,
                "skills/productivity/hidden-c",
                "---\nname: hidden-c\ndescription: "
                + ("c" * 500)
                + "\ndisable-model-invocation: true\n---\nBody\n",
            )
            _make_skill(
                root,
                "hermes-skills/hermes-d",
                "---\nname: hermes-d\ndescription: " + ("d" * 500) + "\n---\nBody\n",
            )
            # Only vis-a (5+60) + vis-b (5+60) = 130 bytes count toward the visible Turn-1 budget.
            ok_proc = self.run_cli(
                "--root", str(root), "--max-visible-frontmatter-bytes", "130", "--json"
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr + ok_proc.stdout)
            ok_payload = json.loads(ok_proc.stdout)
            self.assertEqual(ok_payload["visible_skills_count"], 2)
            self.assertEqual(ok_payload["visible_frontmatter_bytes"], 130)

            fail_proc = self.run_cli(
                "--root", str(root), "--max-visible-frontmatter-bytes", "129", "--json"
            )
            self.assertEqual(fail_proc.returncode, 1)
            fail_payload = json.loads(fail_proc.stdout)
            rules = {f["rule"] for f in fail_payload["findings"]}
            self.assertIn("visible-skills-frontmatter-budget", rules)
            detail = fail_payload["findings"][0]["detail"]
            self.assertIn("130 bytes", detail)
            self.assertIn("cap: 129", detail)


if __name__ == "__main__":
    unittest.main()
