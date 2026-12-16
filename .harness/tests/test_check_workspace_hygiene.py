"""Unit tests for .harness/shared/check_workspace_hygiene.py."""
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
SCRIPT = HARNESS_DIR / "shared" / "check_workspace_hygiene.py"


class CheckWorkspaceHygieneTests(unittest.TestCase):
    def run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("HOA_", "XDG_"))
        }
        if env:
            clean_env.update(env)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=clean_env,
            check=False,
        )

    def test_clean_repo_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "clean-repo"
            repo.mkdir()
            proc = self.run_cli("--repo", str(repo), "--check-parent", "--config-root", str(root / "cfg"))
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    def test_must_fail_on_forbidden_repo_dirs_and_suggest_legal_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "demo"
            (repo / ".tmp-artifacts").mkdir(parents=True)
            (repo / ".claude" / "worktrees").mkdir(parents=True)
            (repo / ".scratch").mkdir(parents=True)
            cache = root / "cache"

            proc = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "fix-99",
                "--config-root",
                str(root / "cfg"),
                "--json",
                env={"XDG_CACHE_HOME": str(cache)},
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            self.assertFalse(data["ok"])
            by_cat = {v["replacement_category"]: v for v in data["violations"]}
            self.assertIn("artifacts", by_cat)
            self.assertIn("worktree", by_cat)
            self.assertIn("scratch", by_cat)
            self.assertEqual(
                Path(by_cat["artifacts"]["replacement_path"]),
                cache / "hoa" / "scratch" / "demo" / "fix-99" / "artifacts",
            )
            self.assertEqual(
                Path(by_cat["worktree"]["replacement_path"]),
                root / ".wt" / "demo" / "fix-99",
            )

    def test_allowlist_file_and_flag_exempt_justified_fixtures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "demo"
            (repo / "tmp").mkdir(parents=True)
            (repo / ".context").mkdir(parents=True)
            (repo / ".hoa").mkdir(parents=True)
            (repo / ".hoa" / "hygiene-allow").write_text("# benchmark fixture\ntmp\n", encoding="utf-8")

            # .context still fails
            fail = self.run_cli("--repo", str(repo), "--config-root", str(root / "cfg"))
            self.assertEqual(fail.returncode, 1)
            self.assertIn(".context", fail.stderr)
            self.assertNotIn("'tmp'", fail.stderr)

            # Adding --allow .context makes it pass
            ok = self.run_cli("--repo", str(repo), "--allow", ".context", "--config-root", str(root / "cfg"))
            self.assertEqual(ok.returncode, 0, ok.stderr)

            # Legacy root .hoa-hygiene-allow is NOT honored (clean cutover)
            (repo / ".hoa" / "hygiene-allow").unlink()
            (repo / ".hoa-hygiene-allow").write_text("tmp\n.context\n", encoding="utf-8")
            legacy_ignored = self.run_cli("--repo", str(repo), "--config-root", str(root / "cfg"))
            self.assertEqual(legacy_ignored.returncode, 1)
            self.assertIn("'tmp'", legacy_ignored.stderr)

    def test_check_parent_flags_sibling_clutter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "demo"
            repo.mkdir()
            (root / "wt-feature").mkdir()
            (root / "scratch-notes").mkdir()

            # Without --check-parent, repo alone is clean
            ok = self.run_cli("--repo", str(repo), "--config-root", str(root / "cfg"))
            self.assertEqual(ok.returncode, 0, ok.stderr)

            # With --check-parent, sibling clutter fails with exact replacements
            fail = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "task-7",
                "--check-parent",
                "--config-root",
                str(root / "cfg"),
                "--json",
            )
            self.assertEqual(fail.returncode, 1)
            data = json.loads(fail.stdout)
            kinds = {v["kind"] for v in data["violations"]}
            self.assertEqual(kinds, {"parent-sibling-clutter"})
            self.assertEqual(len(data["violations"]), 2)

    def test_check_parent_exempts_configured_workspace_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "demo"
            repo.mkdir()
            configured_wt = root / "wt-task"
            configured_wt.mkdir()
            other_clutter = root / "wt-stray"
            other_clutter.mkdir()

            proc = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "task",
                "--check-parent",
                "--config-root",
                str(root / "cfg"),
                "--json",
                env={"HOA_WORKTREE_ROOT": "{repo_parent}/wt-{slug}"},
            )
            self.assertEqual(proc.returncode, 1)
            data = json.loads(proc.stdout)
            offenders = {Path(v["offending_path"]).name for v in data["violations"]}
            self.assertEqual(offenders, {"wt-stray"})

            # Removing the stray dir leaves only the configured legal destination -> clean.
            other_clutter.rmdir()
            ok = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "task",
                "--check-parent",
                "--config-root",
                str(root / "cfg"),
                env={"HOA_WORKTREE_ROOT": "{repo_parent}/wt-{slug}"},
            )
            self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)


if __name__ == "__main__":
    unittest.main()
