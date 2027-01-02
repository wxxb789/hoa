"""Real-YAML CI parity: every check group runs in CI exactly once, and workflow hygiene holds."""

from __future__ import annotations

import os
import re
import shlex
import sys
import tomllib
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

TESTS_DIR = Path(os.path.realpath(__file__)).parent
HARNESS_DIR = TESTS_DIR.parent
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import check as check_runner  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]

GATE_PREFIX = ["uv", "run", "--locked", "python", ".harness/check.py"]
# Jobs that must run on every push and pull request.
REQUIRED_JOBS = ("test", "windows-cli", "gdd-observer", "gdd-runner")
EXPECTED_WORKFLOW_FILES = ["ci.yml", "external-skills-drift.yml", "release.yml"]
SHA_PIN_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _pytest_env_overrides(scope: str, env: object) -> list[str]:
    """A `PYTEST_*` variable in CI would change which tests run without touching the gate."""
    if not isinstance(env, dict):
        return []
    return [
        f"{scope} sets pytest override {key!r}"
        for key in env
        if str(key).upper().startswith("PYTEST_")
    ]


def _validate_ci_workflow(
    workflow: Mapping[Any, object],
    known_groups: tuple[str, ...],
    default_groups: tuple[str, ...],
) -> list[str]:
    """Each check group runs in exactly one unconditional step, and no failure is masked."""
    problems: list[str] = []
    # YAML 1.1 loads the bare `on:` key as boolean True.
    triggers = workflow.get("on", workflow.get(True))
    if not isinstance(triggers, dict):
        problems.append("ci.yml missing 'on' trigger mapping")
    else:
        for name in ("push", "pull_request"):
            trigger = triggers.get(name)
            if isinstance(trigger, dict) and (
                "paths" in trigger or "paths-ignore" in trigger
            ):
                problems.append(
                    f"ci.yml {name} must not set paths/paths-ignore "
                    "(required checks would never report)"
                )
    problems.extend(_pytest_env_overrides("ci.yml env", workflow.get("env")))
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict):
        return [*problems, "ci.yml has no jobs mapping"]
    missing = [name for name in REQUIRED_JOBS if name not in jobs]
    if missing:
        problems.append(f"missing required CI jobs: {missing}")
    runs: dict[str, list[str]] = {group: [] for group in known_groups}
    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            problems.append(f"job {job_name!r} is not a mapping")
            continue
        if "continue-on-error" in job:
            problems.append(f"job {job_name!r} sets continue-on-error")
        problems.extend(_pytest_env_overrides(f"job {job_name!r} env", job.get("env")))
        for idx, step in enumerate(job.get("steps") or []):
            where = f"{job_name}.steps[{idx}]"
            if not isinstance(step, dict):
                problems.append(f"{where} is not a mapping")
                continue
            if "continue-on-error" in step:
                problems.append(f"{where} sets continue-on-error")
            problems.extend(_pytest_env_overrides(f"{where} env", step.get("env")))
            command = step.get("run")
            if not isinstance(command, str):
                continue
            tokens = shlex.split(command)
            if tokens[: len(GATE_PREFIX)] != GATE_PREFIX:
                continue
            args = tokens[len(GATE_PREFIX) :]
            if not args:
                groups = default_groups
            elif len(args) == 2 and args[0] == "--group" and args[1] in known_groups:
                groups = (args[1],)
            else:
                problems.append(f"{where} passes unexpected check.py arguments: {args}")
                continue
            # Opt-in jobs and steps (for example the dispatch-only macOS run) add no coverage.
            if "if" not in job and "if" not in step:
                for group in groups:
                    runs[group].append(where)
    for group, where in runs.items():
        if len(where) != 1:
            problems.append(
                f"group {group!r} must run in exactly one unconditional CI step, got {where}"
            )
    return problems


def _validate_workflow_hygiene(
    wf_name: str,
    workflow: Mapping[str, object],
) -> list[str]:
    problems: list[str] = []
    if workflow.get("permissions") != {"contents": "read"}:
        problems.append(
            f"{wf_name} top-level permissions must be {{'contents': 'read'}}, got {workflow.get('permissions')!r}"
        )
    concurrency = workflow.get("concurrency")
    if not isinstance(concurrency, dict):
        problems.append(f"{wf_name} missing top-level concurrency mapping")
    else:
        group = concurrency.get("group")
        if not isinstance(group, str) or not group.strip():
            problems.append(f"{wf_name} concurrency.group must be a non-empty string")
        elif "github.job" in group:
            problems.append(
                f"{wf_name} concurrency.group must not reference github.job"
            )
        cancel = concurrency.get("cancel-in-progress")
        if wf_name == "ci.yml":
            if cancel != "${{ github.event_name == 'pull_request' }}":
                problems.append(
                    f"{wf_name} concurrency.cancel-in-progress must guard pull_request only, got {cancel!r}"
                )
    jobs = workflow.get("jobs")
    if isinstance(jobs, dict):
        for job_name, job in jobs.items():
            if not isinstance(job, dict):
                continue
            timeout = job.get("timeout-minutes")
            if (
                isinstance(timeout, bool)
                or not isinstance(timeout, int)
                or timeout <= 0
            ):
                problems.append(
                    f"{wf_name}:{job_name} missing positive integer timeout-minutes"
                )
            for idx, step in enumerate(job.get("steps") or []):
                if not isinstance(step, dict):
                    continue
                uses = step.get("uses")
                if isinstance(uses, str) and uses.startswith("astral-sh/setup-uv@"):
                    with_cfg = step.get("with")
                    if not isinstance(with_cfg, dict):
                        problems.append(
                            f"{wf_name}:{job_name}.steps[{idx}] setup-uv missing with mapping"
                        )
                        continue
                    if with_cfg.get("enable-cache") is not True:
                        problems.append(
                            f"{wf_name}:{job_name}.steps[{idx}] setup-uv must set enable-cache: true"
                        )
                    if with_cfg.get("cache-dependency-glob") != "uv.lock":
                        problems.append(
                            f"{wf_name}:{job_name}.steps[{idx}] setup-uv must set cache-dependency-glob: uv.lock"
                        )
    return problems


class CiParityTests(unittest.TestCase):
    def _load_real_ci(self) -> dict[Any, Any]:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        real_wf = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertIsInstance(real_wf, dict)
        return real_wf

    def test_real_ci_workflow_matches_contract(self) -> None:
        checks = check_runner.DEFAULT_CHECKS
        problems = _validate_ci_workflow(
            self._load_real_ci(),
            check_runner._known_groups(checks),
            check_runner._default_groups(checks),
        )
        self.assertEqual(problems, [])

    def test_native_parser_pin_matches_the_ci_launcher(self) -> None:
        real_wf = self._load_real_ci()
        manifest_path = HARNESS_DIR / "pep723-native" / "Cargo.toml"
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        crate_pin = manifest["dependencies"]["uv-scripts"]
        for job in ("test", "windows-cli"):
            with self.subTest(job=job):
                [setup] = [
                    step
                    for step in real_wf["jobs"][job]["steps"]
                    if step.get("uses", "").startswith("astral-sh/setup-uv@")
                ]
                self.assertEqual(
                    (setup["with"]["version"], crate_pin), ("0.14.0", "=0.0.110")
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


if __name__ == "__main__":
    unittest.main()
