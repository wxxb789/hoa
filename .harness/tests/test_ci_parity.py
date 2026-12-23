from __future__ import annotations

import copy
import os
import sys
import unittest
from pathlib import Path
from typing import Any

import yaml

TESTS_DIR = Path(os.path.realpath(__file__)).parent
HARNESS_DIR = TESTS_DIR.parent
REPO_ROOT = HARNESS_DIR.parent
for _p in (HARNESS_DIR, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import check as check_runner  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
from ci_parity_helpers import (  # noqa: E402
    EXPECTED_PEP723_SETUP,
    EXPECTED_WORKFLOW_FILES,
    SHA_PIN_RE,
    _validate_ci_workflow,
    _validate_workflow_hygiene,
)


class CiParityTests(unittest.TestCase):
    def _load_real_ci(self) -> tuple[dict[str, Any], tuple[str, ...]]:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        real_wf = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertIsInstance(real_wf, dict)
        groups = check_runner._default_groups(check_runner.DEFAULT_CHECKS)
        return real_wf, groups

    def test_real_ci_workflow_matches_contract(self) -> None:
        real_wf, groups = self._load_real_ci()
        self.assertEqual(_validate_ci_workflow(real_wf, groups), [])

    def test_native_parser_must_build_offline_before_the_harness(self) -> None:
        real_wf, groups = self._load_real_ci()
        fetch, build = (" ".join(command) for command in EXPECTED_PEP723_SETUP)
        for job in ("test", "windows-cli"):
            with self.subTest(job=job, case="no-fetch"):
                wf = copy.deepcopy(real_wf)
                steps = wf["jobs"][job]["steps"]
                steps[:] = [step for step in steps if step.get("run") != fetch]
                self.assertIn(
                    "PEP 723 parser offline",
                    " ".join(_validate_ci_workflow(wf, groups)),
                )
            with self.subTest(job=job, case="late-build"):
                wf = copy.deepcopy(real_wf)
                steps = wf["jobs"][job]["steps"]
                idx = next(
                    i for i, step in enumerate(steps) if step.get("run") == build
                )
                steps.append(steps.pop(idx))
                self.assertIn(
                    "PEP 723 parser offline",
                    " ".join(_validate_ci_workflow(wf, groups)),
                )

    def test_workflow_inventory_and_hygiene(self) -> None:
        workflows_dir = REPO_ROOT / ".github" / "workflows"
        workflow_files = sorted(workflows_dir.glob("*.yml"))
        self.assertEqual(
            [p.name for p in workflow_files],
            EXPECTED_WORKFLOW_FILES,
        )
        for wf_path in workflow_files:
            data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            self.assertEqual(_validate_workflow_hygiene(wf_path.name, data), [])

    def test_gdd_runner_harness_group_targets_exist(self) -> None:
        self.assertGreaterEqual(len(check_runner.GDD_RUNNER_PYTEST_TARGETS), 18)
        for rel_path in check_runner.GDD_RUNNER_PYTEST_TARGETS:
            self.assertTrue(
                (REPO_ROOT / rel_path).exists(),
                f"missing GDD_RUNNER_PYTEST_TARGETS path: {rel_path}",
            )

    def test_all_github_workflow_actions_are_sha_pinned(self) -> None:
        workflows_dir = REPO_ROOT / ".github" / "workflows"
        workflow_files = sorted(workflows_dir.glob("*.yml"))
        self.assertTrue(workflow_files, "expected GitHub Actions workflow files")
        unpinned: list[str] = []
        for wf_path in workflow_files:
            data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            jobs = data.get("jobs") or {}
            for job_name, job in jobs.items():
                if not isinstance(job, dict):
                    continue
                for idx, step in enumerate(job.get("steps") or []):
                    if not isinstance(step, dict):
                        continue
                    uses = step.get("uses")
                    if isinstance(uses, str) and not uses.startswith("./"):
                        if not SHA_PIN_RE.match(uses.strip()):
                            unpinned.append(
                                f"{wf_path.name}:{job_name}.steps[{idx}]: {uses}"
                            )
        self.assertEqual(unpinned, [], f"unpinned GitHub Actions: {unpinned}")

    def test_test_job_negative_mutations(self) -> None:
        real_wf, groups = self._load_real_ci()

        # Duplicate gate invocation.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"].append(
            {"run": "uv run --locked python .harness/check.py"}
        )
        self.assertTrue(
            any("duplicate check.py" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Disabled checkout step.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][0]["if"] = "${{ false }}"
        self.assertTrue(
            any("actions/checkout@" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Restated inline check step.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"].append(
            {"run": "python .harness/checks/check_frontmatter.py"}
        )
        self.assertTrue(
            any("non-gate command" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Custom shell override on gate step or job defaults.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][-1]["shell"] = "python {0}"
        self.assertTrue(
            any("custom shell" in p for p in _validate_ci_workflow(wf, groups))
        )

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["defaults"] = {"run": {"shell": "sh"}}
        self.assertTrue(
            any("custom shell" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Disabled job/step and continue-on-error.
        for bad_if in (False, "false", "${{ false }}"):
            wf = copy.deepcopy(real_wf)
            wf["jobs"]["test"]["steps"][-1]["if"] = bad_if
            self.assertTrue(
                any("conditional if" in p for p in _validate_ci_workflow(wf, groups))
            )
            wf = copy.deepcopy(real_wf)
            wf["jobs"]["test"]["if"] = bad_if
            probs = _validate_ci_workflow(wf, groups)
            self.assertTrue(any("disallowed if" in p for p in probs), probs)
            self.assertTrue(any("missing from CI" in p for p in probs), probs)

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["continue-on-error"] = True
        self.assertTrue(
            any("continue-on-error" in p for p in _validate_ci_workflow(wf, groups))
        )

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][-1]["continue-on-error"] = "true"
        self.assertTrue(
            any("continue-on-error" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Partial group coverage fails; clean split passes.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][-1]["run"] = (
            "uv run --locked python .harness/check.py --group core"
        )
        self.assertTrue(
            any("missing from CI" in p for p in _validate_ci_workflow(wf, groups))
        )
        wf["jobs"]["test"]["steps"].append(
            {"run": "uv run --locked python .harness/check.py --group evals"}
        )
        self.assertEqual(_validate_ci_workflow(wf, groups), [])

    def test_observer_and_gdd_runner_negative_mutations(self) -> None:
        real_wf, groups = self._load_real_ci()

        # Restated harness check inside gdd-observer.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-observer"]["steps"].append(
            {"run": "python .harness/checks/check_frontmatter.py"}
        )
        self.assertTrue(
            any(
                "gdd-observer run steps must be exactly" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # Echo replacing `pnpm test` in gdd-observer.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-observer"]["steps"][-1]["run"] = "echo pnpm test"
        self.assertTrue(
            any(
                "gdd-observer run steps must be exactly" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # Echo replacing pytest in gdd-runner.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["run"] = (
            "echo uv run --locked python -m pytest"
        )
        self.assertTrue(
            any(
                "runs unexpected command" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # Raw pytest invocation bypassing .harness/check.py --group gdd-runner fails.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["run"] = (
            "uv run --locked python -m pytest -q skills/gdd/gdd/scripts/tests/test_gdd.py"
        )
        self.assertTrue(
            any(
                "runs unexpected command" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # Appended harness check onto the Linux tmux step.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][2]["run"] += (
            "\npython .harness/checks/check_frontmatter.py\n"
        )
        self.assertTrue(
            any("exact tmux install" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Custom shell override on gdd-runner pytest step.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["shell"] = "true {0}"
        self.assertTrue(
            any("custom shell" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Platform-conditional skip on gdd-runner pytest step.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["if"] = "runner.os == 'Linux'"
        self.assertTrue(
            any(
                "exact tmux install" in p
                or "must have exactly 1 active harness gate step" in p
                for p in _validate_ci_workflow(wf, groups)
            )
        )

        # Direct matrix exclude removing Windows.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["exclude"] = [
            {"os": "windows-latest"}
        ]
        self.assertTrue(
            any("effective matrix os" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Multi-axis Cartesian matrix exclude removing the only Windows row.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["label"] = ["a"]
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["exclude"] = [
            {"os": "windows-latest", "label": "a"}
        ]
        self.assertTrue(
            any("effective matrix os" in p for p in _validate_ci_workflow(wf, groups))
        )

        # PYTEST_ADDOPTS env override at workflow, job, and step levels must fail.
        wf = copy.deepcopy(real_wf)
        wf["env"] = {"PYTEST_ADDOPTS": "--collect-only"}
        self.assertTrue(
            any("disallowed pytest env" in p for p in _validate_ci_workflow(wf, groups))
        )

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["env"] = {"PYTEST_ADDOPTS": "--collect-only"}
        self.assertTrue(
            any("disallowed pytest env" in p for p in _validate_ci_workflow(wf, groups))
        )

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["env"]["PYTEST_ADDOPTS"] = (
            "--collect-only"
        )
        self.assertTrue(
            any("disallowed pytest env" in p for p in _validate_ci_workflow(wf, groups))
        )

        wf = copy.deepcopy(real_wf)
        wf["jobs"]["test"]["steps"][-1]["env"]["PYTEST_ADDOPTS"] = "--collect-only"
        self.assertTrue(
            any("disallowed pytest env" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Matrix `include` adding a row missing `os` must fail.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["label"] = ["a"]
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["include"] = [{"label": "b"}]
        self.assertTrue(
            any("missing valid 'os'" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Subsequent `include` must NOT merge into a previously appended `include` row.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["label"] = ["a"]
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["include"] = [
            {"label": "b"},
            {"label": "b", "os": "ubuntu-latest"},
        ]
        self.assertTrue(
            any("missing valid 'os'" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Sequential non-axis `include` overrides match immutable base rows and pass.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["strategy"]["matrix"]["include"] = [
            {"color": "green"},
            {"color": "pink"},
        ]
        self.assertEqual(_validate_ci_workflow(wf, groups), [])

    def test_optional_dispatch_windows_cli_and_hygiene_negative_mutations(
        self,
    ) -> None:
        real_wf, groups = self._load_real_ci()

        # Dropping timeout-minutes fails hygiene.
        wf = copy.deepcopy(real_wf)
        del wf["jobs"]["test"]["timeout-minutes"]
        self.assertTrue(
            any("timeout-minutes" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Dropping uv cache fails hygiene.
        wf = copy.deepcopy(real_wf)
        del wf["jobs"]["test"]["steps"][1]["with"]["enable-cache"]
        self.assertTrue(
            any("enable-cache" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Adding paths-ignore to pull_request breaks required status check 'test'.
        wf = copy.deepcopy(real_wf)
        wf[True]["pull_request"] = {"paths-ignore": ["docs/**"]}
        self.assertTrue(
            any("paths-ignore" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Switching windows-cli off windows-latest or dropping it fails.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["windows-cli"]["runs-on"] = "ubuntu-latest"
        self.assertTrue(
            any("windows-cli runs-on" in p for p in _validate_ci_workflow(wf, groups))
        )

        wf = copy.deepcopy(real_wf)
        del wf["jobs"]["windows-cli"]
        self.assertTrue(
            any("windows-cli" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Enabling run_macos by default fails.
        wf = copy.deepcopy(real_wf)
        wf[True]["workflow_dispatch"]["inputs"]["run_macos"]["default"] = True
        self.assertTrue(
            any("run_macos" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Ungating gdd-runner-macos fails.
        wf = copy.deepcopy(real_wf)
        del wf["jobs"]["gdd-runner-macos"]["if"]
        self.assertTrue(
            any("gdd-runner-macos" in p for p in _validate_ci_workflow(wf, groups))
        )

        # Ungating gdd-windows-stress fails.
        wf = copy.deepcopy(real_wf)
        del wf["jobs"]["gdd-windows-stress"]["if"]
        self.assertTrue(
            any("gdd-windows-stress" in p for p in _validate_ci_workflow(wf, groups))
        )


if __name__ == "__main__":
    unittest.main()
