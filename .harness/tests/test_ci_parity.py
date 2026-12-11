from __future__ import annotations

import copy
import itertools
import os
import re
import shlex
import sys
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import check as check_runner  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]

EXPECTED_GATE_PREFIX = ["uv", "run", "--locked", "python", ".harness/check.py"]
EXPECTED_GITLEAKS_INSTALL_CMD = [
    "uv",
    "run",
    "--locked",
    "python",
    ".harness/lib/install_gitleaks.py",
]
EXPECTED_MATRIX_OSES = ["ubuntu-latest", "windows-latest"]
EXPECTED_OBSERVER_RUNS = [
    ["pnpm", "install", "--frozen-lockfile"],
    ["pnpm", "run", "typecheck"],
    ["pnpm", "test"],
]
EXPECTED_GDD_RUNNER_PYTEST_PREFIX = ["uv", "run", "--locked", "python", "-m", "pytest"]
ALLOWED_GDD_RUNNER_PYTEST_FLAGS = frozenset({"-q", "--quiet"})
EXPECTED_GDD_RUNNER_SUITES = frozenset(
    {
        "skills/engineering/gdd/scripts/tests/test_agent_run.py",
        "skills/engineering/gdd/scripts/tests/test_agent_run_mechanics.py",
        "skills/engineering/gdd/scripts/tests/test_detach_supervisors.py",
        "skills/engineering/gdd/scripts/tests/test_gdd.py",
        "skills/engineering/gdd/scripts/tests/test_no_window.py",
        "skills/engineering/gdd/scripts/tests/test_paseo_run_python.py",
        "skills/engineering/gdd/scripts/tests/test_orca_run_python.py",
        "skills/engineering/gdd/scripts/tests/test_watch_pr_checks.py",
        "skills/engineering/gdd/scripts/tests/test_route_loading.py",
        "skills/engineering/gdd-route-cc/scripts/tests",
        "skills/engineering/gdd-route-codex/scripts/tests",
        "skills/engineering/gdd-route-copilot/scripts/tests",
        "skills/engineering/gdd-route-dsh/scripts/tests",
        "skills/engineering/gdd-route-omo/scripts/tests",
        "skills/engineering/gdd-route-omp/scripts/tests",
        "skills/engineering/gdd-route-opencode/scripts/tests",
        "skills/engineering/gdd-route-pi/scripts/tests",
    }
)
EXPECTED_LINUX_TMUX_LINES = [
    ["sudo", "apt-get", "update"],
    ["sudo", "apt-get", "install", "-y", "tmux"],
    ["tmux", "-V"],
]
SHA_PIN_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _is_continue_on_error_enabled(value: object) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str) and value.strip().lower() == "false":
        return False
    return True


def _is_disabled_if(value: object) -> bool:
    if value is False:
        return True
    if not isinstance(value, str):
        return False
    cleaned = value.strip().lower()
    if cleaned == "false":
        return True
    if cleaned.startswith("${{") and cleaned.endswith("}}"):
        if cleaned[3:-2].strip() == "false":
            return True
    return False


def _has_custom_shell(mapping: Mapping[str, object]) -> bool:
    if "shell" in mapping and mapping.get("shell") is not None:
        return True
    defaults = mapping.get("defaults")
    if isinstance(defaults, dict):
        run_defaults = defaults.get("run")
        if isinstance(run_defaults, dict) and run_defaults.get("shell") is not None:
            return True
    return False


def _check_disallowed_pytest_env(
    scope: str,
    *env_sources: object,
) -> list[str]:
    problems: list[str] = []
    for raw_env in env_sources:
        if raw_env is None:
            continue
        if not isinstance(raw_env, dict):
            problems.append(f"{scope} has non-mapping env: {raw_env!r}")
            continue
        for key in raw_env:
            key_str = str(key)
            if key_str.upper().startswith("PYTEST_"):
                problems.append(
                    f"{scope} sets disallowed pytest env override: {key_str!r}"
                )
    return problems


