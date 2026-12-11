"""Offline round-trip check for generate_index: parse, validate, --check drift.

Run: uv run pytest .harness/tests/test_generate_index.py
Builds a synthetic skills/ tree in a temp dir and exercises the failure paths
CI depends on: YAML string metadata, unknown areas/targets, legacy skill index
comments, unchanged library comments, skill dirs without SKILL.md, note fallback
from frontmatter, and --check drift detection.
"""
from __future__ import annotations

import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
SCRIPT = HARNESS_DIR / "generate_index.py"
for _p in (HARNESS_DIR / "lib", HARNESS_DIR / "checks", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
spec = importlib.util.spec_from_file_location("skill_metadata", HARNESS_DIR / "lib" / "skill_metadata.py")
sm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sm)
spec = importlib.util.spec_from_file_location("generate_index", SCRIPT)
gi = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"skill_metadata": sm}):
    spec.loader.exec_module(gi)

def make_temp_root() -> Path:
    return Path(tempfile.mkdtemp(prefix="hoa-index-tests-"))



def make_skill(root: Path, name: str, *, category="engineering", index=None, frontmatter=True,
               quoted=False, areas="software-development", targets="runtime-agnostic",
               summary=None, summary_zh=None):
    d = root / "skills" / category / name
    d.mkdir(parents=True)
    quote = '"' if quoted else ""
    parts = []
    if frontmatter:
        parts += ["---", "name: " + name,
                  "description: " + name + " does one thing. And another.",
                  "metadata:", '  revision: "1"',
                  f"  areas: {quote}{areas}{quote}",
                  f"  targets: {quote}{targets}{quote}"]
        if summary is not None:
            parts.append(f"  summary: \"{summary}\"")
        if summary_zh is not None:
            parts.append(f"  summary_zh: \"{summary_zh}\"")
        parts += ["---", ""]
    if index is not None:
        parts += [f"<!-- index: {index} -->", ""]
    parts += [f"# {name}", ""]
    (d / "SKILL.md").write_bytes("\n".join(parts).encode("utf-8"))
    return d


