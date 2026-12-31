"""Unit tests for skills/verification/verification-probes/scripts/mutation_check.py."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "mutation_check.py"


def _load():
    spec = importlib.util.spec_from_file_location("mutation_check_mod", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_apply_unique_mutation_rejects_missing_and_duplicate():
    mod = _load()
    with pytest.raises(ValueError, match="occurs 0 times"):
        mod.apply_unique_mutation("hello world", "absent", "x")
    with pytest.raises(ValueError, match="occurs 2 times"):
        mod.apply_unique_mutation("a a", "a", "b")
    with pytest.raises(ValueError, match="identical text"):
        mod.apply_unique_mutation("hello", "hello", "hello")
    assert mod.apply_unique_mutation("x = True", "True", "False") == "x = False"


def test_run_check_detects_mutation_and_restores_bytes(tmp_path: Path):
    mod = _load()
    target = tmp_path / "subject.py"
    original = "def ok() -> bool:\n    return True\n"
    target.write_text(original, encoding="utf-8", newline="\n")

    cmd = [
        sys.executable,
        "-c",
        "import sys; sys.path.insert(0, sys.argv[1]); import subject; assert subject.ok()",
        str(tmp_path),
    ]
    code, report = mod.run_check(target, "return True", "return False", cmd)
    assert code == 0
    assert report["detected"] is True
    assert report["restore_ok"] is True
    assert target.read_text(encoding="utf-8") == original


def test_run_check_reports_undetected_mutation_and_restores(tmp_path: Path):
    mod = _load()
    target = tmp_path / "subject.py"
    original = "VALUE = 1\n"
    target.write_text(original, encoding="utf-8", newline="\n")

    cmd = [sys.executable, "-c", "pass"]
    code, report = mod.run_check(target, "VALUE = 1", "VALUE = 2", cmd)
    assert code == 1
    assert report["detected"] is False
    assert report["restore_ok"] is True
    assert target.read_text(encoding="utf-8") == original


def test_run_check_fails_if_baseline_already_red(tmp_path: Path):
    mod = _load()
    target = tmp_path / "subject.py"
    target.write_text("VALUE = 1\n", encoding="utf-8", newline="\n")

    cmd = [sys.executable, "-c", "raise SystemExit(1)"]
    code, report = mod.run_check(target, "VALUE = 1", "VALUE = 2", cmd)
    assert code == 1
    assert "baseline command failed" in str(report.get("error", ""))


def test_run_check_rejects_symlink_target(tmp_path: Path):
    mod = _load()
    real = tmp_path / "real.py"
    real.write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    link = tmp_path / "link.py"
    try:
        os.symlink(real, link)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")

    code, report = mod.run_check(
        link, "VALUE = 1", "VALUE = 2", [sys.executable, "-c", "pass"]
    )
    assert code == 2
    assert "refusing to mutate symlink" in str(report.get("error", ""))
    assert real.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_run_check_handles_missing_executable_and_timeout_with_restore(tmp_path: Path):
    mod = _load()
    target = tmp_path / "subject.py"
    original = "VALUE = 1\n"
    target.write_text(original, encoding="utf-8", newline="\n")

    code, report = mod.run_check(
        target,
        "VALUE = 1",
        "VALUE = 2",
        ["nonexistent_binary_xyz_12345"],
        skip_baseline=True,
    )
    assert code == 2
    assert "failed to execute command" in str(report.get("error", ""))
    assert report["restore_ok"] is True
    assert target.read_text(encoding="utf-8") == original

    code_t, report_t = mod.run_check(
        target,
        "VALUE = 1",
        "VALUE = 2",
        [sys.executable, "-c", "import time; time.sleep(5)"],
        skip_baseline=True,
        timeout=0.1,
    )
    assert code_t == 2
    assert "failed to execute command" in str(report_t.get("error", ""))
    assert report_t["restore_ok"] is True
    assert target.read_text(encoding="utf-8") == original