def _effective_matrix_oses(job: Mapping[str, object]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    strategy = job.get("strategy")
    if not isinstance(strategy, dict):
        return [], ["missing strategy mapping"]
    matrix = strategy.get("matrix")
    if not isinstance(matrix, dict):
        return [], ["missing strategy.matrix mapping"]
    raw_os = matrix.get("os")
    if not isinstance(raw_os, list) or not all(
        isinstance(item, str) for item in raw_os
    ):
        return [], [f"strategy.matrix.os must be a list of strings, got {raw_os!r}"]

    # Build the full Cartesian product across every matrix axis before exclude/include
    # so an extra axis + exclude rule cannot silently drop an OS row.
    axis_keys: list[str] = []
    axis_values: list[list[object]] = []
    for key, val in matrix.items():
        if key in ("include", "exclude"):
            continue
        if not isinstance(val, list) or not val:
            errors.append(
                f"strategy.matrix.{key} must be a non-empty list, got {val!r}"
            )
            continue
        axis_keys.append(str(key))
        axis_values.append(list(val))

    base_rows: list[dict[str, object]] = [
        dict(zip(axis_keys, combo, strict=True))
        for combo in itertools.product(*axis_values)
    ]

    excludes = matrix.get("exclude")
    if excludes is not None:
        if not isinstance(excludes, list):
            errors.append("strategy.matrix.exclude must be a list")
        else:
            for rule in excludes:
                if not isinstance(rule, dict):
                    errors.append(f"matrix exclude entry is not a mapping: {rule!r}")
                    continue
                base_rows = [
                    row
                    for row in base_rows
                    if not all(row.get(k) == v for k, v in rule.items())
                ]

    # Per GitHub Actions semantics, `include` entries match ONLY immutable original
    # base-axis rows (never mutated keys or rows appended by earlier `include` entries).
    base_axis_rows: list[dict[str, object]] = [dict(row) for row in base_rows]
    included_rows: list[dict[str, object]] = []
    includes = matrix.get("include")
    if includes is not None:
        if not isinstance(includes, list):
            errors.append("strategy.matrix.include must be a list")
        else:
            for rule in includes:
                if not isinstance(rule, dict):
                    errors.append(f"matrix include entry is not a mapping: {rule!r}")
                    continue
                matched = False
                shared_axis_keys = [k for k in rule if k in axis_keys]
                if shared_axis_keys:
                    for orig_row, mut_row in zip(
                        base_axis_rows, base_rows, strict=True
                    ):
                        if all(orig_row.get(k) == rule[k] for k in shared_axis_keys):
                            mut_row.update(rule)
                            matched = True
                else:
                    # Entry only adds new keys to every existing base row.
                    for mut_row in base_rows:
                        mut_row.update(rule)
                    matched = bool(base_rows)
                if not matched:
                    included_rows.append(dict(rule))

    effective = [*base_rows, *included_rows]
    oses: list[str] = []
    for row in effective:
        os_val = row.get("os")
        if not isinstance(os_val, str) or not os_val.strip():
            errors.append(f"effective matrix row missing valid 'os': {row!r}")
            continue
        if os_val not in oses:
            oses.append(os_val)
    return oses, errors


def _check_required_setup_steps(
    job_name: str,
    steps: list[object],
    required_uses: tuple[str, ...],
) -> list[str]:
    problems: list[str] = []
    seen_prefixes: set[str] = set()
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            problems.append(f"{job_name}.steps[{idx}] is not a mapping")
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            problems.append(f"{job_name}.steps[{idx}] sets continue-on-error")
        if _is_disabled_if(step.get("if")):
            problems.append(
                f"{job_name}.steps[{idx}] is disabled via if: {step.get('if')!r}"
            )
        uses = step.get("uses")
        if isinstance(uses, str):
            for prefix in required_uses:
                if uses.startswith(prefix):
                    if step.get("if") is not None:
                        problems.append(
                            f"{job_name}.steps[{idx}] ({prefix}) has conditional if: {step.get('if')!r}"
                        )
                    elif not _is_continue_on_error_enabled(
                        step.get("continue-on-error")
                    ):
                        seen_prefixes.add(prefix)
    for prefix in required_uses:
        if prefix not in seen_prefixes:
            problems.append(f"{job_name} missing active step using {prefix!r}")
    return problems


def _validate_test_job(
    job: Mapping[str, object],
    steps: list[object],
    registry_groups: tuple[str, ...],
    workflow_env: object = None,
) -> list[str]:
    problems = _check_required_setup_steps(
        "test", steps, ("actions/checkout@", "astral-sh/setup-uv@")
    )
    problems.extend(_check_disallowed_pytest_env("test", workflow_env, job.get("env")))
    job_uncovered = _is_continue_on_error_enabled(job.get("continue-on-error"))
    if _has_custom_shell(job):
        problems.append("job 'test' sets custom shell override")
        job_uncovered = True
    if job.get("if") is not None:
        problems.append(f"job 'test' has disallowed if: {job.get('if')!r}")
        job_uncovered = True

    covered_groups: set[str] = set()
    seen_invocations: list[tuple[str, ...]] = []
    gitleaks_install_steps = 0
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        run_cmd = step.get("run")
        if not isinstance(run_cmd, str):
            continue
        cleaned = run_cmd.strip()
        if _has_custom_shell(step):
            problems.append(
                f"test.steps[{idx}] sets custom shell: {step.get('shell')!r}"
            )
            continue
        problems.extend(
            _check_disallowed_pytest_env(f"test.steps[{idx}]", step.get("env"))
        )
        if step.get("if") is not None:
            problems.append(f"test.steps[{idx}] has conditional if: {step.get('if')!r}")
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            continue
        tokens = shlex.split(cleaned)
        if tokens == EXPECTED_GITLEAKS_INSTALL_CMD:
            gitleaks_install_steps += 1
            continue
        if tokens[: len(EXPECTED_GATE_PREFIX)] != EXPECTED_GATE_PREFIX:
            problems.append(f"test.steps[{idx}] runs non-gate command: {cleaned!r}")
            continue
        extra = tokens[len(EXPECTED_GATE_PREFIX) :]
        if job_uncovered:
            continue
        if not extra:
            seen_invocations.append(tuple(registry_groups))
            covered_groups.update(registry_groups)
        elif len(extra) == 2 and extra[0] == "--group":
            group = extra[1]
            if group not in registry_groups:
                problems.append(f"test.steps[{idx}] targets unknown group {group!r}")
            else:
                seen_invocations.append((group,))
                covered_groups.add(group)
        elif len(extra) == 1 and extra[0].startswith("--group="):
            group = extra[0].split("=", 1)[1]
            if group not in registry_groups:
                problems.append(f"test.steps[{idx}] targets unknown group {group!r}")
            else:
                seen_invocations.append((group,))
                covered_groups.add(group)
        else:
            problems.append(
                f"test.steps[{idx}] passes unexpected check.py args: {extra!r}"
            )

    if not seen_invocations:
        problems.append("no active 'test' job step invokes .harness/check.py")
    else:
        seen_group_hits: set[str] = set()
        for group_tuple in seen_invocations:
            overlap = seen_group_hits.intersection(group_tuple)
            if overlap:
                problems.append(
                    f"duplicate check.py invocation covers group(s) more than once: {sorted(overlap)}"
                )
            seen_group_hits.update(group_tuple)
    missing_groups = [g for g in registry_groups if g not in covered_groups]
    if missing_groups:
        problems.append(f"registry groups missing from CI: {missing_groups}")
    if gitleaks_install_steps != 1:
        problems.append(
            f"test job must have exactly 1 pinned gitleaks install step, got {gitleaks_install_steps}"
        )
    return problems


def _validate_observer_job(job: Mapping[str, object], steps: list[object]) -> list[str]:
    problems = _check_required_setup_steps(
        "gdd-observer",
        steps,
        ("actions/checkout@", "pnpm/action-setup@", "actions/setup-node@"),
    )
    if _has_custom_shell(job):
        problems.append("job 'gdd-observer' sets custom shell override")
    if job.get("if") is not None:
        problems.append(f"job 'gdd-observer' has disallowed if: {job.get('if')!r}")
    if job.get("runs-on") != "${{ matrix.os }}":
        problems.append(
            f"gdd-observer runs-on must be '${{{{ matrix.os }}}}', got {job.get('runs-on')!r}"
        )
    oses, matrix_errs = _effective_matrix_oses(job)
    problems.extend(f"gdd-observer: {e}" for e in matrix_errs)
    if oses != EXPECTED_MATRIX_OSES:
        problems.append(
            f"gdd-observer effective matrix os must be {EXPECTED_MATRIX_OSES!r}, got {oses!r}"
        )
    defaults = job.get("defaults")
    wd = (
        defaults.get("run", {}).get("working-directory")
        if isinstance(defaults, dict) and isinstance(defaults.get("run"), dict)
        else None
    )
    if wd != "paseo-plugins/gdd-observer":
        problems.append(
            f"gdd-observer working-directory must be 'paseo-plugins/gdd-observer', got {wd!r}"
        )
    run_tokens_list: list[list[str]] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        run_cmd = step.get("run")
        if not isinstance(run_cmd, str):
            continue
        if _has_custom_shell(step):
            problems.append(
                f"gdd-observer.steps[{idx}] sets custom shell: {step.get('shell')!r}"
            )
            continue
        if step.get("if") is not None:
            problems.append(
                f"gdd-observer.steps[{idx}] has conditional if: {step.get('if')!r}"
            )
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            continue
        tokens = shlex.split(run_cmd.strip())
        run_tokens_list.append(tokens)
    if run_tokens_list != EXPECTED_OBSERVER_RUNS:
        problems.append(
            f"gdd-observer run steps must be exactly {EXPECTED_OBSERVER_RUNS!r}, got {run_tokens_list!r}"
        )
    return problems


def _validate_gdd_runner_job(
    job: Mapping[str, object],
    steps: list[object],
    workflow_env: object = None,
) -> list[str]:
    problems = _check_required_setup_steps(
        "gdd-runner", steps, ("actions/checkout@", "astral-sh/setup-uv@")
    )
    problems.extend(
        _check_disallowed_pytest_env("gdd-runner", workflow_env, job.get("env"))
    )
    if _has_custom_shell(job):
        problems.append("job 'gdd-runner' sets custom shell override")
    if job.get("if") is not None:
        problems.append(f"job 'gdd-runner' has disallowed if: {job.get('if')!r}")
    if job.get("runs-on") != "${{ matrix.os }}":
        problems.append(
            f"gdd-runner runs-on must be '${{{{ matrix.os }}}}', got {job.get('runs-on')!r}"
        )
    oses, matrix_errs = _effective_matrix_oses(job)
    problems.extend(f"gdd-runner: {e}" for e in matrix_errs)
    if oses != EXPECTED_MATRIX_OSES:
        problems.append(
            f"gdd-runner effective matrix os must be {EXPECTED_MATRIX_OSES!r}, got {oses!r}"
        )
    pytest_runs = 0
    tmux_steps = 0
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        run_cmd = step.get("run")
        if not isinstance(run_cmd, str):
            continue
        cleaned = run_cmd.strip()
        if "requirements.txt" in cleaned:
            problems.append(
                f"gdd-runner.steps[{idx}] still references legacy requirements.txt"
            )
        if _has_custom_shell(step):
            problems.append(
                f"gdd-runner.steps[{idx}] sets custom shell: {step.get('shell')!r}"
            )
            continue
        problems.extend(
            _check_disallowed_pytest_env(f"gdd-runner.steps[{idx}]", step.get("env"))
        )
        step_if = step.get("if")
        if step_if == "runner.os == 'Linux'":
            cmd_lines = [
                shlex.split(line) for line in cleaned.splitlines() if line.strip()
            ]
            if cmd_lines != EXPECTED_LINUX_TMUX_LINES:
                problems.append(
                    f"gdd-runner.steps[{idx}] Linux-only command must be exact tmux install, got {cmd_lines!r}"
                )
            else:
                tmux_steps += 1
            continue
        if step_if is not None:
            problems.append(
                f"gdd-runner.steps[{idx}] has disallowed conditional if: {step_if!r}"
            )
            continue
        if _is_continue_on_error_enabled(step.get("continue-on-error")):
            continue
        tokens = shlex.split(cleaned)
        if tokens[: len(EXPECTED_GDD_RUNNER_PYTEST_PREFIX)] != (
            EXPECTED_GDD_RUNNER_PYTEST_PREFIX
        ):
            problems.append(
                f"gdd-runner.steps[{idx}] runs unexpected command: {cleaned!r}"
            )
            continue
        pytest_runs += 1
        rest = tokens[len(EXPECTED_GDD_RUNNER_PYTEST_PREFIX) :]
        flags = [tok for tok in rest if tok.startswith("-")]
        bad_flags = [f for f in flags if f not in ALLOWED_GDD_RUNNER_PYTEST_FLAGS]
        if bad_flags:
            problems.append(
                f"gdd-runner.steps[{idx}] passes disallowed pytest flag(s): {bad_flags}"
            )
        suite_args = [tok for tok in rest if not tok.startswith("-")]
        suite_set = set(suite_args)
        missing_suites = sorted(EXPECTED_GDD_RUNNER_SUITES - suite_set)
        extra_suites = sorted(suite_set - EXPECTED_GDD_RUNNER_SUITES)
        if missing_suites:
            problems.append(
                f"gdd-runner.steps[{idx}] missing required test suite(s): {missing_suites}"
            )
        if extra_suites:
            problems.append(
                f"gdd-runner.steps[{idx}] runs unexpected suite path(s): {extra_suites}"
            )
    if tmux_steps != 1:
        problems.append(
            f"gdd-runner must have exactly 1 Linux tmux setup step, got {tmux_steps}"
        )
    if pytest_runs != 1:
        problems.append(
            f"gdd-runner must have exactly 1 active pytest step, got {pytest_runs}"
        )
    return problems


def _validate_ci_workflow(
    workflow: Mapping[str, object],
    registry_groups: tuple[str, ...],
) -> list[str]:
    problems: list[str] = []
    if _has_custom_shell(workflow):
        problems.append("workflow sets top-level custom shell override")
    workflow_env = workflow.get("env")
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return ["workflow defines no jobs"]

    expected_jobs = {"test", "gdd-observer", "gdd-runner"}
    missing_jobs = sorted(expected_jobs - set(jobs))
    if missing_jobs:
        problems.append(f"missing expected CI jobs: {missing_jobs}")

    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            problems.append(f"job {job_name!r} is not a mapping")
            continue
        if _is_continue_on_error_enabled(job.get("continue-on-error")):
            problems.append(f"job {job_name!r} sets continue-on-error")
        steps = job.get("steps")
        if not isinstance(steps, list):
            problems.append(f"job {job_name!r} has no steps list")
            continue
        if job_name == "test":
            problems.extend(
                _validate_test_job(job, steps, registry_groups, workflow_env)
            )
        elif job_name == "gdd-observer":
            problems.extend(_validate_observer_job(job, steps))
        elif job_name == "gdd-runner":
            problems.extend(_validate_gdd_runner_job(job, steps, workflow_env))
        else:
            problems.append(f"unexpected CI job {job_name!r}")
    return problems


class CiParityTests(unittest.TestCase):
    def _load_real_ci(self) -> tuple[dict[str, Any], tuple[str, ...]]:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        real_wf = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertIsInstance(real_wf, dict)
        groups = check_runner._known_groups(check_runner.DEFAULT_CHECKS)
        return real_wf, groups

    def test_real_ci_workflow_matches_contract(self) -> None:
        real_wf, groups = self._load_real_ci()
        self.assertEqual(_validate_ci_workflow(real_wf, groups), [])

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

        # Disallowed `--collect-only` flag on gdd-runner pytest step.
        wf = copy.deepcopy(real_wf)
        wf["jobs"]["gdd-runner"]["steps"][-1]["run"] = wf["jobs"]["gdd-runner"][
            "steps"
        ][-1]["run"].replace("pytest -q", "pytest -q --collect-only")
        self.assertTrue(
            any(
                "disallowed pytest flag" in p for p in _validate_ci_workflow(wf, groups)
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
                "exact tmux install" in p or "must have exactly 1 active pytest" in p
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


if __name__ == "__main__":
    unittest.main()
