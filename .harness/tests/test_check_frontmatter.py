"""Checks for check_frontmatter: presence, name/description, catalog fields,
visibility flag and description cap; plus the leftover-folder rules that the
manifest and index generators share with it.

Run: uv run pytest .harness/tests/test_check_frontmatter.py
"""
from __future__ import annotations

import io
import os
import re
import shutil
import sys
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import generate_index  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
import generate_manifests  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
from checks import check_frontmatter as frontmatter  # noqa: E402
from lib.skill_metadata import CATEGORIES  # noqa: E402

CATEGORY, OTHER_CATEGORY = CATEGORIES[:2]


def make_temp_root() -> Path:
    return Path(tempfile.mkdtemp(prefix="hoa-frontmatter-"))


def valid_frontmatter(name: str) -> str:
    return (f"---\nname: {name}\ndescription: {name} does one thing.\n"
            "metadata:\n  revision: \"1\"\n  areas: \"software-development\"\n"
            "  targets: \"runtime-agnostic\"\n---\n\n# " + name + "\n")


def write_files(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def skill_files(category: str, name: str) -> dict[str, str]:
    """A valid skill package, with the dependency sidecar the index requires."""
    return {f"skills/{category}/{name}/SKILL.md": valid_frontmatter(name),
            f"skills/{category}/{name}/skill-dependencies.toml": "dependencies = []\n"}


class CheckFrontmatterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.skills = self.tmp / "skills"
        self.skills.mkdir()

    def skill(self, name: str, text: str | None = None,
              category: str = CATEGORY) -> Path:
        directory = self.skills / category / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            valid_frontmatter(name) if text is None else text, encoding="utf-8")
        return directory / "SKILL.md"

    def run_main(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = frontmatter.main(["--root", str(self.tmp)])
        return code, out.getvalue(), err.getvalue()

    def test_valid_skills_in_two_categories_pass(self):
        alpha = self.skill("alpha")
        self.skill("beta", category=OTHER_CATEGORY)
        self.assertEqual(frontmatter.check_skill(alpha), [])
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("2 skills OK", out)

    def test_missing_or_unclosed_frontmatter_fails(self):
        self.skill("no-open", "# no frontmatter\n")
        self.skill("no-close", "---\nname: no-close\n")
        self.assertEqual(len(frontmatter.check_skill(
            self.skills / CATEGORY / "no-open" / "SKILL.md")), 1)
        self.assertIn("missing frontmatter closing",
                      frontmatter.check_skill(
                          self.skills / CATEGORY / "no-close" / "SKILL.md")[0])

    def test_name_must_match_directory(self):
        path = self.skill("wrong-name", valid_frontmatter("other"))
        findings = frontmatter.check_skill(path)
        self.assertTrue(any("does not match directory" in finding for finding in findings))
        padded = self.skill("padded", valid_frontmatter("padded").replace(
            "name: padded", 'name: " padded "'))
        self.assertTrue(any("does not match directory" in finding
                            for finding in frontmatter.check_skill(padded)))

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

    def test_strict_yaml_rejects_anchors_aliases_duplicate_and_merge_keys(self):
        path = self.skill("demo")
        text = valid_frontmatter("demo")
        cases = (
            ('  summary: &summary "A summary"\n', "YAML anchors and aliases are not allowed"),
            ('  summary: *summary\n', "YAML anchors and aliases are not allowed"),
            ('  revision: "2"\n', "duplicate metadata.revision"),
            ('  <<: {summary: "Merged summary"}\n', "ambiguous/merge key in metadata"),
            ('  "<<": {summary: "Merged summary"}\n', "ambiguous/merge key in metadata"),
        )
        for entries, expected in cases:
            with self.subTest(entries=entries):
                path.write_text(text.replace("metadata:\n", "metadata:\n" + entries),
                                encoding="utf-8")
                findings = frontmatter.check_skill(path)
                self.assertEqual(len(findings), 1, findings)
                self.assertIn(expected, findings[0])

    def test_skill_md_outside_a_package_folder_is_misplaced(self) -> None:
        self.skill("good")
        write_files(self.skills, {
            "flat/SKILL.md": valid_frontmatter("flat"),
            f"{CATEGORY}/deep/nested/SKILL.md": valid_frontmatter("nested")})
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        for folder in ("flat", "nested"):
            self.assertRegex(out, rf"{folder}.SKILL\.md: misplaced SKILL\.md")

    def test_duplicate_skill_name_fails_and_names_both_paths(self):
        self.skill("dup")
        self.skill("dup", category=OTHER_CATEGORY)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("duplicate skill directory name 'dup'", out)
        self.assertIn(f"{CATEGORY}/dup", out)
        self.assertIn(f"{OTHER_CATEGORY}/dup", out)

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

    def test_dangling_category_and_package_aliases_are_rejected(self) -> None:
        self.skill("real")
        missing = self.tmp / "missing"
        self.symlink(self.skills / OTHER_CATEGORY, missing, directory=True)
        self.symlink(self.skills / CATEGORY / "alias", missing, directory=True)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1, out)
        self.assertIn("category directory must be a real directory", out)
        self.assertIn("skill package must be a real directory", out)

    def test_symlinked_manifest_is_rejected_with_a_valid_package(self):
        self.skill("real")
        linked = self.skill("linked")
        linked.unlink()
        self.symlink(linked, self.skills / CATEGORY / "real" / "SKILL.md")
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

    def test_registries_the_index_generator_rejects_are_findings(self):
        self.skill("alpha")
        retired = self.tmp / ".harness" / "retired_skills.toml"
        manifest = self.tmp / "catalog" / "external-skills.yaml"
        retired.parent.mkdir()
        manifest.parent.mkdir()
        for path, text, message in (
                (retired, "[retired\n", "invalid TOML"),
                (retired, '[retired.old-x]\nreplacement = 3\nreason = "r"\n',
                 "retired.old-x needs non-empty replacement and reason"),
                (retired, '[retired.alpha]\nreplacement = "beta"\nreason = "r"\n',
                 "retired.alpha is a current skill"),
                (manifest, "sources: [unclosed\n", "invalid YAML"),
                (manifest, "sources:\n  a: {}\n  a: {}\n", "duplicate YAML key 'a'")):
            with self.subTest(message=message):
                retired.unlink(missing_ok=True)
                manifest.unlink(missing_ok=True)
                path.write_text(text, encoding="utf-8")
                code, out, _ = self.run_main()
                self.assertEqual(code, 1)
                self.assertIn(str(Path(path.parent.name, path.name)), out)
                self.assertIn(message, out)


