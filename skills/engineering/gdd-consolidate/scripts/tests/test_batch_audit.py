"""Unit tests for skills/engineering/gdd-consolidate/scripts/batch_audit.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "batch_audit.py"
sys.path.insert(0, str(SCRIPT.parent))

import batch_audit  # noqa: E402

gdd_process = batch_audit._load_gdd_process()


def _git(repo: Path, *args: str) -> str:
    proc = gdd_process.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "Test User")


def _commit_file(repo: Path, rel: str, content: str, msg: str) -> str:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


class BatchAuditTests(unittest.TestCase):
    def test_audit_detects_loc_hotspots_churn_debt_links_and_core_design_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _commit_file(
                repo,
                "docs/core-design.md",
                "# Core Design\n\nSee [existing](../README.md) and [broken](../missing/file.md).\n",
                "init core design",
            )
            base_sha = _commit_file(repo, "README.md", "# Demo\n", "init readme")

            # Add a file exceeding LOC threshold (>20 in this test) and a hotspot (>12).
            _commit_file(repo, "src/core/big.py", "\n".join(f"x_{i} = {i}" for i in range(25)) + "\n", "add big")
            _commit_file(repo, "src/core/hot.py", "\n".join(f"y_{i} = {i}" for i in range(15)) + "\n", "add hot")

            # Touch src/core/churn.py across 3 separate commits and add TODO + FIXME markers.
            _commit_file(repo, "src/core/churn.py", "def a():\n    return 1\n", "churn 1")
            _commit_file(repo, "src/core/churn.py", "def a():\n    # TODO: simplify later\n    return 2\n", "churn 2")
            _commit_file(repo, "src/core/churn.py", "def a():\n    # TODO: simplify later\n    # FIXME: handle edge\n    return 3\n", "churn 3")

            # Add a brand new top-level module area while leaving docs/core-design.md untouched.
            _commit_file(repo, "src/payments/engine.py", "def pay():\n    return True\n", "add payments")

            report = batch_audit.audit_batch(
                repo, base_sha, loc_threshold=20, hotspot_threshold=12,
            )
            self.assertEqual(report["schema"], "gdd-consolidate-batch-audit:v1")
            self.assertEqual(report["commit_count"], 6)
            self.assertEqual([r["path"] for r in report["loc_violations"]], ["src/core/big.py"])
            self.assertEqual([r["path"] for r in report["hotspots"]], ["src/core/hot.py"])
            self.assertEqual(report["churn_clusters"], [{"path": "src/core/churn.py", "commits": 3}])

            markers = {(m["path"], m["marker"]) for m in report["added_debt_markers"]}
            self.assertIn(("src/core/churn.py", "TODO"), markers)
            self.assertIn(("src/core/churn.py", "FIXME"), markers)

            broken = report["docs"]["broken_links"]
            self.assertEqual(len(broken), 1)
            self.assertEqual(broken[0]["file"], "docs/core-design.md")
            self.assertEqual(broken[0]["target"], "../missing/file.md")
            self.assertIn("src/payments", report["docs"]["new_module_areas"])
            self.assertIsNotNone(report["docs"]["untouched_core_design_hint"])

            # Verify CLI --json and --since 2d work cleanly.
            proc = gdd_process.run(
                [sys.executable, str(SCRIPT), "--repo", str(repo), "--since", "2d",
                 "--loc-threshold", "20", "--hotspot-threshold", "12", "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["schema"], "gdd-consolidate-batch-audit:v1")
            self.assertGreaterEqual(parsed["commit_count"], 6)

            # Verify Markdown dossier output renders cleanly.
            md_proc = gdd_process.run(
                [sys.executable, str(SCRIPT), "--repo", str(repo), "--since", base_sha,
                 "--loc-threshold", "20", "--hotspot-threshold", "12"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(md_proc.returncode, 0, md_proc.stderr)
            self.assertIn("# GDD Batch Consolidation Audit", md_proc.stdout)
            self.assertIn("src/core/big.py", md_proc.stdout)

    def test_invalid_since_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _commit_file(repo, "README.md", "# Demo\n", "init")
            proc = gdd_process.run(
                [sys.executable, str(SCRIPT), "--repo", str(repo), "--since", "no-such-rev-xyz"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("could not be resolved", proc.stderr)


if __name__ == "__main__":
    unittest.main()
