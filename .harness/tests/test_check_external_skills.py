"""Unit tests for .harness/checks/check_external_skills.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from unittest import mock

HARNESS_DIR = Path(__file__).resolve().parents[1]
ROOT = HARNESS_DIR.parent
SCRIPT = HARNESS_DIR / "checks" / "check_external_skills.py"
_SPEC = importlib.util.spec_from_file_location("check_external_skills", SCRIPT)
ces = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = ces
_SPEC.loader.exec_module(ces)


def _write_manifest(directory: Path, content: str) -> Path:
    path = directory / "external-skills.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def _make_skill(base: Path, source_rel: str, skill_root: str, name: str) -> None:
    skill_md = base / source_rel / skill_root / name / "SKILL.md"
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(f"---\nname: {Path(name).name}\n---\n", encoding="utf-8")


VALID_MANIFEST = """\
schema_version: 1
sources:
  alpha:
    repo: example/alpha
    branch: main
    skill_root: skills
    install_source: example/alpha
    group: Alpha Pack
    role: Example external skills pack.
    used_by:
      - Semi-Auto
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

    def test_real_repo_manifest_passes_without_local_submodules(self) -> None:
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("pstack=48in/12ex", proc.stdout)
        self.assertIn("mattpocock-skills=7in/32ex", proc.stdout)
        self.assertIn("noodle=0in/29ex", proc.stdout)

    def test_render_install_is_deterministic_and_supports_source_and_agent_filtering(
        self,
    ) -> None:
        a = self.run_cli("render-install", "--agent", "codex")
        b = self.run_cli("render-install", "--agent", "codex")
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(a.stdout, b.stdout)
        self.assertIn("-a codex", a.stdout)
        self.assertIn("EveryInc/compound-engineering-plugin", a.stdout)
        self.assertIn("mattpocock/skills", a.stdout)
        self.assertIn("backnotprop/pstack", a.stdout)
        self.assertNotIn("poteto/noodle", a.stdout)

        filtered = self.run_cli(
            "render-install",
            "--source",
            "compound-engineering-plugin",
            "--agent",
            "claude-code",
            "--local",
        )
        self.assertEqual(filtered.returncode, 0, filtered.stderr)
        lines = [line for line in filtered.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertIn("EveryInc/compound-engineering-plugin", lines[0])
        self.assertIn("-a claude-code", lines[0])
        self.assertNotIn(" -g ", lines[0])

    def test_must_fail_on_deprecated_submodule_key(self) -> None:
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
      keep-one: "Used."
    exclude: {}
""",
            )
            proc = self.run_cli("--manifest", str(manifest))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("submodule is deprecated", proc.stderr)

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
    skill_root: skills
    install_source: example/alpha
    used_by: "not-a-list"
    include:
      keep-one: ""
    exclude: {}
""",
            )
            proc = self.run_cli("--manifest", str(manifest))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("schema_version must be 1", proc.stderr)
            self.assertIn("used_by must be a list", proc.stderr)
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

    def test_upstream_diff_with_awesome_skills_dir_detects_new_and_stale_skills(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(root, VALID_MANIFEST)
            awesome = root / "awesome-skills"
            _make_skill(awesome, ".repos/alpha", "skills", "keep-one")
            _make_skill(awesome, ".repos/alpha", "skills", "brand-new")

            proc = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["drift"]["alpha"]["new"], ["brand-new"])
            self.assertEqual(payload["drift"]["alpha"]["stale"], ["drop-one"])

    def test_upstream_diff_passes_when_exact_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(root, VALID_MANIFEST)
            awesome = root / "awesome-skills"
            _make_skill(awesome, ".repos/alpha", "skills", "keep-one")
            _make_skill(awesome, ".repos/alpha", "skills", "drop-one")
            (awesome / ".repos/alpha/skills/dir-decoy/SKILL.md").mkdir(parents=True)
            wrong_case = awesome / ".repos/alpha/skills/case-decoy/skill.md"
            wrong_case.parent.mkdir(parents=True)
            wrong_case.touch()

            proc = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    def test_check_upstream_reads_complete_github_tree_entries(self) -> None:
        sys.path.insert(0, str(HARNESS_DIR))
        try:
            from checks import check_external_skills as mod
        finally:
            sys.path.pop(0)

        tree = [
            {"path": path, "mode": mode, "type": kind}
            for path, mode, kind in (
                ("skills/keep-one/SKILL.md", "100644", "blob"),
                ("skills/drop-one/SKILL.md", "100755", "blob"),
                ("skills/nested/über/SKILL.md", "100644", "blob"),
                ("skills/symlink/SKILL.md", "120000", "blob"),
                ("skills/directory/SKILL.md", "040000", "tree"),
                ("skills/SKILL.md", "100644", "blob"),
                ("skills-shadow/decoy/SKILL.md", "100644", "blob"),
                ("skills/case-decoy/skill.md", "100644", "blob"),
            )
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(root, VALID_MANIFEST)
            args = ["--manifest", str(manifest), "--check-upstream", "--json"]
            for entries, expected in ((tree[:2], 0), (tree, 1)):
                with (
                    self.subTest(expected=expected),
                    mock.patch.object(
                        mod.subprocess,
                        "check_output",
                        return_value=json.dumps({"tree": entries, "truncated": False}),
                    ),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                ):
                    rc = mod.main(args)
                self.assertEqual(rc, expected)
                result = json.loads(out.getvalue())
                self.assertIs(result["ok"], expected == 0)
                if expected:
                    self.assertEqual(
                        result["drift"]["alpha"], {"new": ["nested/über"], "stale": []}
                    )

    def test_check_upstream_fails_on_incomplete_or_malformed_github_evidence(
        self,
    ) -> None:
        sys.path.insert(0, str(HARNESS_DIR))
        try:
            from checks import check_external_skills as mod
        finally:
            sys.path.pop(0)

        complete = [
            {"path": f"skills/{skill}/SKILL.md", "mode": "100644", "type": "blob"}
            for skill in ("keep-one", "drop-one")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            manifest = _write_manifest(Path(tmp), VALID_MANIFEST)
            args = ["--manifest", str(manifest), "--check-upstream", "--json"]
            for response, reason in (
                ([], "boolean truncated field"),
                ({"tree": complete, "truncated": True}, "truncated tree"),
                ({"tree": complete, "truncated": "false"}, "boolean truncated field"),
                ({"tree": complete}, "boolean truncated field"),
                ({"truncated": False}, "tree array"),
                ({"tree": {}, "truncated": False}, "tree array"),
                ({"tree": [*complete, {}], "truncated": False}, "path string"),
                (
                    {"tree": [*complete, {"path": "skills/trap/SKILL.md"}], "truncated": False},
                    "mode/type pair",
                ),
                (
                    {"tree": [*complete, {"path": "skills/../trap/SKILL.md"}], "truncated": False},
                    "invalid relative Git path",
                ),
                (
                    {"tree": [*complete, {"path": "skills//extra/SKILL.md"}], "truncated": False},
                    "invalid relative Git path",
                ),
                (
                    {"tree": [*complete, {"path": "skills/./extra/SKILL.md"}], "truncated": False},
                    "invalid relative Git path",
                ),
                (
                    {"tree": [*complete, {"path": "skills/trap/SKILL.md", "mode": "100644", "type": "tree"}], "truncated": False},
                    "mode/type pair",
                ),
                (
                    {"tree": [{"path": "skills", "mode": "160000", "type": "commit"}], "truncated": False},
                    "configured skill root 'skills' is not a directory tree",
                ),
            ):
                with (
                    self.subTest(reason=reason, response=response),
                    mock.patch.object(
                        mod.subprocess, "check_output", return_value=json.dumps(response)
                    ),
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    rc = mod.main(args)
                self.assertEqual(rc, 2)
                self.assertIn(reason, err.getvalue())

    def test_invalid_git_tree_coordinates_fail_manifest_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for original, malformed in (
                ("repo: example/alpha", "repo: 'example/alpha?not-a-repo'"),
                ("skill_root: skills", "skill_root: /skills"),
                ("skill_root: skills", "skill_root: skills/../outside"),
                ("skill_root: skills", "skill_root: skills/"),
                ("skill_root: skills", r"skill_root: 'skills\nested'"),
                ("skill_root: skills", "skill_root: 'skills/aux'"),
                ("skill_root: skills", "skill_root: 'C:/skills'"),
                ("keep-one:", "'C:/keep-one':"),
            ):
                with self.subTest(malformed=malformed):
                    manifest = _write_manifest(root, VALID_MANIFEST.replace(original, malformed))
                    self.assertEqual(self.run_cli("--manifest", str(manifest)).returncode, 1)

    def test_github_rest_fallback_uses_branch_as_one_url_component(self) -> None:
        sys.path.insert(0, str(HARNESS_DIR))
        try:
            from checks import check_external_skills as mod
        finally:
            sys.path.pop(0)

        for failure in (FileNotFoundError(), subprocess.TimeoutExpired("gh", 30)):
            with (
                self.subTest(failure=failure),
                mock.patch.object(mod.subprocess, "check_output", side_effect=failure),
                mock.patch.object(mod.urllib.request, "urlopen") as request,
            ):
                request.return_value.__enter__.return_value.read.return_value = json.dumps({
                    "tree": [{"path": "skills/one/SKILL.md", "mode": "100644", "type": "blob"}],
                    "truncated": False,
                }).encode()
                self.assertEqual(mod.discover_github_skills("example/alpha", "release/one", "skills"), ["one"])
                url = urlsplit(request.call_args.args[0].full_url)
                self.assertEqual(url.hostname, "api.github.com")
                self.assertEqual(unquote(PurePosixPath(url.path).name), "release/one")

    def test_clone_upstream_selects_literal_directory_not_gitignore_pattern(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            contents = {
                "skills[a]": b"literal bracket root",
                "skillsa": b"pattern decoy",
                " leading": b"leading-space root",
                "leading": b"plain sibling",
            }
            for name, body in contents.items():
                skill = source / name / "keep-one" / "SKILL.md"
                skill.parent.mkdir(parents=True)
                skill.write_bytes(body)

            commit = (
                "-c",
                "user.name=Example",
                "-c",
                "user.email=dev@example.com",
                "commit",
                "--quiet",
                "-m",
                "Fixture",
            )
            for git_args in (
                ("init", "--quiet", "--initial-branch=main"),
                ("add", "--", "."),
                commit,
            ):
                subprocess.run(
                    ["git", *git_args], cwd=source, check=True, capture_output=True
                )

            def clone(name: str) -> tuple[subprocess.CompletedProcess[str], Path]:
                dest = Path(tempfile.mkdtemp(dir=root))
                manifest = _write_manifest(
                    root,
                    VALID_MANIFEST.replace(
                        "skill_root: skills", f"skill_root: {json.dumps(name)}"
                    ),
                )
                result = self.run_cli(
                    "clone-upstream", "--manifest", str(manifest), "--dest", str(dest)
                )
                return result, dest / ".repos" / "alpha"

            with mock.patch.dict(
                os.environ,
                {
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": f"url.{source.as_uri()}.insteadOf",
                    "GIT_CONFIG_VALUE_0": "https://github.com/example/alpha.git",
                },
            ):
                for name in ("skills[a]", " leading", "leading"):
                    with self.subTest(root=name):
                        result, checkout = clone(name)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        found = {
                            skill_root: path.read_bytes()
                            for skill_root in contents
                            if (
                                path := checkout / skill_root / "keep-one" / "SKILL.md"
                            ).is_file()
                        }
                        self.assertEqual(found, {name: contents[name]})
                        shallow = subprocess.check_output(
                            ["git", "rev-parse", "--is-shallow-repository"],
                            cwd=checkout,
                        )
                        self.assertIs(json.loads(shallow), True)

                for git_args in (("rm", "-r", "--", " leading"), commit):
                    subprocess.run(
                        ["git", *git_args], cwd=source, check=True, capture_output=True
                    )
                with self.subTest(root=" leading", state="absent"):
                    result, checkout = clone(" leading")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("configured skill root", result.stderr)
                    self.assertFalse((checkout / "leading").exists())

    def test_uninitialized_awesome_skills_source_skips_unless_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(root, VALID_MANIFEST)
            awesome = root / "awesome-skills"
            (awesome / ".repos" / "alpha").mkdir(parents=True)

            ok = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("skipped uninitialized sources: alpha", ok.stdout)

            fail = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--require-checked-out",
            )
            self.assertEqual(fail.returncode, 1)
            self.assertIn("is not checked out", fail.stderr)
            self.assertIn("clone-upstream --dest", fail.stderr)

    def test_upstream_check_flags_broken_sibling_closure_on_included_skill(
        self,
    ) -> None:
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
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: "Used in Semi-Auto mode."
      keep-two: "Valid sibling."
    exclude:
      drop-one: "Redundant."
""",
            )
            awesome = root / "awesome-skills"
            _make_skill(awesome, ".repos/alpha", "skills", "keep-one")
            _make_skill(awesome, ".repos/alpha", "skills", "keep-two")
            _make_skill(awesome, ".repos/alpha", "skills", "drop-one")
            (awesome / ".repos/alpha/skills/keep-one/SKILL.md").write_text(
                "---\nname: keep-one\n---\n"
                "Valid: ../keep-two/SKILL.md\n"
                "Excluded: ../drop-one/playbooks/eval.md\n"
                "Unknown: ../ghost-skill/SKILL.md\n"
                "Missing target: ../keep-two/missing.md\n",
                encoding="utf-8",
            )
            proc = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(
                len(payload["closure_errors"]), 3, payload["closure_errors"]
            )
            joined = "\n".join(payload["closure_errors"])
            self.assertIn("../drop-one/", joined)
            self.assertIn("../ghost-skill/", joined)
            self.assertIn("../keep-two/missing.md", joined)
            self.assertNotIn("../keep-two/SKILL.md", joined)

    def test_closure_waivers_allow_exact_waived_ref_while_unwaived_fails_closed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 1
sources:
  pstack:
    repo: backnotprop/pstack
    branch: main
    skill_root: skills
    install_source: backnotprop/pstack
    include:
      no-prose: "Audit agent-facing prose and ablate rules that do not change behavior."
    exclude:
      poteto-mode: "Author-specific global mode toggle."
    closure_waivers:
      no-prose:
        ../poteto-mode/playbooks/eval.md: "Steps 1-4 are self-contained; owner retains no-prose without poteto-mode."
""",
            )
            awesome = root / "awesome-skills"
            _make_skill(awesome, ".repos/pstack", "skills", "no-prose")
            _make_skill(awesome, ".repos/pstack", "skills", "poteto-mode")
            skill_md = awesome / ".repos/pstack/skills/no-prose/SKILL.md"
            skill_md.write_text(
                "---\nname: no-prose\n---\n"
                "Follow the [Eval playbook](../poteto-mode/playbooks/eval.md) of **poteto-mode**.\n",
                encoding="utf-8",
            )
            ok = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--json",
            )
            self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)
            self.assertTrue(json.loads(ok.stdout)["ok"])

            # An unwaived sibling reference in the same file still fails closed.
            skill_md.write_text(
                "---\nname: no-prose\n---\n"
                "Follow the [Eval playbook](../poteto-mode/playbooks/eval.md).\n"
                "Also see [Other](../poteto-mode/playbooks/other.md).\n",
                encoding="utf-8",
            )
            fail = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--json",
            )
            self.assertEqual(fail.returncode, 1)
            payload = json.loads(fail.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(len(payload["closure_errors"]), 1, payload["closure_errors"])
            self.assertIn("../poteto-mode/", payload["closure_errors"][0])

    def test_unused_closure_waiver_fails_with_stale_waiver_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 1
sources:
  pstack:
    repo: backnotprop/pstack
    branch: main
    skill_root: skills
    install_source: backnotprop/pstack
    include:
      no-prose: "Audit agent-facing prose and ablate rules that do not change behavior."
    exclude:
      poteto-mode: "Author-specific global mode toggle."
    closure_waivers:
      no-prose:
        ../poteto-mode/playbooks/eval.md: "Upstream link that may later be removed."
""",
            )
            awesome = root / "awesome-skills"
            _make_skill(awesome, ".repos/pstack", "skills", "no-prose")
            _make_skill(awesome, ".repos/pstack", "skills", "poteto-mode")
            # Upstream deleted the waived cross-link from no-prose/SKILL.md.
            (awesome / ".repos/pstack/skills/no-prose/SKILL.md").write_text(
                "---\nname: no-prose\n---\nSelf-contained skill body with no sibling links.\n",
                encoding="utf-8",
            )
            proc = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(len(payload["closure_errors"]), 1, payload["closure_errors"])
            err = payload["closure_errors"][0]
            self.assertIn("sources.pstack.closure_waivers.no-prose (../poteto-mode/playbooks/eval.md)", err)
            self.assertIn("unused/stale closure waiver", err)

    def test_partial_stale_closure_waiver_flags_only_unmatched_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 1
sources:
  pstack:
    repo: backnotprop/pstack
    branch: main
    skill_root: skills
    install_source: backnotprop/pstack
    include:
      no-prose: "Audit agent-facing prose."
    exclude:
      poteto-mode: "Author-specific global mode toggle."
    closure_waivers:
      no-prose:
        ../poteto-mode/playbooks/eval.md: "Still referenced."
        ../poteto-mode/playbooks/deleted.md: "No longer referenced."
""",
            )
            awesome = root / "awesome-skills"
            _make_skill(awesome, ".repos/pstack", "skills", "no-prose")
            _make_skill(awesome, ".repos/pstack", "skills", "poteto-mode")
            (awesome / ".repos/pstack/skills/no-prose/SKILL.md").write_text(
                "---\nname: no-prose\n---\n"
                "Follow [Eval](../poteto-mode/playbooks/eval.md).\n",
                encoding="utf-8",
            )
            proc = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertEqual(len(payload["closure_errors"]), 1, payload["closure_errors"])
            err = payload["closure_errors"][0]
            self.assertIn("../poteto-mode/playbooks/deleted.md", err)
            self.assertNotIn("../poteto-mode/playbooks/eval.md", err)

    def test_redundant_closure_waiver_fails_when_sibling_is_included_and_target_exists(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = _write_manifest(
                root,
                """\
schema_version: 1
sources:
  pstack:
    repo: backnotprop/pstack
    branch: main
    skill_root: skills
    install_source: backnotprop/pstack
    include:
      no-prose: "Audit agent-facing prose."
      poteto-mode: "Now included."
    exclude: {}
    closure_waivers:
      no-prose:
        ../poteto-mode/playbooks/eval.md: "Previously excluded, now included."
""",
            )
            awesome = root / "awesome-skills"
            _make_skill(awesome, ".repos/pstack", "skills", "no-prose")
            _make_skill(awesome, ".repos/pstack", "skills", "poteto-mode")
            target = awesome / ".repos/pstack/skills/poteto-mode/playbooks/eval.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# Eval playbook\n", encoding="utf-8")
            (awesome / ".repos/pstack/skills/no-prose/SKILL.md").write_text(
                "---\nname: no-prose\n---\n"
                "Follow [Eval](../poteto-mode/playbooks/eval.md).\n",
                encoding="utf-8",
            )
            proc = self.run_cli(
                "--manifest",
                str(manifest),
                "--awesome-skills-dir",
                str(awesome),
                "--check-upstream",
                "--json",
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(len(payload["closure_errors"]), 1, payload["closure_errors"])
            err = payload["closure_errors"][0]
            self.assertIn(
                "sources.pstack.closure_waivers.no-prose (../poteto-mode/playbooks/eval.md)",
                err,
            )
            self.assertIn("redundant/unnecessary closure waiver", err)

    def test_validate_manifest_rejects_path_traversal_or_separator_source_names(
        self,
    ) -> None:
        for bad_name in ("..", ".", "foo/bar", "foo\\bar"):
            with self.subTest(source_name=bad_name), tempfile.TemporaryDirectory() as tmp:
                manifest = _write_manifest(
                    Path(tmp),
                    f"""\
schema_version: 1
sources:
  {json.dumps(bad_name)}:
    repo: example/alpha
    branch: main
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: "Used."
    exclude: {{}}
""",
                )
                proc = self.run_cli("--manifest", str(manifest))
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("invalid source key", proc.stderr)

    def test_clone_upstream_requires_dest(self) -> None:
        missing_dest = self.run_cli("clone-upstream")
        self.assertEqual(missing_dest.returncode, 2)
        self.assertIn("--dest", missing_dest.stderr)

    def test_closure_waivers_reject_excluded_skill_wildcards_and_empty_reason(
        self,
    ) -> None:
        cases = [
            (
                "excluded skill",
                """\
    closure_waivers:
      drop-one:
        ../other/file.md: "Not allowed for excluded skill."
""",
                "only allowed for included skills",
            ),
            (
                "wildcard ref",
                """\
    closure_waivers:
      keep-one:
        ../drop-one/*: "Wildcards forbidden."
""",
                "no wildcards or traversal",
            ),
            (
                "empty reason",
                """\
    closure_waivers:
      keep-one:
        ../drop-one/playbooks/eval.md: ""
""",
                "must have a non-empty reason",
            ),
        ]
        for label, waiver_block, expected in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                manifest = _write_manifest(
                    Path(tmp),
                    """\
schema_version: 1
sources:
  alpha:
    repo: example/alpha
    branch: main
    skill_root: skills
    install_source: example/alpha
    include:
      keep-one: "Used."
    exclude:
      drop-one: "Excluded."
"""
                    + waiver_block,
                )
                proc = self.run_cli("--manifest", str(manifest))
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn(expected, proc.stderr)

    def test_gate_rejects_the_tokens_the_cli_rejects(self) -> None:
        manifests = {
            "install_source": VALID_MANIFEST.replace(
                "install_source: example/alpha", 'install_source: "bad source"'),
            "skill name": VALID_MANIFEST.replace(
                'keep-one: "Used in Semi-Auto mode."', '"bad name": "Used in Semi-Auto mode."'),
        }
        for token, content in manifests.items():
            with self.subTest(token=token), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "catalog").mkdir()
                manifest = _write_manifest(root / "catalog", content)
                cli = self.run_cli("--manifest", str(manifest))
                self.assertEqual(cli.returncode, 2, cli.stdout + cli.stderr)
                self.assertIn(f"invalid {token} token", cli.stderr)
                result = ces.run(ces.CheckContext(root))
                self.assertEqual((result.status, len(result.lines)), ("FAIL", 1), result)
                self.assertIn(f"render-install: invalid {token} token", result.lines[0])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "catalog").mkdir()
            _write_manifest(root / "catalog", VALID_MANIFEST)
            self.assertEqual(ces.run(ces.CheckContext(root)).status, "PASS")

    def test_render_install_rejects_unsupported_agent(self) -> None:
        proc = self.run_cli("render-install", "--agent", "omp")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unsupported agent", proc.stderr)


if __name__ == "__main__":
    unittest.main()