TOOLS: dict[str, tuple[Callable[[list[str]], int], tuple[str, ...]]] = {
    "frontmatter": (frontmatter.main, ()),
    "manifests": (generate_manifests.main, ("--check",)),
    "index": (generate_index.main, ("--check",)),
}


@pytest.mark.parametrize(
    ("planted", "tools", "named"),
    [
        # "engineering" is a former category folder, spelled out on purpose.
        pytest.param({"skills/engineering/old/scripts/__pycache__/a.pyc": ""},
                     tuple(TOOLS), (), id="old-category-pycache"),
        pytest.param({f"skills/{CATEGORY}/stale/__pycache__/a.pyc": ""},
                     tuple(TOOLS), (), id="known-pycache-only"),
        pytest.param({f"skills/{CATEGORY}/broken/notes.md": "notes\n"},
                     tuple(TOOLS), ("broken",), id="known-files-no-manifest"),
        # The index lists any manifest; only these two tools validate categories. Asking for
        # the category list tells that finding from the "misplaced SKILL.md" one.
        pytest.param(skill_files("engineering", "old"), ("frontmatter", "manifests"),
                     ("engineering", *CATEGORIES), id="old-category-with-manifest"),
    ],
)
def test_leftover_folders_are_skipped_and_broken_ones_named(
    planted: dict[str, str],
    tools: tuple[str, ...],
    named: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_files(tmp_path, {"pyproject.toml": '[project]\nversion = "1.0.0"\n',
                           **skill_files(CATEGORY, "good")})
    monkeypatch.setattr(generate_index, "LIBRARY_FOLDERS", {})
    assert generate_manifests.main(["--root", str(tmp_path)]) == 0
    assert generate_index.main(["--root", str(tmp_path)]) == 0
    write_files(tmp_path, planted)

    runs: dict[str, tuple[int, str]] = {}
    for tool in tools:
        main, flags = TOOLS[tool]
        capsys.readouterr()
        code = main(["--root", str(tmp_path), *flags])
        printed = capsys.readouterr()
        # Without the temp root, so `named` cannot match a random part of it.
        runs[tool] = code, (printed.out + printed.err).replace(os.path.realpath(tmp_path), "")
    # Every tool passes when nothing must be named; else every tool fails and names it all.
    codes = {tool: code for tool, (code, _) in runs.items()}
    assert codes == dict.fromkeys(tools, 1 if named else 0), runs
    # Whole names only: "repo-engineering" must not count as naming "engineering".
    assert all(re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", output)
               for _, output in runs.values() for word in named), runs


if __name__ == "__main__":
    unittest.main()
