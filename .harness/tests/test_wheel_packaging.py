"""Automated proof that built wheels contain hoa_cli and ZERO .harness/ entries.

Verifies both static `pyproject.toml` wheel configuration (`packages = ["src/hoa_cli"]`
and public PyPI `[[tool.uv.index]]`) and a real wheel built via `uv build --wheel`
(offline-capable using cached build backend), inspecting every ZIP member to prove
`.harness/` and non-package directories are never packaged into shipped wheels.
"""

from __future__ import annotations

import os
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib.proc import run_cmd  # noqa: E402


class WheelPackagingExclusionTests(unittest.TestCase):
    def test_pyproject_allowlists_hoa_cli_and_pins_public_pypi(self) -> None:
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        wheel_cfg = (
            data.get("tool", {})
            .get("hatch", {})
            .get("build", {})
            .get("targets", {})
            .get("wheel", {})
        )
        self.assertEqual(wheel_cfg.get("packages"), ["src/hoa_cli"])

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

    def test_built_wheel_contains_hoa_cli_and_zero_harness_entries(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-wheel-proof-") as tmp:
            out_dir = Path(tmp)
            outcome = run_cmd(
                ["uv", "build", "--wheel", "--out-dir", str(out_dir)],
                cwd=REPO_ROOT,
                timeout=120.0,
            )
            self.assertEqual(
                outcome.returncode,
                0,
                f"uv build --wheel failed:\n{outcome.stdout}\n{outcome.stderr}",
            )
            wheels = sorted(out_dir.glob("*.whl"))
            self.assertEqual(len(wheels), 1, f"expected 1 wheel, found: {wheels}")
            with zipfile.ZipFile(wheels[0]) as zf:
                names = zf.namelist()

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
        ):
            self.assertIn(
                required_data,
                names,
                f"expected bundled data file {required_data!r} in wheel",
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
            if name.startswith(
                ("tests/", "skills/", "hermes-skills/", "unfettered-skills/", "evals/")
            )
        ]
        self.assertEqual(
            leaked_dirs,
            [],
            f"wheel must not leak non-package repo directories: {leaked_dirs}",
        )


if __name__ == "__main__":
    unittest.main()
