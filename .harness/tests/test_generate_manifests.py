"""Tests for `.harness/generate_manifests.py` and generated multi-harness manifests."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import generate_manifests  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
from lib.result import CheckContext  # noqa: E402

RAW_SKILL_URL_RE = re.compile(
    r"https://raw\.githubusercontent\.com/wxxb789/hoa/main/([^)\s]+)"
)


def _write_minimal_repo(tmp: Path, *, version: str = "0.2.3") -> None:
    (tmp / "pyproject.toml").write_text(
        f'[project]\nname = "hoa-cli"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (tmp / "skills" / "engineering" / "alpha-tool").mkdir(parents=True)
    (tmp / "skills" / "engineering" / "alpha-tool" / "SKILL.md").write_text(
        "---\n"
        "name: alpha-tool\n"
        "description: Run alpha verification.\n"
        "metadata:\n"
        '  revision: "1"\n'
        '  kind: "entry"\n'
        '  areas: "software-development"\n'
        '  targets: "runtime-agnostic"\n'
        '  summary: "run alpha verification"\n'
        "---\n\n# Alpha\n",
        encoding="utf-8",
    )
    (tmp / "skills" / "productivity" / "hidden-tool").mkdir(parents=True)
    (tmp / "skills" / "productivity" / "hidden-tool" / "SKILL.md").write_text(
        "---\n"
        "name: hidden-tool\n"
        "description: Hidden helper.\n"
        "disable-model-invocation: true\n"
        "metadata:\n"
        '  revision: "1"\n'
        '  kind: "mechanism"\n'
        '  areas: "work-management"\n'
        '  targets: "runtime-agnostic"\n'
        '  summary: "hidden helper"\n'
        "---\n\n# Hidden\n",
        encoding="utf-8",
    )
    # Plant hermes-skills/ and unfettered-skills/ to prove they never leak.
    for private_root, skill_name in (
        ("hermes-skills", "hermes-secret-op"),
        ("unfettered-skills", "unfettered-candidate"),
    ):
        d = tmp / private_root / skill_name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {skill_name}\ndescription: Private.\n---\n",
            encoding="utf-8",
        )


class GenerateManifestsTests(unittest.TestCase):
    def test_determinism_and_drift_detection_on_every_generated_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-manifests-") as tmp_str:
            tmp = Path(tmp_str)
            _write_minimal_repo(tmp)

            first = generate_manifests.render_all(tmp)
            second = generate_manifests.render_all(tmp)
            self.assertEqual(first, second)

            self.assertEqual(generate_manifests.main(["--root", str(tmp)]), 0)
            self.assertEqual(generate_manifests.main(["--root", str(tmp), "--check"]), 0)
            res = generate_manifests.run(CheckContext(tmp))
            self.assertEqual(res.status, "PASS")

            # Mutate each generated file one by one and confirm --check & run() fail.
            for rel_path, original in first.items():
                target = tmp / rel_path
                target.write_text(original + "\n<!-- drift -->\n", encoding="utf-8")
                try:
                    self.assertEqual(
                        generate_manifests.main(["--root", str(tmp), "--check"]),
                        1,
                        f"--check failed to catch drift in {rel_path}",
                    )
                    drift_res = generate_manifests.run(CheckContext(tmp))
                    self.assertEqual(drift_res.status, "FAIL")
                    self.assertTrue(
                        any(rel_path in d for d in drift_res.lines),
                        f"expected {rel_path} in drift lines: {drift_res.lines}",
                    )
                finally:
                    target.write_text(original, encoding="utf-8")

            # Removing a generated file also fails --check.
            gemini_path = tmp / "gemini-extension.json"
            saved = gemini_path.read_text(encoding="utf-8")
            gemini_path.unlink()
            try:
                self.assertEqual(
                    generate_manifests.main(["--root", str(tmp), "--check"]), 1
                )
            finally:
                gemini_path.write_text(saved, encoding="utf-8")

    def test_hermes_and_unfettered_never_leak_and_hidden_omitted_from_llms_txt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-manifests-iso-") as tmp_str:
            tmp = Path(tmp_str)
            _write_minimal_repo(tmp)
            outputs = generate_manifests.render_all(tmp)

            for rel_path, content in outputs.items():
                self.assertNotIn("hermes-secret-op", content, rel_path)
                self.assertNotIn("unfettered-candidate", content, rel_path)
                self.assertNotIn("hermes-skills", content, rel_path)
                self.assertNotIn("unfettered-skills", content, rel_path)

            llms = outputs["llms.txt"]
            self.assertIn("alpha-tool", llms)
            self.assertNotIn("hidden-tool", llms)

    def test_repo_manifests_are_valid_in_sync_and_match_version(self) -> None:
        self.assertEqual(generate_manifests.check_drift(REPO_ROOT), [])

        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        expected_version = pyproject["project"]["version"]

        json_manifests = (
            ".claude-plugin/plugin.json",
            ".claude-plugin/marketplace.json",
            ".cursor-plugin/plugin.json",
            ".cursor-plugin/marketplace.json",
            ".codex-plugin/plugin.json",
            ".agents/plugins/marketplace.json",
            "gemini-extension.json",
            "package.json",
        )
        parsed: dict[str, dict[str, Any]] = {}
        for rel in json_manifests:
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), f"missing generated manifest: {rel}")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict, rel)
            parsed[rel] = data

        # Version parity across every manifest that declares a version.
        for rel in (
            ".claude-plugin/plugin.json",
            ".cursor-plugin/plugin.json",
            ".codex-plugin/plugin.json",
            "gemini-extension.json",
            "package.json",
        ):
            self.assertEqual(parsed[rel]["version"], expected_version, rel)
        self.assertEqual(
            parsed[".cursor-plugin/marketplace.json"]["metadata"]["version"],
            expected_version,
        )
        for entry in parsed[".claude-plugin/marketplace.json"]["plugins"]:
            if "version" in entry:
                self.assertEqual(entry["version"], expected_version, entry["name"])

        # Opt-in category packs present in Claude and Cursor marketplaces.
        expected_packs = {
            "hoa",
            "hoa-engineering",
            "hoa-productivity",
            "hoa-research-writing",
            "hoa-skill-authoring",
        }
        self.assertEqual(
            {p["name"] for p in parsed[".claude-plugin/marketplace.json"]["plugins"]},
            expected_packs,
        )
        self.assertEqual(
            {p["name"] for p in parsed[".cursor-plugin/marketplace.json"]["plugins"]},
            expected_packs,
        )

        # Every declared skill path resolves to an existing skills/<cat>/<name>/SKILL.md.
        for rel in (
            ".claude-plugin/plugin.json",
            ".cursor-plugin/plugin.json",
            ".codex-plugin/plugin.json",
        ):
            skill_paths = parsed[rel]["skills"]
            self.assertTrue(skill_paths, f"empty skills array in {rel}")
            for sp in skill_paths:
                self.assertTrue(sp.startswith("./skills/"), f"{rel}: {sp}")
                self.assertNotIn("hermes-skills", sp)
                self.assertNotIn("unfettered-skills", sp)
                skill_md = REPO_ROOT / sp.removeprefix("./") / "SKILL.md"
                self.assertTrue(
                    skill_md.is_file(), f"{rel} references missing {skill_md}"
                )

        # Zero-overhead Gemini CLI guarantee: no contextFileName and no root GEMINI.md.
        self.assertNotIn("contextFileName", parsed["gemini-extension.json"])
        self.assertFalse((REPO_ROOT / "GEMINI.md").exists())

        # Pi / OMP package.json: private, zero dependencies, valid category dirs.
        pkg = parsed["package.json"]
        self.assertIs(pkg.get("private"), True)
        self.assertNotIn("dependencies", pkg)
        self.assertNotIn("devDependencies", pkg)
        for pdir in pkg["pi"]["skills"]:
            self.assertTrue((REPO_ROOT / pdir.removeprefix("./")).is_dir(), pdir)

        # llms.txt: every linked repo path exists; zero hermes-skills or unfettered-skills.
        llms_text = (REPO_ROOT / "llms.txt").read_text(encoding="utf-8")
        self.assertNotIn("hermes-skills/", llms_text)
        self.assertNotIn("unfettered-skills/", llms_text)
        linked_paths = RAW_SKILL_URL_RE.findall(llms_text)
        self.assertTrue(linked_paths, "llms.txt contains no raw repo links")
        for rel_target in linked_paths:
            self.assertTrue(
                (REPO_ROOT / rel_target).is_file(),
                f"llms.txt links to missing file: {rel_target}",
            )


if __name__ == "__main__":
    unittest.main()
