"""Contract for the 1000-line cap on tracked code files."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from checks.check_file_size import ALLOW_FILE, Kind, findings, run  # noqa: E402
from lib.result import CheckContext  # noqa: E402

BIG = "x = 1\n" * 1001


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def _allow(rel: str, due: str = "2027-01-31", reason: str = "being split") -> str:
    return f'[allow."{rel}"]\nreason = "{reason}"\ndue = {due}\n'


@pytest.mark.parametrize(
    ("files", "expected", "allowed"),
    [
        pytest.param(
            {"ok.py": "x = 1\n" * 1000, "notes.md": BIG},
            set(),
            0,
            id="at-cap-and-prose",
        ),
        pytest.param({"big.py": BIG}, {("big.py", Kind.OVER_CAP)}, 0, id="over"),
        pytest.param(
            {"tests/test_big.py": BIG},
            {("tests/test_big.py", Kind.OVER_CAP)},
            0,
            id="test-file",
        ),
        pytest.param(
            {"big.ts": BIG.rstrip("\n")},
            {("big.ts", Kind.OVER_CAP)},
            0,
            id="no-final-newline",
        ),
        pytest.param(
            {"big.py": BIG, ALLOW_FILE: _allow("big.py")}, set(), 1, id="allowed"
        ),
        pytest.param(
            {"big.py": BIG, ALLOW_FILE: _allow("big.py", reason=" ")},
            {("big.py", Kind.BAD_ENTRY), ("big.py", Kind.OVER_CAP)},
            0,
            id="blank-reason",
        ),
        *[
            pytest.param(
                {"big.py": BIG, ALLOW_FILE: _allow("big.py", due)},
                {("big.py", Kind.BAD_ENTRY), ("big.py", Kind.OVER_CAP)},
                0,
                id=f"due-{due.strip('"')}",
            )
            for due in ('"2027-01-31"', "2027-01-31T00:00:00", "20270131", '"soon"')
        ],
        pytest.param(
            {"small.py": "x = 1\n", ALLOW_FILE: _allow("small.py")},
            {("small.py", Kind.STALE_ENTRY)},
            1,
            id="stale",
        ),
        pytest.param(
            {ALLOW_FILE: _allow("gone.py")},
            {("gone.py", Kind.STALE_ENTRY)},
            1,
            id="gone",
        ),
        pytest.param(
            {ALLOW_FILE: "allow = []\n"},
            {(ALLOW_FILE, Kind.BAD_ALLOWLIST)},
            0,
            id="allow-not-table",
        ),
        pytest.param(
            {ALLOW_FILE: _allow("x.py", "2027-02-30")},
            {(ALLOW_FILE, Kind.BAD_ALLOWLIST)},
            0,
            id="not-a-calendar-day",
        ),
        pytest.param(
            {ALLOW_FILE: "[allow\n"},
            {(ALLOW_FILE, Kind.BAD_ALLOWLIST)},
            0,
            id="bad-toml",
        ),
    ],
)
def test_cap(
    tmp_path: Path, files: dict[str, str], expected: set[tuple[str, Kind]], allowed: int
) -> None:
    root = _repo(tmp_path, files)
    _, allowlisted, problems = findings(root)
    assert {(p.path, p.kind) for p in problems} == expected
    assert allowlisted == allowed
    result = run(CheckContext(root))
    assert result.status == ("FAIL" if expected else "PASS")
    assert {line.split(":1: ")[0] for line in result.lines} == {
        path for path, _ in expected
    }


def test_repository_passes() -> None:
    assert run(CheckContext(HARNESS_DIR.parent)).status == "PASS"