def append(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


class ParseMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_plain_and_quoted_yaml_values_parse_equal(self):
        plain = make_skill(self.tmp, "plain")
        quoted = make_skill(self.tmp, "quoted", quoted=True)
        self.assertEqual(gi.parse_skill_metadata(plain / "SKILL.md"),
                         gi.parse_skill_metadata(quoted / "SKILL.md"))

    def test_custom_skill_catalog_comes_only_from_yaml_metadata(self):
        skill = make_skill(self.tmp, "standard",
                           areas="work-management, software-development",
                           targets="codex,claude-code,runtime-agnostic") / "SKILL.md"
        skill.write_bytes(skill.read_bytes().replace(
            b"metadata:\n", b"metadata:\n  owner: unchanged\n"))
        self.assertEqual(gi.parse_skill_metadata(skill), {
            "areas": "work-management, software-development",
            "targets": "codex,claude-code,runtime-agnostic", "revision": "1"})

    def test_summary_scalars_are_optional_strings(self):
        skill = make_skill(self.tmp, "with-summary", summary="en note",
                           summary_zh="zh note") / "SKILL.md"
        self.assertEqual(gi.parse_skill_metadata(skill), {
            "areas": "software-development", "targets": "runtime-agnostic",
            "revision": "1", "summary": "en note", "summary_zh": "zh note"})
        for number, key in enumerate(("summary", "summary_zh")):
            bad = make_skill(self.tmp, f"typed-{key}") / "SKILL.md"
            bad.write_bytes(bad.read_bytes().replace(
                "  targets: runtime-agnostic\n".encode(),
                f"  targets: runtime-agnostic\n  {key}: [not, a, string]\n".encode()))
            with self.assertRaisesRegex(ValueError, rf"metadata\.{key} must be a YAML string"):
                gi.parse_skill_metadata(bad)

    def test_library_comment_rejects_unterminated_quote(self):
        skill = make_skill(self.tmp, "broken-comment", frontmatter=False,
                           index='areas=software-development; summary="unterminated') / "SKILL.md"
        with self.assertRaisesRegex(ValueError, "unterminated quote"):
            gi.parse_metadata(skill)

    def test_unknown_or_empty_yaml_area_or_target_rejected(self):
        for axis in ("areas", "targets"):
            for number, value in enumerate(("nonsense", "", "software-development,", ",codex")):
                with self.subTest(axis=axis, value=value):
                    skill = make_skill(self.tmp, f"bad-{axis}-{number}",
                                       quoted=True, **{axis: value}) / "SKILL.md"
                    with self.assertRaisesRegex(ValueError, "unknown area|unknown target"):
                        gi.parse_skill_metadata(skill)

    def test_missing_yaml_catalog_fields_rejected(self):
        for key, value in (("areas", "software-development"),
                           ("targets", "runtime-agnostic"), ("revision", '"1"')):
            with self.subTest(key=key):
                skill = make_skill(self.tmp, f"missing-{key}") / "SKILL.md"
                skill.write_bytes(skill.read_bytes().replace(
                    f"  {key}: {value}\n".encode(), b""))
                with self.assertRaisesRegex(ValueError, rf"missing metadata\.{key}"):
                    gi.parse_skill_metadata(skill)

    def test_non_string_yaml_axes_rejected(self):
        values = ("[software-development]", "{value: codex}", "true", "null", "1.0", "42")
        for axis, original in (("areas", "software-development"),
                               ("targets", "runtime-agnostic")):
            for number, value in enumerate(values):
                with self.subTest(axis=axis, value=value):
                    skill = make_skill(self.tmp, f"typed-{axis}-{number}") / "SKILL.md"
                    skill.write_bytes(skill.read_bytes().replace(
                        f"  {axis}: {original}\n".encode(), f"  {axis}: {value}\n".encode()))
                    with self.assertRaisesRegex(ValueError, rf"metadata\.{axis} must be a YAML string"):
                        gi.parse_skill_metadata(skill)

    def test_duplicate_yaml_catalog_fields_are_not_silently_overwritten(self):
        for key, value in (("areas", "software-development"),
                           ("targets", "runtime-agnostic"), ("revision", '"1"')):
            with self.subTest(key=key):
                skill = make_skill(self.tmp, f"duplicate-{key}") / "SKILL.md"
                field = f"  {key}: {value}\n".encode()
                skill.write_bytes(skill.read_bytes().replace(field, field + field))
                with self.assertRaisesRegex(ValueError, rf"duplicate metadata\.{key}"):
                    gi.parse_skill_metadata(skill)

    def test_yaml_axes_accept_explicit_string_and_folded_scalars(self):
        skill = make_skill(self.tmp, "yaml-scalars") / "SKILL.md"
        skill.write_bytes(skill.read_bytes().replace(
            b"  areas: software-development\n  targets: runtime-agnostic\n",
            b'  areas: !!str "software-development"\n  targets: >-\n    codex,claude-code\n'))
        self.assertEqual(gi.parse_skill_metadata(skill), {
            "areas": "software-development", "targets": "codex,claude-code", "revision": "1"})

    def test_legacy_html_index_rejected_even_with_valid_yaml(self):
        comments = (
            "<!-- index: areas=software-development; targets=runtime-agnostic -->",
            "<!-- index: version=9.8.7 -->", "<!-- index: -->",
            "inline <!-- index: areas=work-management --> text",
            "<!--\nindex: areas=work-management;\ntargets=codex\n-->",
            "<!-- index: unfinished", "<!-- INDEX : targets=codex -->",
        )
        for number, comment in enumerate(comments):
            with self.subTest(comment=comment):
                skill = make_skill(self.tmp, f"legacy-{number}") / "SKILL.md"
                skill.write_bytes(skill.read_bytes() + comment.encode() + b"\n")
                with self.assertRaisesRegex(ValueError, "legacy HTML index"):
                    gi.parse_skill_metadata(skill)

    def test_legacy_only_skill_cannot_supply_catalog_fields(self):
        skill = make_skill(self.tmp, "legacy-only", frontmatter=False,
                           index="areas=software-development; targets=codex; version=9.8.7")
        with self.assertRaisesRegex(ValueError, "legacy HTML index"):
            gi.parse_skill_metadata(skill / "SKILL.md")

    def test_non_index_body_comments_remain_allowed(self):
        skill = make_skill(self.tmp, "template") / "SKILL.md"
        before = skill.read_bytes() + b"\n<!-- Fill in this template. -->\n<!-- example: keep -->\n"
        skill.write_bytes(before)
        self.assertEqual(gi.parse_skill_metadata(skill)["revision"], "1")
        self.assertEqual(skill.read_bytes(), before)

    def test_library_html_metadata_and_version_are_unchanged(self):
        skill = make_skill(self.tmp, "library-format", frontmatter=False, index=
                           'areas="work-management,software-development"; '
                           'targets="repo-only"; version=9.8.7; owner=unchanged') / "SKILL.md"
        before = skill.read_bytes()
        self.assertEqual(gi.parse_metadata(skill), {
            "areas": "work-management,software-development", "targets": "repo-only",
            "version": "9.8.7", "owner": "unchanged"})
        self.assertEqual(skill.read_bytes(), before)

    def test_library_missing_comment_or_axis_and_unknown_vocabulary_rejected(self):
        for number, index in enumerate((None, "targets=repo-only",
                                        "areas=software-development",
                                        "areas=nonsense; targets=repo-only",
                                        "areas=software-development; targets=nonsense")):
            with self.subTest(index=index):
                skill = make_skill(self.tmp, f"library-invalid-{number}",
                                   frontmatter=False, index=index) / "SKILL.md"
                with self.assertRaises(ValueError):
                    gi.parse_metadata(skill)


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_dir_without_skill_md_rejected(self):
        make_skill(self.tmp, "good")
        (self.tmp / "skills" / "engineering" / "broken-pkg").mkdir()
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "LIBRARY_FOLDERS", {}):
            with self.assertRaises(ValueError) as cm:
                gi.collect()
        self.assertIn("broken-pkg", str(cm.exception))

    def test_note_falls_back_to_frontmatter(self):
        make_skill(self.tmp, "unlisted-skill")
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "LIBRARY_FOLDERS", {}):
            rows = gi.collect()
        self.assertEqual(rows, [{
            "name": "unlisted-skill", "type": "skill",
            "path": "skills/engineering/unlisted-skill/",
            "note_en": "unlisted-skill does one thing.",
            "note_zh": "unlisted-skill does one thing.", "closure": [],
            "areas": "software-development", "targets": "runtime-agnostic", "revision": "1"}])

    def test_frontmatter_summary_beats_description_for_both_languages(self):
        make_skill(self.tmp, "listed-skill", summary="summary-en", summary_zh="summary-zh")
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "LIBRARY_FOLDERS", {}):
            rows = gi.collect()
        self.assertEqual(rows[0]["note_en"], "summary-en")
        self.assertEqual(rows[0]["note_zh"], "summary-zh")

    def test_folded_description_fallback_uses_first_sentence_only(self):
        skill = make_skill(self.tmp, "folded") / "SKILL.md"
        skill.write_bytes(skill.read_bytes().replace(
            b"description: folded does one thing. And another.",
            b"description: >-\n  Folded first sentence. Second sentence."))
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "LIBRARY_FOLDERS", {}):
            rows = gi.collect()
        self.assertEqual(rows[0]["note_en"], "Folded first sentence.")
        self.assertEqual(rows[0]["note_zh"], "Folded first sentence.")

    def test_missing_chinese_summary_falls_back_to_english_summary(self):
        make_skill(self.tmp, "english-only", summary="summary-en")
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "LIBRARY_FOLDERS", {}):
            rows = gi.collect()
        self.assertEqual(rows[0]["note_en"], "summary-en")
        self.assertEqual(rows[0]["note_zh"], "summary-en")

    def test_no_frontmatter_and_no_summary_rejected(self):
        make_skill(self.tmp, "bare", frontmatter=False)
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "LIBRARY_FOLDERS", {}):
            with self.assertRaises(ValueError):
                gi.collect()


class CheckDriftTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _run(self, check):
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "ROOT", self.tmp), \
             patch.object(gi, "LIBRARY_FOLDERS", {}):
            return gi.main(["--check"] if check else [])

    def test_check_passes_when_up_to_date(self):
        make_skill(self.tmp, "s1")
        self.assertEqual(self._run(check=False), 0)
        self.assertEqual(self._run(check=True), 0)

    def test_check_fails_on_drift(self):
        make_skill(self.tmp, "s1")
        self.assertEqual(self._run(check=False), 0)
        (self.tmp / "index.md").write_text("stale", encoding="utf-8")
        self.assertEqual(self._run(check=True), 1)

    def test_install_commands_carry_the_transitive_closure_and_go_stale(self):
        make_skill(self.tmp, "a")
        make_skill(self.tmp, "b")
        make_skill(self.tmp, "c")
        make_skill(self.tmp, "solo")
        append(self.tmp / "skills" / "engineering" / "a" / "SKILL.md",
               "Read ../b/SKILL.md and follow it.\n")
        (self.tmp / "skills" / "engineering" / "b" / "references").mkdir()
        (self.tmp / "skills" / "engineering" / "b" / "references" / "x.md").write_text(
            "Run ../../c/scripts/ and ../../a/SKILL.md.\n", encoding="utf-8")
        self.assertEqual(self._run(check=False), 0)
        index = (self.tmp / "index.md").read_text(encoding="utf-8").split("## Install")[1]
        self.assertIn("`npx skills add wxxb789/hoa -g -s a -s b -s c -y`", index)
        self.assertIn("`npx skills add wxxb789/hoa -g -s b -s a -s c -y`", index)
        self.assertNotIn("| c |", index)
        self.assertNotIn("| solo |", index)

        append(self.tmp / "skills" / "engineering" / "solo" / "SKILL.md",
               "Read ../c/SKILL.md.\n")
        self.assertEqual(self._run(check=True), 1)

    def test_hermes_skills_install_separately_and_stay_isolated(self):
        make_skill(self.tmp, "a")
        hermes_dir = self.tmp / "hermes-skills" / "hermes-x"
        hermes_dir.mkdir(parents=True)
        (hermes_dir / "SKILL.md").write_text(
            '---\nname: hermes-x\ndescription: hermes-x.\nmetadata:\n'
            '  areas: "software-development"\n  targets: "hermes"\n  revision: "1"\n---\n',
            encoding="utf-8",
        )
        self.assertEqual(self._run(check=False), 0)
        for name, marker in (("index.md", "hermes-skills/"), ("index.zh-CN.md", "hermes-skills/")):
            text = (self.tmp / name).read_text(encoding="utf-8")
            self.assertIn(marker, text)
            self.assertIn("```bash\nnpx skills add wxxb789/hoa/hermes-skills -g -s '*' -y\n```", text)

        append(self.tmp / "skills" / "engineering" / "a" / "SKILL.md",
               "Read ../hermes-x/SKILL.md.\n")
        self.assertEqual(self._run(check=False), 1)
    def test_retired_registry_becomes_one_remove_command_and_is_validated(self):
        make_skill(self.tmp, "alpha")
        registry = self.tmp / ".harness" / "retired_skills.toml"
        registry.parent.mkdir()
        registry.write_text('[retired.old-b]\nreplacement = "alpha"\nreason = "x"\n'
                            '[retired.old-a]\nreplacement = "alpha"\nreason = "y"\n',
                            encoding="utf-8")
        self.assertEqual(self._run(check=False), 0)
        for name in ("index.md", "index.zh-CN.md"):
            self.assertIn("npx skills remove -g old-a old-b\n",
                          (self.tmp / name).read_text(encoding="utf-8"))
        for text, error in (
                ('[retired.alpha]\nreplacement = "beta"\nreason = "x"\n',
                 "retired.alpha is a current skill"),
                ('[retired.old]\nreplacement = "alpha"\nreason = " "\n',
                 "retired.old needs non-empty replacement and reason"),
                ('[retired', "invalid TOML")):
            with self.subTest(error=error):
                registry.write_text(text, encoding="utf-8")
                with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    self.assertEqual(self._run(check=True), 1)
                self.assertIn(error, stderr.getvalue())

