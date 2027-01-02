"""Check package exclusions and offline personal init from an sdist-built wheel."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
PERSONAL_SKILLS_DATA = "hoa_cli/data/personal-skills/"
CANONICAL_BASE = (
    "north-star",
    "define-goal",
    "gdd",
    "gdd-pr-land",  # gdd's declared dependency
    "hoa-skill-create",
    "spec-convergence",
    "verification-probes",
)
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib.proc import run_cmd  # noqa: E402


class WheelPackagingExclusionTests(unittest.TestCase):
    def test_pyproject_pins_public_pypi(self) -> None:
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        indexes = data.get("tool", {}).get("uv", {}).get("index", [])
        self.assertTrue(
            any(
                isinstance(idx, dict)
                and idx.get("url") == "https://pypi.org/simple"
                and idx.get("default") is True
                for idx in indexes
            ),
            f"pyproject.toml must pin public PyPI as default [[tool.uv.index]]; got {indexes!r}",
        )

    def test_built_wheel_exclusions_and_standalone_personal_init(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-wheel-proof-") as tmp:
            work_dir = Path(tmp)
            out_dir = work_dir / "dist"
            outcome = run_cmd(
                ["uv", "build", "--out-dir", str(out_dir)],
                cwd=REPO_ROOT,
                timeout=120.0,
            )
            self.assertEqual(
                outcome.returncode,
                0,
                f"uv build failed:\n{outcome.stdout}\n{outcome.stderr}",
            )
            wheels = sorted(out_dir.glob("*.whl"))
            self.assertEqual(len(wheels), 1, f"expected 1 wheel, found: {wheels}")
            with zipfile.ZipFile(wheels[0]) as zf:
                self._assert_wheel_contents(zf.namelist())

            target = work_dir / "installed"
            outcome = run_cmd(
                [
                    "uv",
                    "pip",
                    "install",
                    "--offline",
                    "--no-deps",
                    "--python",
                    sys.executable,
                    "--target",
                    str(target),
                    str(wheels[0]),
                ],
                cwd=work_dir,
                timeout=15.0,
            )
            self.assertEqual(outcome.returncode, 0, outcome.stdout + outcome.stderr)
            # Use the wheel's code and the harness environment's locked dependencies.
            outcome = run_cmd(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    "import os, sys; os.environ.pop('HOA_PERSONAL_SOURCE', None); "
                    "sys.path.insert(0, sys.argv.pop(1)); "
                    "from hoa_cli.cli import main; raise SystemExit(main())",
                    str(target),
                    "personal",
                    "init",
                    "--name",
                    "workspace-entry",
                    "--dest",
                    "output",
                    "--json",
                ],
                cwd=work_dir,
                timeout=15.0,
            )
            self.assertEqual(outcome.returncode, 0, outcome.stdout + outcome.stderr)
            self.assertEqual(
                Path(json.loads(outcome.stdout)["source"]),
                (target / PERSONAL_SKILLS_DATA).resolve(),
            )
            output = work_dir / "output"
            self.assertEqual(
                {p.parent.name for p in output.glob("*/SKILL.md")},
                {*CANONICAL_BASE, "workspace-entry"},
            )
            for name in CANONICAL_BASE:
                # By manifest: a moved package can leave its old folder behind.
                found = sorted((REPO_ROOT / "skills").glob(f"*/{name}/SKILL.md"))
                self.assertEqual(len(found), 1, f"{name}: {found}")
                for filename in ("SKILL.md", "skill-dependencies.toml"):
                    self.assertEqual(
                        (output / name / filename).read_bytes(),
                        (found[0].parent / filename).read_bytes(),
                        f"{name}/{filename}",
                    )
            rule = (REPO_ROOT / ".harness/shared/native-validation.md").read_bytes()
            for name in ("gdd", "verification-probes"):
                installed_rule = output / name / "references/native-validation.md"
                self.assertEqual(installed_rule.read_bytes(), rule, name)

    def _assert_wheel_contents(self, names: list[str]) -> None:
        self.assertTrue(names, "built wheel is empty")
        self.assertTrue(
            any(name.startswith("hoa_cli/") and name.endswith(".py") for name in names),
            f"expected hoa_cli Python modules in wheel, got: {names[:15]}",
        )
        for required_data in (
            "hoa_cli/data/presets.json",
            "hoa_cli/data/mining.json",
            "hoa_cli/data/external-skills.yaml",
            "hoa_cli/data/stacks/dotnet.md",
            "hoa_cli/data/stacks/elixir.md",
            "hoa_cli/data/stacks/go.md",
            "hoa_cli/data/stacks/k8s-win.md",
            "hoa_cli/data/stacks/python.md",
            "hoa_cli/data/stacks/rust.md",
            "hoa_cli/data/stacks/typescript.md",
            PERSONAL_SKILLS_DATA + "gdd/scripts/agent_run.py",
            PERSONAL_SKILLS_DATA + "gdd/references/native-validation.md",
            PERSONAL_SKILLS_DATA + "gdd-pr-land/scripts/pr-merge-check.py",
            PERSONAL_SKILLS_DATA + "verification-probes/scripts/mutation_check.py",
            PERSONAL_SKILLS_DATA
            + "verification-probes/references/native-validation.md",
        ):
            self.assertIn(
                required_data,
                names,
                f"expected bundled data file {required_data!r} in wheel",
            )
        self.assertEqual(
            {
                name.removeprefix(PERSONAL_SKILLS_DATA).split("/", 1)[0]
                for name in names
                if name.startswith(PERSONAL_SKILLS_DATA)
            },
            set(CANONICAL_BASE),
        )
        harness_entries = [
            name
            for name in names
            if name.startswith(".harness/")
            or "/.harness/" in name
            or name == ".harness"
        ]
        self.assertEqual(
            harness_entries,
            [],
            f"wheel must contain zero .harness/ entries, found: {harness_entries}",
        )
        leaked_dirs = [
            name
            for name in names
            if (
                not name.startswith("hoa_cli/")
                and not name.split("/", 1)[0].endswith(".dist-info")
            )
            or "tests" in name.split("/")
        ]
        self.assertEqual(
            leaked_dirs,
            [],
            f"wheel must not leak non-package repo directories: {leaked_dirs}",
        )


if __name__ == "__main__":
    unittest.main()
