"""Tests for `.harness/generate_manifests.py` and generated multi-harness manifests."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import tomllib
import unittest
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import generate_index  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
import generate_manifests  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
from checks import (  # noqa: E402
    check_contract_graph,
    check_frontmatter,
    check_skill_hygiene,
)
from lib.result import CheckContext  # noqa: E402
from lib.skill_metadata import CATEGORIES  # noqa: E402

CATEGORY, OTHER_CATEGORY = CATEGORIES[:2]
RAW_SKILL_URL_RE = re.compile(
    r"https://raw\.githubusercontent\.com/wxxb789/hoa/main/([^)\s]+)"
)


def _write_minimal_repo(tmp: Path, *, version: str = "0.2.3") -> None:
    (tmp / "pyproject.toml").write_text(
        f'[project]\nname = "hoa-cli"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (tmp / "skills" / CATEGORY / "alpha-tool").mkdir(parents=True)
    (tmp / "skills" / CATEGORY / "alpha-tool" / "SKILL.md").write_text(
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
    (tmp / "skills" / OTHER_CATEGORY / "hidden-tool").mkdir(parents=True)
    (tmp / "skills" / OTHER_CATEGORY / "hidden-tool" / "SKILL.md").write_text(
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
    def test_catalog_checks_read_each_skill_once_per_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            _write_minimal_repo(root)
            manifests = (
                root / "skills" / CATEGORY / "alpha-tool/SKILL.md",
                root / "skills" / OTHER_CATEGORY / "hidden-tool/SKILL.md",
            )
            for manifest in manifests:
                manifest.with_name("skill-dependencies.toml").write_text(
                    "dependencies = []\n", encoding="utf-8"
                )
            policy = manifests[1].parent / "agents/openai.yaml"
            policy.parent.mkdir()
            policy.write_text(
                "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
            )
            for folder in generate_index.LIBRARY_FOLDERS:
                (root / folder).mkdir()
                (root / folder / f"example-{folder}.md").write_text(
                    "<!-- index: areas=software-development; targets=repo-only; "
                    'summary="Example artifact" -->\n',
                    encoding="utf-8",
                )
            rows = generate_index.collect(root)
            for lang, filename in (("en", "index.md"), ("zh", "index.zh-CN.md")):
                (root / filename).write_text(
                    generate_index.render(rows, lang, []), encoding="utf-8"
                )
            self.assertEqual(generate_manifests.main(["--root", str(root)]), 0)

            ctx = CheckContext(root)
            reads: Counter[Path] = Counter()
            open_path = Path.open

            def count_skill_reads(path, *args, **kwargs):
                if path.name == "SKILL.md":
                    reads[path] += 1
                return open_path(path, *args, **kwargs)

            with patch.object(Path, "open", count_skill_reads):
                first = ctx.get_frontmatter(manifests[0])
                parsed = ctx.parsed_frontmatter()
                self.assertEqual(set(parsed), set(manifests))
                self.assertIs(parsed[manifests[0]], first)

                for module in (
                    check_frontmatter,
                    check_contract_graph,
                    check_skill_hygiene,
                    generate_index,
                    generate_manifests,
                ):
                    with self.subTest(module=module.__name__):
                        result = module.run(ctx)
                        self.assertEqual(
                            result.status, "PASS", (result.detail, result.lines)
                        )

                for manifest in manifests:
                    self.assertIs(parsed[manifest], ctx.get_frontmatter(manifest))
                self.assertEqual(reads, Counter(manifests))

    def test_determinism_lf_generation_crlf_checkout_parity_and_drift(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-manifests-") as tmp_str:
            tmp = Path(tmp_str)
            _write_minimal_repo(tmp, version="4.5.6")

            first = generate_manifests.render_all(tmp)
            second = generate_manifests.render_all(tmp)
            self.assertEqual(first, second)
            # The package's version file is generated too, so the drift loop below covers it.
            self.assertEqual(
                first["src/hoa_cli/__init__.py"], '__version__ = "4.5.6"\n'
            )

            self.assertEqual(generate_manifests.main(["--root", str(tmp)]), 0)
            # Generation always writes LF bytes without UTF-8 BOM.
            for rel_path in first:
                raw = (tmp / rel_path).read_bytes()
                self.assertNotIn(b"\r\n", raw, f"generator wrote CRLF in {rel_path}")
                self.assertFalse(
                    raw.startswith(b"\xef\xbb\xbf"),
                    f"generator wrote UTF-8 BOM in {rel_path}",
                )

            self.assertEqual(
                generate_manifests.main(["--root", str(tmp), "--check"]), 0
            )
            res = generate_manifests.run(CheckContext(tmp))
            self.assertEqual(res.status, "PASS")

            # Mutate each generated file one by one and confirm --check & run() fail.
            for rel_path, original in first.items():
                target = tmp / rel_path
                target.write_bytes((original + "\n<!-- drift -->\n").encode("utf-8"))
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
                    target.write_bytes(original.encode("utf-8"))

            # Simulate a Windows `core.autocrlf=true` working-tree checkout (CRLF):
            # `--check` and `run()` must tolerate CRLF just like `generate_index.py`
            # (Git index LF enforcement is owned by `.harness/check.py`'s `_check_eol`).
            crlf_rel = ".cursor-plugin/plugin.json"
            crlf_target = tmp / crlf_rel
            saved_bytes = crlf_target.read_bytes()
            crlf_target.write_bytes(saved_bytes.replace(b"\n", b"\r\n"))
            try:
                self.assertEqual(
                    generate_manifests.main(["--root", str(tmp), "--check"]),
                    0,
                    f"--check must tolerate core.autocrlf=true CRLF checkout in {crlf_rel}",
                )
                self.assertEqual(
                    generate_manifests.run(CheckContext(tmp)).status, "PASS"
                )
            finally:
                crlf_target.write_bytes(saved_bytes)

            # UTF-8 BOM must still fail --check.
            crlf_target.write_bytes(b"\xef\xbb\xbf" + saved_bytes)
            try:
                self.assertEqual(
                    generate_manifests.main(["--root", str(tmp), "--check"]),
                    1,
                    f"--check failed to reject UTF-8 BOM in {crlf_rel}",
                )
            finally:
                crlf_target.write_bytes(saved_bytes)

            # Invalid UTF-8 bytes must fail cleanly (no uncaught UnicodeDecodeError).
            crlf_target.write_bytes(b"\xff\xfe")
            try:
                self.assertEqual(
                    generate_manifests.main(["--root", str(tmp), "--check"]),
                    1,
                    f"--check failed to reject invalid UTF-8 in {crlf_rel}",
                )
                bad_utf8_res = generate_manifests.run(CheckContext(tmp))
                self.assertEqual(bad_utf8_res.status, "FAIL")
                self.assertTrue(
                    any(crlf_rel in line for line in bad_utf8_res.lines),
                    f"expected {crlf_rel} in drift lines: {bad_utf8_res.lines}",
                )
            finally:
                crlf_target.write_bytes(saved_bytes)

            # Removing a generated file also fails --check.
            pkg_path = tmp / "package.json"
            saved_pkg = pkg_path.read_bytes()
            pkg_path.unlink()
            try:
                self.assertEqual(
                    generate_manifests.main(["--root", str(tmp), "--check"]), 1
                )
            finally:
                pkg_path.write_bytes(saved_pkg)

    def test_llms_txt_and_index_share_one_note_rule(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-manifests-note-") as tmp_str:
            tmp = Path(tmp_str)
            _write_minimal_repo(tmp)
            skill_md = tmp / "skills" / CATEGORY / "alpha-tool/SKILL.md"
            skill_md.write_text(
                skill_md.read_text(encoding="utf-8")
                .replace("Run alpha verification.", "Use when X; not for Y. Then more.")
                .replace('"run alpha verification"', '"  "'),
                encoding="utf-8",
            )
            for package in (f"{CATEGORY}/alpha-tool", f"{OTHER_CATEGORY}/hidden-tool"):
                (tmp / "skills" / package / "skill-dependencies.toml").write_text(
                    "dependencies = []\n", encoding="utf-8"
                )
            with patch.object(generate_index, "LIBRARY_FOLDERS", {}):
                rows = generate_index.collect(tmp)
            note = next(row["note_en"] for row in rows if row["name"] == "alpha-tool")
            self.assertEqual(note, "Use when X; not for Y.")
            self.assertIn(
                f"/skills/{CATEGORY}/alpha-tool/SKILL.md): {note}\n",
                generate_manifests.render_all(tmp)["llms.txt"],
            )

    def test_hermes_and_unfettered_never_leak_and_hidden_omitted_from_llms_txt(
        self,
    ) -> None:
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

    def test_repo_manifests_match_schemas_and_resolve_every_path(self) -> None:
        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        expected_version = pyproject["project"]["version"]

        json_manifests = (
            ".claude-plugin/marketplace.json",
            ".cursor-plugin/plugin.json",
            ".cursor-plugin/marketplace.json",
            ".codex-plugin/plugin.json",
            ".agents/plugins/marketplace.json",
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
            ".cursor-plugin/plugin.json",
            ".codex-plugin/plugin.json",
            "package.json",
        ):
            self.assertEqual(parsed[rel]["version"], expected_version, rel)
        self.assertEqual(
            parsed[".cursor-plugin/marketplace.json"]["metadata"]["version"],
            expected_version,
        )

        # Claude Code marketplace: full catalog + one opt-in pack per category, all scoped under
        # ./skills so repo-only agents/skill-scout.md is never auto-discovered.
        self.assertFalse((REPO_ROOT / ".claude-plugin" / "plugin.json").exists())
        claude_marketplace = parsed[".claude-plugin/marketplace.json"]
        claude_plugins = claude_marketplace["plugins"]
        pack_names = {p["name"] for p in claude_plugins}
        self.assertEqual(pack_names, {"hoa", *(f"hoa-{c}" for c in CATEGORIES)})
        # Former pack names stay listed as removed; the map is append-only.
        renames = claude_marketplace["renames"]
        for former in (
            "hoa-gdd",
            "hoa-engineering",
            "hoa-productivity",
            "hoa-skill-authoring",
        ):
            self.assertIsNone(renames[former], former)
        self.assertEqual(pack_names & renames.keys(), set())
        for entry in claude_plugins:
            self.assertEqual(entry["version"], expected_version, entry["name"])
            source = entry["source"]
            self.assertTrue(source.startswith("./skills"), f"{entry['name']}: {source}")
            source_dir = REPO_ROOT / source.removeprefix("./")
            self.assertTrue(source_dir.is_dir(), f"missing source dir: {source_dir}")
            for sp in entry["skills"]:
                self.assertTrue(sp.startswith("./"), f"{entry['name']}: {sp}")
                skill_md = source_dir / sp.removeprefix("./") / "SKILL.md"
                self.assertTrue(skill_md.is_file(), f"missing skill: {skill_md}")

        # Cursor plugin & marketplace schema invariants:
        # 1) author allows only name/email (never url — additionalProperties: false)
        # 2) every marketplace entry's source dir contains <source>/.cursor-plugin/plugin.json
        cursor_author = parsed[".cursor-plugin/plugin.json"]["author"]
        self.assertEqual(set(cursor_author.keys()), {"name"})
        cursor_entries = parsed[".cursor-plugin/marketplace.json"]["plugins"]
        self.assertEqual([p["name"] for p in cursor_entries], ["hoa"])
        for entry in cursor_entries:
            src_dir = REPO_ROOT / entry["source"].removeprefix("./")
            self.assertTrue(
                (src_dir / ".cursor-plugin" / "plugin.json").is_file(),
                f"Cursor marketplace entry {entry['name']} missing .cursor-plugin/plugin.json",
            )

        # Codex plugin: no unrecognized supportURL in interface.
        codex_iface = parsed[".codex-plugin/plugin.json"]["interface"]
        self.assertNotIn("supportURL", codex_iface)

        # Every declared skill path in Cursor & Codex manifests resolves to skills/<cat>/<name>/SKILL.md.
        for rel in (".cursor-plugin/plugin.json", ".codex-plugin/plugin.json"):
            skill_paths = parsed[rel]["skills"]
            self.assertTrue(skill_paths, f"empty skills array in {rel}")
            for sp in skill_paths:
                self.assertTrue(sp.startswith("./skills/"), f"{rel}: {sp}")
                skill_md = REPO_ROOT / sp.removeprefix("./") / "SKILL.md"
                self.assertTrue(
                    skill_md.is_file(), f"{rel} references missing {skill_md}"
                )

        # Zero-overhead Gemini CLI guarantee: no broken gemini-extension.json and no root GEMINI.md.
        self.assertFalse((REPO_ROOT / "gemini-extension.json").exists())
        self.assertFalse((REPO_ROOT / "GEMINI.md").exists())

        # Pi / OMP package.json: private, zero dependencies, valid category dirs.
        pkg = parsed["package.json"]
        self.assertIs(pkg.get("private"), True)
        self.assertNotIn("dependencies", pkg)
        self.assertNotIn("devDependencies", pkg)
        for pdir in pkg["pi"]["skills"]:
            self.assertTrue((REPO_ROOT / pdir.removeprefix("./")).is_dir(), pdir)

        # llms.txt: every linked repo path exists.
        llms_text = (REPO_ROOT / "llms.txt").read_text(encoding="utf-8")
        linked_paths = RAW_SKILL_URL_RE.findall(llms_text)
        self.assertTrue(linked_paths, "llms.txt contains no raw repo links")
        for rel_target in linked_paths:
            self.assertTrue(
                (REPO_ROOT / rel_target).is_file(),
                f"llms.txt links to missing file: {rel_target}",
            )


@pytest.mark.parametrize(
    ("renames", "error"),
    [
        pytest.param({"a": "b", "b": None}, None, id="chain-to-removal"),
        pytest.param({"a": "b", "b": f"hoa-{CATEGORY}"}, None, id="chain-to-pack"),
        pytest.param({"a": "b", "b": "a"}, "a -> b -> a", id="cycle"),
        pytest.param({"a": "b", "b": "gone"}, "a -> b -> gone", id="dangling"),
        pytest.param({f"hoa-{CATEGORY}": None}, f"hoa-{CATEGORY}", id="still-emitted"),
    ],
)
def test_pack_renames_must_lead_to_removal_or_an_emitted_pack(
    renames: dict[str, str | None],
    error: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_minimal_repo(tmp_path)
    monkeypatch.setattr(generate_manifests, "PACK_RENAMES", renames)
    code = generate_manifests.main(["--root", str(tmp_path)])
    if error is None:
        assert code == 0
        marketplace = tmp_path / ".claude-plugin/marketplace.json"
        assert json.loads(marketplace.read_text(encoding="utf-8"))["renames"] == renames
    else:
        assert code == 1
        assert error in capsys.readouterr().err


if __name__ == "__main__":
    unittest.main()
