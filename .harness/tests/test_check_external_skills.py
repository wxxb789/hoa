"""Unit tests for .harness/checks/check_external_skills.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
ROOT = HARNESS_DIR.parent
SCRIPT = HARNESS_DIR / "checks" / "check_external_skills.py"


def _write_manifest(directory: Path, content: str) -> Path:
    path = directory / "external-skills.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def _make_skill(root: Path, submodule: str, skill_root: str, name: str) -> None:
    skill_md = root / submodule / skill_root / name / "SKILL.md"
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(f"---\nname: {Path(name).name}\n---\n", encoding="utf-8")


VALID_MANIFEST = """\
schema_version: 1
sources:
  alpha:
    repo: example/alpha
    branch: main
    submodule: ref/alpha
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: "Used in Semi-Auto mode."
    exclude:
      drop-one: "Redundant."
"""


class CheckExternalSkillsTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_real_repo_manifest_passes(self) -> None:
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("pstack=47in/13ex", proc.stdout)
        self.assertIn("compound-engineering-plugin=7in/32ex", proc.stdout)
        self.assertIn("mattpocock-skills=7in/33ex", proc.stdout)
        self.assertIn("noodle=0in/29ex", proc.stdout)

    def test_render_install_is_deterministic_and_supports_agent(self) -> None:
        a = self.run_cli("render-install", "--agent", "codex")
        b = self.run_cli("render-install", "--agent", "codex")
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(a.stdout, b.stdout)
        self.assertIn("-a codex", a.stdout)
        self.assertIn("EveryInc/compound-engineering-plugin", a.stdout)
        self.assertIn("mattpocock/skills", a.stdout)
        self.assertIn("backnotprop/pstack", a.stdout)
        self.assertNotIn("poteto/noodle", a.stdout)

    def test_must_fail_on_overlap_between_include_and_exclude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 1
sources:
  alpha:
    repo: example/alpha
    branch: main
    submodule: ref/alpha
    skill_root: skills
    install_source: example/alpha
    include:
      dup-skill: "Included."
    exclude:
      dup-skill: "Excluded."
""",
            )
            proc = self.run_cli("--manifest", str(manifest))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("both include and exclude", proc.stderr)
            self.assertIn("dup-skill", proc.stderr)

    def test_must_fail_on_missing_reason_and_invalid_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 99
sources:
  alpha:
    repo: example/alpha
    branch: main
    submodule: ref/alpha
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: ""
    exclude: {}
""",
            )
            proc = self.run_cli("--manifest", str(manifest))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("schema_version must be 1", proc.stderr)
            self.assertIn("non-empty reason", proc.stderr)

    def test_must_fail_on_duplicate_yaml_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 1
sources:
  alpha:
    repo: example/alpha
    branch: main
    submodule: ref/alpha
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: "First."
      keep-one: "Second."
    exclude: {}
""",
            )
            proc = self.run_cli("--manifest", str(manifest))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("duplicate YAML key", proc.stderr)

    def test_upstream_diff_detects_new_and_stale_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(root, VALID_MANIFEST)
            # keep-one exists, drop-one is deleted (stale), brand-new is unclassified (new)
            _make_skill(root, "ref/alpha", "skills", "keep-one")
            _make_skill(root, "ref/alpha", "skills", "brand-new")

            proc = self.run_cli("--manifest", str(manifest), "--root", str(root), "--check-upstream", "--json")
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["drift"]["alpha"]["new"], ["brand-new"])
            self.assertEqual(payload["drift"]["alpha"]["stale"], ["drop-one"])

    def test_upstream_diff_passes_when_exact_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(root, VALID_MANIFEST)
            _make_skill(root, "ref/alpha", "skills", "keep-one")
            _make_skill(root, "ref/alpha", "skills", "drop-one")

            proc = self.run_cli("--manifest", str(manifest), "--root", str(root), "--check-upstream")
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    def test_uninitialized_submodule_skips_unless_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(root, VALID_MANIFEST)
            (root / "ref" / "alpha").mkdir(parents=True)

            ok = self.run_cli("--manifest", str(manifest), "--root", str(root), "--check-upstream")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("skipped uninitialized submodules: alpha", ok.stdout)

            fail = self.run_cli(
                "--manifest",
                str(manifest),
                "--root",
                str(root),
                "--check-upstream",
                "--require-checked-out",
            )
            self.assertEqual(fail.returncode, 1)
            self.assertIn("is not checked out", fail.stderr)

    def test_upstream_check_flags_broken_sibling_closure_on_included_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 1
