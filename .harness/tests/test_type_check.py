"""The `type-check` gate: ty runs against a baseline that may only shrink."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

import check  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]
from lib.result import CheckContext  # noqa: E402

PYPROJECT = '[tool.ty]\nbaseline = ".harness/ty-baseline.json"\n'
TWO_ERRORS = 'x: int = "a"\ny: int = "b"\n'


def _project(root: Path, source: str) -> None:
    (root / ".harness").mkdir()
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (root / "mod.py").write_text(source, encoding="utf-8")


def _baseline(root: Path) -> None:
    """Record the current errors, as a contributor would with `--update-baseline`."""
    outcome = check._run_cmd(
        [sys.executable, "-m", "ty", "check", "--update-baseline"], cwd=root
    )
    assert outcome.returncode == 0, outcome.stderr


@pytest.mark.parametrize(
    ("after", "status", "detail"),
    [
        pytest.param(TWO_ERRORS, "PASS", "ty check clean", id="baseline-matches"),
        pytest.param(TWO_ERRORS + 'z: int = "c"\n', "FAIL", "exit 1", id="new-error"),
        pytest.param(
            'x: int = 1\ny: int = "b"\n',
            "FAIL",
            "lists errors that are fixed",
            id="fixed",
        ),
    ],
)
def test_type_check_gate(tmp_path: Path, after: str, status: str, detail: str) -> None:
    _project(tmp_path, TWO_ERRORS)
    _baseline(tmp_path)
    baseline = (tmp_path / check.TY_BASELINE).read_bytes()
    (tmp_path / "mod.py").write_text(after, encoding="utf-8")
    result = check._check_type_check(CheckContext(tmp_path))
    assert (result.status, detail in result.detail) == (status, True)
    assert (tmp_path / check.TY_BASELINE).read_bytes() == baseline


def test_missing_baseline_fails(tmp_path: Path) -> None:
    _project(tmp_path, "x: int = 1\n")
    result = check._check_type_check(CheckContext(tmp_path))
    assert result.status == "FAIL"
    assert check.TY_BASELINE in result.detail
