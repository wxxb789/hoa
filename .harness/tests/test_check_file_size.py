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

from checks import check_file_size  # noqa: E402
from lib.result import CheckContext  # noqa: E402

ALLOW = check_file_size.ALLOW_FILE


def _repo(tmp_path: Path, files: dict[str, str]) -> CheckContext:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return CheckContext(tmp_path)


def _allow(rel: str, todo: str = "2027-01") -> str:
    return f'[allow."{rel}"]\nreason = "being split"\ntodo = "{todo}"\n'


BIG = "x = 1\n" * 1001
TODO = "- **2027-01: Split big.py.**\n"
OTHER = "- **2027-01: Split other.py.**\n- **2027-02: Split big.py.**\n"
WRAPPED = "- **2027-01: Split the long files:**\n  other.py,\n  big.py.\n- Unrelated.\n"
LATER_SECTION = "- **2027-01: Split other.py.**\n\n## Done\nShrunk big.py.\n"
SUFFIX = "- **2027-01: Split skills/x/tests/big.py.**\n"


@pytest.mark.parametrize(
    ("files", "status", "needle"),
    [
        ({"ok.py": "x = 1\n" * 1000, "notes.md": BIG}, "PASS", "within 1000"),
        ({"big.py": BIG}, "FAIL", "big.py:1: 1001 lines > 1000"),
        ({"tests/test_big.py": BIG}, "FAIL", "tests/test_big.py:1: 1001 lines"),
        ({"big.ts": BIG.rstrip("\n")}, "FAIL", "big.ts:1: 1001 lines"),
        (
            {"big.py": BIG, ALLOW: _allow("big.py"), "TODO.md": TODO},
            "PASS",
            "1 allowlisted",
        ),
        (
            {"big.py": BIG, ALLOW: _allow("big.py")},
            "FAIL",
            "needs a TODO.md item dated **2027-01:",
        ),
        (
            {"big.py": BIG, ALLOW: _allow("big.py", "soon"), "TODO.md": TODO},
            "FAIL",
            'todo = "YYYY-MM"',
        ),
        (
            {"big.py": BIG, ALLOW: _allow("big.py"), "TODO.md": OTHER},
            "FAIL",
            "needs a TODO.md item dated **2027-01:",
        ),
        (
            {"big.py": BIG, ALLOW: _allow("big.py"), "TODO.md": WRAPPED},
            "PASS",
            "1 allowlisted",
        ),
        (
            {"big.py": BIG, ALLOW: _allow("big.py"), "TODO.md": LATER_SECTION},
            "FAIL",
            "needs a TODO.md item dated **2027-01:",
        ),
        (
            {"tests/big.py": BIG, ALLOW: _allow("tests/big.py"), "TODO.md": SUFFIX},
            "FAIL",
            "needs a TODO.md item dated **2027-01:",
        ),
        (
            {"big.py": BIG, ALLOW: _allow("big.py", "2027-13"), "TODO.md": TODO},
            "FAIL",
            'todo = "YYYY-MM"',
        ),
        (
            {"small.py": "x = 1\n", ALLOW: _allow("small.py")},
            "FAIL",
            "small.py is gone or within",
        ),
        ({ALLOW: "allow = []\n"}, "FAIL", "[allow] must be a table"),
        ({ALLOW: "[allow\n"}, "FAIL", ALLOW),
    ],
    ids=[
        "at-cap",
        "over",
        "test-file",
        "no-final-newline",
        "allowed",
        "no-todo",
        "bad-date",
        "file-named-under-another-month",
        "wrapped-item",
        "name-in-later-section",
        "name-only-as-path-suffix",
        "month-13",
        "stale",
        "allow-not-table",
        "bad-toml",
    ],
)
def test_cap(tmp_path: Path, files: dict[str, str], status: str, needle: str) -> None:
    result = check_file_size.run(_repo(tmp_path, files))
    assert result.status == status
    assert needle in "\n".join((result.detail, *result.lines))


def test_repository_passes() -> None:
    assert check_file_size.run(CheckContext(HARNESS_DIR.parent)).status == "PASS"
