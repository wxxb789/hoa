"""Checks for check_frontmatter: presence, name/description, catalog fields,
visibility flag and description cap.

Run: uv run pytest .harness/tests/test_check_frontmatter.py
"""
from __future__ import annotations

import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
SCRIPT = HARNESS_DIR / "checks" / "check_frontmatter.py"
for _p in (HARNESS_DIR / "lib", HARNESS_DIR / "checks", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
spec = importlib.util.spec_from_file_location("check_frontmatter", SCRIPT)
frontmatter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(frontmatter)


def make_temp_root() -> Path:
    return Path(tempfile.mkdtemp(prefix="hoa-frontmatter-"))


def valid_frontmatter(name: str) -> str:
    return (f"---\nname: {name}\ndescription: {name} does one thing.\n"
            "metadata:\n  revision: \"1\"\n  areas: \"software-development\"\n"
            "  targets: \"runtime-agnostic\"\n---\n\n# " + name + "\n")


class CheckFrontmatterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.skills = self.tmp / "skills"
        self.skills.mkdir()

    def skill(self, name: str, text: str | None = None,
              category: str = "engineering") -> Path:
        directory = self.skills / category / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            valid_frontmatter(name) if text is None else text, encoding="utf-8")
        return directory / "SKILL.md"

    def run_main(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(frontmatter, "SKILLS", self.skills), \
             redirect_stdout(out), redirect_stderr(err):
            code = frontmatter.main()
        return code, out.getvalue(), err.getvalue()

    def test_valid_skills_in_two_categories_pass(self):
        alpha = self.skill("alpha")
        self.skill("beta", category="research-writing")
        self.assertEqual(frontmatter.check_skill(alpha), [])
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("2 skills OK", out)

    def test_missing_or_unclosed_frontmatter_fails(self):
        self.skill("no-open", "# no frontmatter\n")
        self.skill("no-close", "---\nname: no-close\n")
        self.assertEqual(len(frontmatter.check_skill(
            self.skills / "engineering" / "no-open" / "SKILL.md")), 1)
        self.assertIn("missing frontmatter closing",
                      frontmatter.check_skill(
                          self.skills / "engineering" / "no-close" / "SKILL.md")[0])

    def test_name_must_match_directory(self):
        path = self.skill("wrong-name", valid_frontmatter("other"))
        findings = frontmatter.check_skill(path)
        self.assertTrue(any("does not match directory" in finding for finding in findings))

    def test_empty_description_fails(self):
        text = valid_frontmatter("empty-desc").replace(
            "description: empty-desc does one thing.", "description: \"\"")
        path = self.skill("empty-desc", text)
        self.assertTrue(any("description must be a non-empty string" in finding
                            for finding in frontmatter.check_skill(path)))

    def test_catalog_errors_are_reported(self):
        text = valid_frontmatter("bad-area").replace(
            'areas: "software-development"', 'areas: "nonsense"')
        path = self.skill("bad-area", text)
        self.assertTrue(any("unknown area" in finding
                            for finding in frontmatter.check_skill(path)))
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("bad-area", out)
        self.assertIn("finding(s)", err)

    def test_revision_must_be_a_positive_integer_and_version_is_retired(self):
        invalid = ("0", "-1", "+1", "01", "1.0", "1e1", "1 ", " 1", "true", "\uff10\uff11", "[" * 2000)
        for number, value in enumerate(invalid):
            with self.subTest(value=value):
                name = f"rev-{number}"
                path = self.skill(name, valid_frontmatter(name).replace(
                    'revision: "1"', f'revision: "{value}"'))
                self.assertTrue(any("metadata.revision must be a positive integer" in finding
                                    for finding in frontmatter.check_skill(path)))
        path = self.skill("legacy", valid_frontmatter("legacy").replace(
            'revision: "1"', 'version: "0.1.0"'))
        self.assertTrue(any("use metadata.revision" in finding
                            for finding in frontmatter.check_skill(path)))
        path = self.skill("legacy-top", valid_frontmatter("legacy-top").replace(
            'metadata:', 'version: "0.1.0"\nmetadata:'))
        finding, = frontmatter.check_skill(path)
        self.assertIn("use metadata.revision", finding)

    def test_missing_skill_md_fails_beside_a_valid_skill(self):
        self.skill("good")
        (self.skills / "engineering" / "empty").mkdir()
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("empty", out)
        self.assertIn("missing", out)

    def test_flat_skill_and_unknown_category_fail(self):
        self.skill("good")
        flat = self.skills / "flat"
        flat.mkdir()
        (flat / "SKILL.md").write_text(valid_frontmatter("flat"), encoding="utf-8")
        unknown = self.skills / "misc" / "other"
        unknown.mkdir(parents=True)
        (unknown / "SKILL.md").write_text(valid_frontmatter("other"), encoding="utf-8")
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("unknown skill category", out)
        self.assertIn("misc", out)
        self.assertIn("misplaced SKILL.md", out)

    def test_too_deep_skill_fails(self):
        self.skill("good")
        deep = self.skills / "engineering" / "deep" / "nested"
        deep.mkdir(parents=True)
        (deep / "SKILL.md").write_text(valid_frontmatter("nested"), encoding="utf-8")
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("misplaced SKILL.md", out)
        self.assertIn("nested", out)

    def test_duplicate_skill_name_fails_and_names_both_paths(self):
        self.skill("dup")
        self.skill("dup", category="productivity")
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("duplicate skill directory name 'dup'", out)
        self.assertIn("engineering/dup", out)
        self.assertIn("productivity/dup", out)

    def symlink(self, source: Path, target: Path, *, directory: bool = False) -> None:
        try:
            source.symlink_to(target, target_is_directory=directory)
        except OSError as error:
            self.skipTest(f"cannot create symlink {source}: {error}")

    def test_symlinked_root_is_rejected_with_a_valid_package(self):
        self.skill("real")
        catalog = self.tmp / "catalog"
        shutil.move(self.skills, catalog)
        self.symlink(self.skills, catalog, directory=True)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1, out)
        self.assertIn("skills directory must be a real directory", out)

    def test_dangling_category_alias_is_rejected_with_a_valid_package(self):
        self.skill("real")
        self.symlink(self.skills / "productivity", self.tmp / "missing", directory=True)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1, out)
        self.assertIn("category directory must be a real directory", out)

    def test_dangling_package_alias_is_rejected_with_a_valid_package(self):
        self.skill("real")
        self.symlink(self.skills / "engineering" / "alias", self.tmp / "missing", directory=True)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1, out)
        self.assertIn("skill package must be a real directory", out)

    def test_symlinked_manifest_is_rejected_with_a_valid_package(self):
        self.skill("real")
        linked = self.skill("linked")
        linked.unlink()
        self.symlink(linked, self.skills / "engineering" / "real" / "SKILL.md")
        code, out, _ = self.run_main()
        self.assertEqual(code, 1, out)
        self.assertIn("must be a regular file", out)

    def test_empty_catalog_fails(self):
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("no skill packages found", out)

    def test_hidden_flag_and_codex_policy_must_agree(self):
        for name, key, flag, policy, message in (
            ("quiet", "disable-model-invocation", "true", "false", None),
            ("no-policy", "disable-model-invocation", "true", None, "needs agents/openai.yaml"),
            ("allowed", "disable-model-invocation", "true", "true", "needs agents/openai.yaml"),
            ("policy-only", "disable-model-invocation", "false", "false",
             "add disable-model-invocation: true"),
            ("quoted", "disable-model-invocation", '"true"', "false", "must be a YAML boolean"),
            ("camel", "disableModelInvocation", "true", None,
             "unsupported frontmatter key 'disableModelInvocation'"),
            ("snake", "disable_model_invocation", "true", None,
             "unsupported frontmatter key 'disable_model_invocation'"),
            ("missing-letter", "disable-model-invokation", "true", None,
             "unsupported frontmatter key 'disable-model-invokation'"),
            ("menu-off", "user-invocable", "false", None,
             "unsupported frontmatter key 'user-invocable'"),
        ):
            with self.subTest(name=name):
                path = self.skill(name, valid_frontmatter(name).replace(
                    "metadata:", f"{key}: {flag}\nmetadata:", 1))
                if policy is not None:
                    (path.parent / "agents").mkdir()
                    (path.parent / "agents" / "openai.yaml").write_text(
                        f"policy:\n  allow_implicit_invocation: {policy}\n", encoding="utf-8")
                findings = frontmatter.check_skill(path)
                if message is None:
                    self.assertEqual(findings, [])
                else:
                    self.assertTrue(any(message in finding for finding in findings), findings)

    def test_allowed_frontmatter_uses_yaml_fields_not_spelling_in_prose_or_comments(self):
        self.skill("demo", """---
name: demo
description: >-
  Explains the old disableModelInvocation setting.
# disable_model_invocation: true
'disable-model-invocation': false
license: Apache-2.0
compatibility: Requires Python
allowed-tools: Read
metadata:
  revision: '42'
  areas: software-development
  targets: runtime-agnostic
---
""")
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)

    def test_description_caps_depend_on_visibility(self):
        for name, length, hidden in (("visible-at-cap", 350, False), ("visible-long", 351, False),
                                     ("hidden-at-cap", 1024, True), ("hidden-long", 1025, True)):
            text = valid_frontmatter(name).replace(
                f"description: {name} does one thing.", "description: " + "x" * length)
            if hidden:
                text = text.replace("metadata:", "disable-model-invocation: true\nmetadata:", 1)
            path = self.skill(name, text)
            if hidden:
                (path.parent / "agents").mkdir()
                (path.parent / "agents" / "openai.yaml").write_text(
                    "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8")
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("351 characters; cap for a model-visible skill is 350", out)
        self.assertIn("1025 characters; cap for a hidden skill is 1024", out)
        self.assertNotIn("visible-at-cap", out)
        self.assertNotIn("hidden-at-cap", out)

    def test_run_uses_check_context_parsed_frontmatter_cache(self):
        from lib.result import CheckContext

        skill_md = self.skill("cached-skill")
        ctx = CheckContext(self.tmp)
        # Prime the cache before running check_frontmatter.run(ctx).
        ctx.parsed_frontmatter()
        with patch.object(
            Path,
            "read_bytes",
            side_effect=AssertionError("check_frontmatter bypassed parsed_frontmatter cache"),
        ), patch.object(
            Path,
            "read_text",
            side_effect=AssertionError("check_frontmatter bypassed parsed_frontmatter cache"),
        ):
            res = frontmatter.run(ctx)
        self.assertEqual(res.status, "PASS", f"{res.detail}: {res.lines}")
        self.assertIn(skill_md.resolve(), {p.resolve() for p in ctx.parsed_frontmatter()})

    def test_dead_skill_references_in_description_and_retired_toml_fail(self):
        harness = self.tmp / ".harness"
        harness.mkdir()
        (harness / "retired_skills.toml").write_text(
            '[retired.old-skill]\nreplacement = "ce-plan"\nreason = "old"\n',
            encoding="utf-8",
        )
        catalog = self.tmp / "catalog"
        catalog.mkdir()
        (catalog / "external-skills.yaml").write_text(
            "schema_version: 1\nsources:\n  ce:\n    include: {}\n"
            '    exclude:\n      ce-plan: "excluded"\n      ce-retro: "excluded"\n',
            encoding="utf-8",
        )
        bad_text = valid_frontmatter("demo").replace(
            "demo does one thing.",
            "demo does one thing. Not for old-skill or ce-retro.",
        )
        self.skill("demo", bad_text)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("description references retired or excluded skill 'old-skill'", out)
        self.assertIn("description references retired or excluded skill 'ce-retro'", out)
        self.assertIn("[retired.old-skill] replacement 'ce-plan'", out)


if __name__ == "__main__":
    unittest.main()
