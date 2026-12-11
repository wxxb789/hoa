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


def _make_skill(root: Path, rel_dir: str, body: str, ref_body: str | None = None) -> None:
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

    def test_real_repo_curated_skills_pass(self) -> None:
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("skill hygiene clean:", proc.stdout)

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

            proc = self.run_cli("--root", str(root), "--max-lines", "180", "--max-bytes", "12288", "--json")
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            rules = {f["rule"] for f in payload["findings"]}
            self.assertIn("skill-md-line-budget", rules)
            self.assertIn("skill-md-byte-budget", rules)


if __name__ == "__main__":
    unittest.main()
