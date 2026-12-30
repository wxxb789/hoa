"""Hermetic isolated install smoke test for north-star, define-goal, and gdd."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _clean_env(tmp_dir: Path) -> dict[str, str]:
    drop_prefixes = ("GDD_", "GIT_", "XDG_", "HOA_")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(drop_prefixes)
    }
    home_dir = tmp_dir / "home"
    home_dir.mkdir(exist_ok=True)
    env.update(
        {
            "HOME": str(home_dir),
            "USERPROFILE": str(home_dir),
            "XDG_CONFIG_HOME": str(tmp_dir / "config"),
            "XDG_STATE_HOME": str(tmp_dir / "state"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
    )
    return env


def test_isolated_install_smoke_flat_layout_and_cycle_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hoa_cli.cli import main as hoa_main

    with tempfile.TemporaryDirectory(prefix="hoa-isolated-smoke-") as td:
        td_path = Path(td)
        clean_env = _clean_env(td_path)
        for key in list(os.environ):
            if key.startswith(("GDD_", "GIT_", "XDG_", "HOA_")):
                monkeypatch.delenv(key, raising=False)
        for key, value in clean_env.items():
            monkeypatch.setenv(key, value)
        skills_root = td_path / "installed-skills"

        init_buf = io.StringIO()
        with redirect_stdout(init_buf):
            rc_init = hoa_main(
                [
                    "personal",
                    "init",
                    "--name",
                    "smoke-workflow",
                    "--dest",
                    str(skills_root),
                    "--source",
                    str(ROOT / "skills"),
                    "--capability",
                    "north-star",
                    "--capability",
                    "define-goal",
                    "--capability",
                    "gdd",
                ]
            )
        assert rc_init == 0
        assert sorted(p.name for p in skills_root.iterdir() if p.is_dir()) == [
            "define-goal",
            "gdd",
            "north-star",
            "smoke-workflow",
        ]
        assert (
            skills_root / "north-star" / "references" / "prototyping-and-spikes.md"
        ).is_file()
        assert (
            skills_root / "define-goal" / "references" / "cycle-calibration.md"
        ).is_file()
        assert (skills_root / "gdd" / "references" / "modes-and-signals.md").is_file()

        check_buf = io.StringIO()
        with redirect_stdout(check_buf):
            rc_check = hoa_main(
                ["personal", "check", "--dest", str(skills_root), "--json"]
            )
        assert rc_check == 0
        check_payload = json.loads(check_buf.getvalue())
        assert check_payload["findings"] == []
        visible_skills = sorted(
            item["name"] for item in check_payload["skills"] if not item["hidden"]
        )
        assert visible_skills == [
            "define-goal",
            "gdd",
            "north-star",
            "smoke-workflow",
        ]
        refs = check_payload["references"]
        assert {ref["target"] for ref in refs} == {"north-star", "define-goal", "gdd"}
        assert all(ref["status"] == "ok" for ref in refs)

        sample_repo = td_path / "sample-repo"
        sample_repo.mkdir()
        subprocess.run(
            ["git", "-C", str(sample_repo), "init", "-q", "-b", "main", "--template="],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        goals_dir = sample_repo / "docs" / "goals"
        goals_dir.mkdir(parents=True)
        (goals_dir / "0001-big.md").write_text(
            "# Goal 0001\nStatus: ready\nCycle Budget: 36h\n", encoding="utf-8"
        )
        (goals_dir / "0002-small.md").write_text(
            "# Goal 0002\nStatus: ready\nCycle Budget: 2-4h (max 24h full cycle)\n",
            encoding="utf-8",
        )
        subprocess.run(
            ["git", "-C", str(sample_repo), "add", "-A"],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(sample_repo), "commit", "-q", "-m", "init"],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        base_sha = subprocess.run(
            ["git", "-C", str(sample_repo), "rev-parse", "HEAD"],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout.strip()
        subprocess.run(
            [
                "git",
                "-C",
                str(sample_repo),
                "update-ref",
                "refs/remotes/origin/main",
                base_sha,
            ],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )

        gdd_script = str(skills_root / "gdd" / "scripts" / "gdd.py")
        # Negative control: >24h ready goal refused fail-closed even from isolated install.
        refused = subprocess.run(
            [
                sys.executable,
                gdd_script,
                "stage",
                "--repo",
                str(sample_repo),
                "--goal",
                "0001",
                "--stage",
                "implement",
                "--dry-run",
            ],
            cwd=str(sample_repo),
            env=clean_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert refused.returncode == 3
        assert "36h" in refused.stderr

        # Positive control: <=24h ready goal passes dispatch preflight cleanly inside isolated state.
        accepted = subprocess.run(
            [
                sys.executable,
                gdd_script,
                "stage",
                "--repo",
                str(sample_repo),
                "--goal",
                "0002",
                "--stage",
                "implement",
                "--dry-run",
            ],
            cwd=str(sample_repo),
            env=clean_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert accepted.returncode == 0, accepted.stderr