sources:
  alpha:
    repo: example/alpha
    branch: main
    submodule: ref/alpha
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: "Used in Semi-Auto mode."
      keep-two: "Valid sibling."
    exclude:
      drop-one: "Redundant."
""",
            )
            _make_skill(root, "ref/alpha", "skills", "keep-one")
            _make_skill(root, "ref/alpha", "skills", "keep-two")
            _make_skill(root, "ref/alpha", "skills", "drop-one")
            (root / "ref/alpha/skills/keep-one/SKILL.md").write_text(
                "---\nname: keep-one\n---\n"
                "Valid: ../keep-two/SKILL.md\n"
                "Excluded: ../drop-one/playbooks/eval.md\n"
                "Unknown: ../ghost-skill/SKILL.md\n"
                "Missing target: ../keep-two/missing.md\n",
                encoding="utf-8",
            )
            proc = self.run_cli(
                "--manifest", str(manifest), "--root", str(root), "--check-upstream", "--json"
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(len(payload["closure_errors"]), 3, payload["closure_errors"])
            joined = "\n".join(payload["closure_errors"])
            self.assertIn("../drop-one/", joined)
            self.assertIn("../ghost-skill/", joined)
            self.assertIn("../keep-two/missing.md", joined)
            self.assertNotIn("../keep-two/SKILL.md", joined)

    def test_closure_coverage_reports_verified_and_skipped_submodules(self) -> None:
        sys.path.insert(0, str(HARNESS_DIR))
        try:
            from checks import check_external_skills as mod
            from lib.result import CheckContext
        finally:
            sys.path.pop(0)

        two_sources = """\
schema_version: 1
sources:
  alpha:
    repo: example/alpha
    branch: main
    submodule: ref/alpha
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: "Used."
    exclude: {}
  beta:
    repo: example/beta
    branch: main
    submodule: ref/beta
    skill_root: skills
    install_source: example/beta
    include:
      keep-b: "Used."
    exclude: {}
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_dir = root / "catalog"
            catalog_dir.mkdir(parents=True)
            manifest = _write_manifest(catalog_dir, two_sources)
            (root / "ref" / "alpha").mkdir(parents=True)
            (root / "ref" / "beta").mkdir(parents=True)

            # Neither submodule checked out -> explicitly reported in CLI, JSON, and run()
            cli = self.run_cli("--manifest", str(manifest), "--root", str(root))
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertIn("closures verified: 0/2 (skipped uninitialized: alpha, beta)", cli.stdout)

            cli_json = self.run_cli("--manifest", str(manifest), "--root", str(root), "--json")
            self.assertEqual(cli_json.returncode, 0, cli_json.stderr)
            payload = json.loads(cli_json.stdout)
            self.assertEqual(payload["closures_verified"], [])
            self.assertEqual(payload["closures_skipped_uninitialized"], ["alpha", "beta"])

            res_none = mod.run(CheckContext(root=root))
            self.assertEqual(res_none.status, "PASS")
            self.assertIn("closures verified: 0/2 (skipped uninitialized: alpha, beta)", res_none.detail)

            # Check out alpha only -> 1/2 verified, beta skipped
            _make_skill(root, "ref/alpha", "skills", "keep-one")
            res_partial = mod.run(CheckContext(root=root))
            self.assertEqual(res_partial.status, "PASS")
            self.assertIn("closures verified: 1/2 (skipped uninitialized: beta)", res_partial.detail)

            # Check out beta too -> 2/2 verified, no skipped notice
            _make_skill(root, "ref/beta", "skills", "keep-b")
            res_all = mod.run(CheckContext(root=root))
            self.assertEqual(res_all.status, "PASS")
            self.assertIn("closures verified: 2/2", res_all.detail)
            self.assertNotIn("skipped uninitialized", res_all.detail)


if __name__ == "__main__":
    unittest.main()
