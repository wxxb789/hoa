"""Unit tests for skills/repo-engineering/gdd-consolidate/scripts/batch_audit.py."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "batch_audit.py"
sys.path.insert(0, str(SCRIPT.parent))

import batch_audit  # noqa: E402

gdd_process = batch_audit.gdd_process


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


def _commit_index_files(repo: Path, files: dict[str, str]) -> None:
    """Commit `files` through the index alone, so that names NTFS cannot hold work on Windows too."""
    for rel, content in files.items():
        (repo / "blob").write_text(content, encoding="utf-8", newline="\n")
        blob = _git(repo, "hash-object", "-w", "blob")
        _git(repo, "-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}")
    _git(repo, "-c", "core.protectNTFS=false", "commit", "-m", "add files")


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

    def test_a_standalone_copy_runs_without_a_gdd_sibling_and_leaves_no_bytecode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "skills" / "gdd-consolidate" / "scripts"
            shutil.copytree(SCRIPT.parent, scripts, ignore=shutil.ignore_patterns("tests", "__pycache__"))
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_repo(repo)
            base_sha = _commit_file(repo, "README.md", "# Demo\n", "init")
            # Either variable would keep bytecode out of the copy whatever the script does.
            env = {
                k: v for k, v in os.environ.items() if k not in ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX")
            }
            env["PYTHONSAFEPATH"] = "1"  # the script's own folder is not on sys.path

            proc = gdd_process.run(
                [sys.executable, str(scripts / SCRIPT.name), "--repo", str(repo), "--since", base_sha, "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["schema"], "gdd-consolidate-batch-audit:v1")
            self.assertEqual(list(scripts.rglob("__pycache__")), [])

    def test_debt_markers_keep_their_path_and_line(self) -> None:
        # path -> (content, expected (line, marker) pairs)
        cases: dict[str, tuple[str, list[tuple[int, str]]]] = {
            # Added lines that start with `++` read `+++...` in the patch, like a file header.
            "plus.js": (
                "a;\n++ i; // TODO\n++j; // HACK\n// FIXME\n",
                [(2, "TODO"), (3, "HACK"), (4, "FIXME")],
            ),
            # Git ends this name with a tab in the patch.
            "a b.py": ("# TODO\n", [(1, "TODO")]),
            # Git C-quotes these names in the patch.
            'say"hi".py': ("# TODO\n", [(1, "TODO")]),
            'two "\u6d4b".py': ("\n# FIXME\n", [(2, "FIXME")]),
            "unit\x01\ttab.py": ("# HACK\n", [(1, "HACK")]),
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            base_sha = _commit_file(repo, "README.md", "# Demo\n", "init")
            _commit_index_files(repo, {rel: content for rel, (content, _) in cases.items()})

            found: dict[str, list[tuple[int, str]]] = {}
            for row in batch_audit.audit_batch(repo, base_sha)["added_debt_markers"]:
                found.setdefault(row["path"], []).append((row["line"], row["marker"]))
            self.assertEqual(found, {rel: expected for rel, (_, expected) in cases.items()})

    def test_a_merge_touches_what_it_brought_in_and_adds_churn_only_for_its_own_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}):
                _commit_file(repo, "README.md", "# Demo\n", "init")
                _git(repo, "branch", "side")
                base_sha = _commit_file(repo, "old.py", "o = 1\n", "before the batch")
                _git(repo, "checkout", "side")
                _commit_file(repo, "side.py", "a = 1\n", "side 1")
                _commit_file(repo, "side.py", "a = 2\n", "side 2")
                _git(repo, "merge", "--no-ff", "-m", "main into side", "main")  # brings old.py
                _git(repo, "checkout", "main")
                _commit_file(repo, "main.py", "b = 1\n", "main")
            _git(repo, "merge", "--no-ff", "--no-commit", "side")
            _commit_file(repo, "merge_only.py", "c = 1\n", "merge")
            _commit_file(repo, "merge_only.py", "c = 2\n", "after 1")
            _commit_file(repo, "merge_only.py", "c = 3\n", "after 2")

            # side.py, main.py and merge_only.py; the 2d window starts at the merge, so it has no main.py.
            for since, touched in ((base_sha, 3), ("2d", 2)):
                with self.subTest(since=since):
                    report = batch_audit.audit_batch(repo, since)
                    self.assertEqual(report["touched_file_count"], touched)
                    # side.py stays at its two commits; the merge's own file counts the merge.
                    self.assertEqual(report["churn_clusters"], [{"path": "merge_only.py", "commits": 3}])

    def test_only_areas_absent_at_the_base_are_new_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _commit_file(repo, "src/engine/__init__.py", "", "add engine")
            base_sha = _commit_file(repo, "tools/run.py", "x = 1\n", "add tools")
            for rel in ("src/engine/helper.py", "tools/extra.py", "src/payments/pay.py", "scripts/go.py"):
                _commit_file(repo, rel, "y = 1\n", f"add {rel}")
            _commit_index_files(repo, {'src/say"hi"/go.py': "y = 1\n"})  # git C-quotes this name

            report = batch_audit.audit_batch(repo, base_sha)
            self.assertEqual(report["docs"]["new_module_areas"], ["scripts", "src/payments", 'src/say"hi"'])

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

            # P3-1: Leading '-' flag and non-commit blob object must fail cleanly with ValueError / exit 2.
            for bad_since in ("--all", "HEAD:README.md"):
                bad_proc = gdd_process.run(
                    [sys.executable, str(SCRIPT), "--repo", str(repo), "--since", bad_since],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(bad_proc.returncode, 2, bad_since)

    def test_non_ascii_paths_and_balanced_paren_links_and_utf8_bom(self):
        # P2-1 + P2-2 + P1-3 (utf-8-sig): non-ASCII filenames, balanced parens in links, BOM docs.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            _commit_file(repo, "docs/design(v2).md", "# Design v2\n", "init design")
            # Write docs/core-design.md with a UTF-8 BOM and a link containing balanced parentheses.
            cd = repo / "docs" / "core-design.md"
            cd.parent.mkdir(parents=True, exist_ok=True)
            cd.write_bytes(
                "\ufeff# Core Design\n\nSee [spec](design(v2).md) and [missing](missing(v2).md).\n".encode("utf-8")
            )
            _git(repo, "add", "docs/core-design.md")
            _git(repo, "commit", "-m", "add bom core design")
            base_sha = _git(repo, "rev-parse", "HEAD")

            # Commit a non-ASCII path with >10 lines and a TODO marker.
            unicode_body = "# TODO: check unicode\n" + "\n".join(f"v_{i} = {i}" for i in range(15)) + "\n"
            _commit_file(repo, "src/测试.py", unicode_body, "add unicode source")

            report = batch_audit.audit_batch(repo, base_sha, loc_threshold=10, hotspot_threshold=5)
            self.assertEqual(
                report["loc_violations"],
                [{"path": "src/测试.py", "loc": 16, "touched_in_batch": True}],
            )
            self.assertTrue(
                any(m["path"] == "src/测试.py" and m["marker"] == "TODO" for m in report["added_debt_markers"]),
                report["added_debt_markers"],
            )
            # Balanced-paren existing link resolves cleanly; only missing(v2).md is broken.
            broken = report["docs"]["broken_links"]
            self.assertEqual(len(broken), 1, broken)
            self.assertEqual(broken[0]["target"], "missing(v2).md")

    def test_symlink_escape_outside_repo_is_ignored(self):
        # P1-3: committed symlinks pointing outside the repository must NOT be read or followed.
        with tempfile.TemporaryDirectory() as outer_tmp:
            outer = Path(outer_tmp)
            secret_code = outer / "secret.py"
            secret_code.write_text("\n".join(f"secret_{i} = {i}" for i in range(30)) + "\n", encoding="utf-8")
            secret_doc = outer / "outside-doc.md"
            secret_doc.write_text("# Outside\n\nSee [leak](nonexistent-secret-link.md).\n", encoding="utf-8")

            repo = outer / "repo"
            repo.mkdir()
            _init_repo(repo)
            base_sha = _commit_file(repo, "README.md", "# Demo\n", "init")

            try:
                os.symlink(secret_code, repo / "link.py")
                (repo / "docs").mkdir(exist_ok=True)
                os.symlink(secret_doc, repo / "docs" / "core-design.md")
            except OSError:
                self.skipTest("symlinks require privileges on this platform")

            _git(repo, "add", "link.py", "docs/core-design.md")
            _git(repo, "commit", "-m", "add escaping symlinks")

            report = batch_audit.audit_batch(repo, base_sha, loc_threshold=10, hotspot_threshold=5)
            self.assertEqual(report["loc_violations"], [])
            self.assertEqual(report["hotspots"], [])
            self.assertEqual(report["docs"]["checked_docs"], [])
            self.assertEqual(report["docs"]["broken_links"], [])
            self.assertFalse(report["docs"]["core_design_present"])


if __name__ == "__main__":
    unittest.main()
