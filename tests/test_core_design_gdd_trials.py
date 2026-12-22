"""Deterministic contract validation for the Goal 0014 trial specification and isolated install smoke."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "evals" / "trial_specs" / "core-design-gdd-modes-trials.json"
REPORT = ROOT / "evals" / "results" / "2026-12-22-core-design-gdd-modes.md"


def test_core_design_gdd_modes_trial_spec_structure() -> None:
    data = json.loads(SPEC.read_text(encoding="utf-8"))
    assert data["schema_version"] == "hoa.trial-spec.v1"
    act = data["activation_and_negative_controls"]
    picks = {item["expected_pick"] for item in act}
    assert {"core-design", "define-goal", "spec-convergence", "grilling", "none"} <= picks
    scenarios = {item["id"] for item in data["paired_pressure_scenarios"]}
    assert {
        "S1_oversized_refusal_and_provisional",
        "S2_technical_brownfield_and_no_fanout",
        "S3_repeated_findings_vs_separate_defects_and_interrupts",
        "S4_opt_in_multimodel_and_unchanged_review_gate",
        "S5_e2e_design_to_goal_to_delivery_handoff",
        "S6_disposable_visual_prototype_iteration",
    } <= scenarios
    assert len(data["mechanical_counterexamples"]) >= 6
    assert REPORT.is_file()


def test_isolated_install_smoke_flat_layout_and_over_day_guard() -> None:
    from hoa_cli.cli import main as hoa_main

    with tempfile.TemporaryDirectory(prefix="hoa-isolated-smoke-") as td:
        td_path = Path(td)
        skills_root = td_path / "installed-skills"
        rc_init = hoa_main([
            "personal",
            "init",
            "--name",
            "smoke-workflow",
            "--dest",
            str(skills_root),
            "--source",
            str(ROOT / "skills"),
            "--capability",
            "core-design",
            "--capability",
            "define-goal",
            "--capability",
            "gdd",
        ])
        assert rc_init == 0
        assert sorted(p.name for p in skills_root.iterdir() if p.is_dir()) == [
            "core-design",
            "define-goal",
            "gdd",
            "smoke-workflow",
        ]
        assert (skills_root / "core-design" / "references" / "prototyping-and-spikes.md").is_file()
        assert (skills_root / "define-goal" / "references" / "cycle-calibration.md").is_file()
        assert (skills_root / "gdd" / "references" / "modes-and-signals.md").is_file()

        rc_check = hoa_main(["personal", "check", "--dest", str(skills_root), "--json"])
        assert rc_check == 0

        sample_repo = td_path / "sample-repo"
        sample_repo.mkdir()
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
        subprocess.run(["git", "-C", str(sample_repo), "init", "-q", "-b", "main"], env=git_env, check=True)
        (sample_repo / "docs" / "goals").mkdir(parents=True)
        (sample_repo / "docs" / "goals" / "0001-big.md").write_text(
            "# Goal 0001\nStatus: ready\nCycle Budget: 36h\n", encoding="utf-8"
        )
        subprocess.run(["git", "-C", str(sample_repo), "add", "-A"], env=git_env, check=True)
        subprocess.run(["git", "-C", str(sample_repo), "commit", "-q", "-m", "init"], env=git_env, check=True)
        base_sha = subprocess.run(
            ["git", "-C", str(sample_repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        subprocess.run(
            ["git", "-C", str(sample_repo), "update-ref", "refs/remotes/origin/main", base_sha],
            check=True,
        )
        res = subprocess.run(
            [
                sys.executable,
                str(skills_root / "gdd" / "scripts" / "gdd.py"),
                "stage",
                "--repo",
                str(sample_repo),
                "--goal",
                "0001",
                "--stage",
                "implement",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert res.returncode == 3
        assert "exceeds 24h max" in res.stderr