class LibraryCollectTests(unittest.TestCase):
    FOLDERS = {"agents": "agent", "mcps": "mcp"}

    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _collect(self):
        with patch.object(gi, "SKILLS", self.tmp / "skills"), \
             patch.object(gi, "ROOT", self.tmp), \
             patch.object(gi, "LIBRARY_FOLDERS", self.FOLDERS):
            return gi.collect()

    def _write_library_doc(self, text, folder="agents", name="reviewer", readme=False):
        make_skill(self.tmp, "s1")
        for other in self.FOLDERS:  # every configured folder must hold an artifact
            if other == folder:
                continue
            (self.tmp / other).mkdir(parents=True, exist_ok=True)
            (self.tmp / other / "filler.md").write_text(
                "---\nname: filler\ndescription: A filler artifact.\n---\n"
                "<!-- index: areas=software-development; targets=repo-only -->\n",
                encoding="utf-8")
        target = self.tmp / folder / (name + "/README.md" if readme else name + ".md")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def test_library_file_artifact_collected_and_indexed(self):
        self._write_library_doc(
            "---\nname: reviewer\ndescription: A reviewer role does things.\n---\n"
            "<!-- index: areas=software-development; targets=repo-only; version=9.8.7 -->\n")
        rows = self._collect()
        content = gi.render(rows, "en")
        lib = next(r for r in rows if r["name"] == "reviewer")
        self.assertEqual(lib["type"], "agent")
        self.assertEqual(lib["version"], "9.8.7")
        self.assertEqual(lib["note_en"], "A reviewer role does things.")
        self.assertIn("| reviewer | agent | software-development | repo-only | "
                      "`agents/reviewer.md` |", content)

    def test_library_comment_summary_keeps_semicolons_and_falls_back_in_chinese(self):
        self._write_library_doc(
            "---\nname: reviewer\ndescription: A reviewer role does things.\n---\n"
            '<!-- index: areas=software-development; targets=repo-only; '
            'summary="one fact; another fact" -->\n')
        rows = self._collect()
        lib = next(r for r in rows if r["name"] == "reviewer")
        self.assertEqual(lib["note_en"], "one fact; another fact")
        self.assertEqual(lib["note_zh"], "one fact; another fact")

    def test_library_readme_directory_artifact_uses_directory_path(self):
        self._write_library_doc(
            "---\nname: proxy\ndescription: A local proxy definition.\n---\n"
            "<!-- index: areas=software-development; targets=repo-only -->\n",
            folder="mcps", name="ghc-proxy", readme=True)
        rows = self._collect()
        content = gi.render(rows, "en")
        lib = next(r for r in rows if r["name"] == "ghc-proxy")
        self.assertEqual(lib["path"], "mcps/ghc-proxy/")
        self.assertIn("`mcps/ghc-proxy/`", content)

    def test_library_artifact_without_doc_rejected(self):
        make_skill(self.tmp, "s1")
        orphan = self.tmp / "agents" / "no-doc"
        orphan.mkdir(parents=True)
        (self.tmp / "mcps" / "filler.md").parent.mkdir(parents=True, exist_ok=True)
        (self.tmp / "mcps" / "filler.md").write_text(
            "---\nname: filler\ndescription: A filler artifact.\n---\n"
            "<!-- index: areas=software-development; targets=repo-only -->\n",
            encoding="utf-8")
        with self.assertRaises(ValueError) as cm:
            self._collect()
        self.assertIn("no-doc", str(cm.exception))

    def test_library_folder_with_only_gitkeep_rejected(self):
        make_skill(self.tmp, "s1")
        for folder in ("agents", "mcps"):
            (self.tmp / folder).mkdir(parents=True)
            (self.tmp / folder / ".gitkeep").write_text("", encoding="utf-8")
        with self.assertRaises(ValueError) as cm:
            self._collect()
        self.assertIn("no artifacts", str(cm.exception))

    def test_missing_library_folder_rejected(self):
        make_skill(self.tmp, "s1")
        with self.assertRaises(ValueError) as cm:
            self._collect()  # neither agents/ nor mcps/ exists
        self.assertIn("configured library folder missing", str(cm.exception))

    def test_duplicate_artifact_name_rejected(self):
        self._write_library_doc(
            "---\nname: s1\ndescription: A skill-named agent role.\n---\n"
            "<!-- index: areas=software-development; targets=repo-only -->\n",
            name="s1")
        with self.assertRaises(ValueError) as cm:
            self._collect()  # library artifact "s1" collides with skill "s1"
        self.assertIn("duplicate artifact name 's1'", str(cm.exception))

    def test_run_honors_ctx_root_for_skills_and_library(self):
        self._write_library_doc(
            "---\nname: reviewer\ndescription: A reviewer role does things.\n---\n"
            "<!-- index: areas=software-development; targets=repo-only -->\n"
        )
        from lib.result import CheckContext

        ctx = CheckContext(self.tmp)
        with patch.object(gi, "LIBRARY_FOLDERS", self.FOLDERS):
            rows = gi.collect(root=ctx.root, ctx=ctx)
            for lang, filename in (("en", "index.md"), ("zh", "index.zh-CN.md")):
                (self.tmp / filename).write_text(
                    gi.render(rows, lang, []), encoding="utf-8"
                )
            res = gi.run(ctx)
        self.assertEqual(res.status, "PASS", f"{res.detail}: {res.lines}")
        self.assertIn("3 artifacts", res.detail)


if __name__ == "__main__":
    unittest.main()
