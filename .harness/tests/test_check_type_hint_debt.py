"""The annotation debt list in `ruff.toml` may only shrink."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from checks import check_type_hint_debt  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

TYPED = "def add(a: int, b: int) -> int:\n    return a + b\n"
UNTYPED = "def add(a, b):\n    return a + b\n"


def _config(*debt: str, select: str = '"F", "ANN"') -> str:
    lines = [f"[lint]\nselect = [{select}]\n[lint.per-file-ignores]\n"]
    lines += [f'"{path}" = ["ANN"]\n' for path in debt]
    return "".join(lines)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(root: Path, config: str, files: dict[str, str]) -> None:
    (root / "ruff.toml").write_text(config, encoding="utf-8", newline="\n")
    for name, source in files.items():
        (root / name).write_text(source, encoding="utf-8", newline="\n")
    _git(root, "init", "--quiet")
    _git(root, "add", "--", "ruff.toml", *files)


def _commit(root: Path) -> str:
    _git(
        root,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-qm",
        "c",
    )
    return _git(root, "rev-parse", "HEAD")


def _run(root: Path, monkeypatch: pytest.MonkeyPatch, base: str = "") -> CheckResult:
    monkeypatch.setenv("PR_BASE_SHA", base)
    return check_type_hint_debt.run(CheckContext(root))


def test_listed_untyped_file_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(tmp_path, _config("old.py"), {"old.py": UNTYPED, "new.py": TYPED})
    assert _run(tmp_path, monkeypatch).status == "PASS"


@pytest.mark.parametrize(
    ("config", "files", "problem"),
    [
        (_config("old.py"), {"old.py": TYPED}, "old.py: fully annotated"),
        (
            _config("gone.py"),
            {"x.py": TYPED},
            "gone.py: listed in ruff.toml but not tracked",
        ),
    ],
)
def test_stale_waiver_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: str,
    files: dict[str, str],
    problem: str,
) -> None:
    _repo(tmp_path, config, files)
    result = _run(tmp_path, monkeypatch)
    assert result.status == "FAIL"
    assert any(line.startswith(problem) for line in result.lines)


def test_dropping_ann_from_select_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(tmp_path, _config(select='"F"'), {"x.py": UNTYPED})
    result = _run(tmp_path, monkeypatch)
    assert result.status == "FAIL"
    assert "must include 'ANN'" in result.detail


def test_pull_request_cannot_add_a_waiver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(tmp_path, _config("old.py"), {"old.py": UNTYPED, "new.py": TYPED})
    base = _commit(tmp_path)
    (tmp_path / "new.py").write_text(UNTYPED, encoding="utf-8", newline="\n")
    (tmp_path / "ruff.toml").write_text(_config("old.py", "new.py"), encoding="utf-8")
    result = _run(tmp_path, monkeypatch, base)
    assert result.status == "FAIL"
    assert result.lines == ("new.py: new ANN waiver; annotate the file instead",)


def test_first_pull_request_seeds_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A base without `ANN` selected sets no ceiling, so the seeding change passes."""
    _repo(tmp_path, _config(select='"F"'), {"old.py": UNTYPED})
    base = _commit(tmp_path)
    (tmp_path / "ruff.toml").write_text(_config("old.py"), encoding="utf-8")
    assert _run(tmp_path, monkeypatch, base).status == "PASS"
