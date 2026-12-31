"""The annotation debt list in `ruff.toml` may only shrink."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from checks import check_type_hint_debt  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

TYPED = "def add(a: int, b: int) -> int:\n    return a + b\n"
UNTYPED = "def add(a, b):\n    return a + b\n"
# Enough unchanged lines that git still pairs an edited file with its old path.
PADDING = "".join(f"C{number} = {number}\n" for number in range(12))


def _waiving(*files: str) -> str:
    entries = "".join(f'"{name}" = ["ANN"]\n' for name in files)
    return f'[lint]\nselect = ["F", "ANN"]\n[lint.per-file-ignores]\n{entries}'


BASE = _waiving("old.py")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        (root / name).write_text(source, encoding="utf-8", newline="\n")


def _repo(root: Path, config: str, files: dict[str, str]) -> None:
    _write(root, {"ruff.toml": config, **files})
    _git(root, "init", "--quiet")
    _git(root, "add", "--", "ruff.toml", *files)


def _commit(root: Path) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    _git(root, *identity, "-c", "commit.gpgsign=false", "commit", "-qm", "c")
    return _git(root, "rev-parse", "HEAD")


def _run(root: Path, monkeypatch: pytest.MonkeyPatch, base: str = "") -> CheckResult:
    monkeypatch.setenv("PR_BASE_SHA", base)
    return check_type_hint_debt.run(CheckContext(root))


ANY_WITH_REASON = (
    "from typing import Any\n\n\n"
    "def f(x: Any) -> None:  # noqa: ANN401  arbitrary JSON\n    pass\n"
)


def test_listed_untyped_file_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(
        tmp_path, BASE, {"old.py": UNTYPED, "new.py": TYPED, "any.py": ANY_WITH_REASON}
    )
    assert _run(tmp_path, monkeypatch).status == "PASS"


@pytest.mark.parametrize(
    ("config", "files", "problem"),
    [
        pytest.param(BASE, {"old.py": TYPED}, "old.py: fully annotated", id="clean"),
        pytest.param(
            BASE, {"x.py": TYPED}, "old.py: listed in ruff.toml but", id="untracked"
        ),
        pytest.param(
            '[lint]\nselect = ["F"]\n',
            {"x.py": UNTYPED},
            "ruff.toml: lint.select must include 'ANN'",
            id="not-selected",
        ),
        pytest.param(
            BASE + "[lint.per-file-ignores]\n",
            {"old.py": UNTYPED},
            "ruff.toml:",
            id="bad-toml",
        ),
        pytest.param(
            '[lint]\nselect = ["F", "ANN"]\nignore = ["ANN001"]\n',
            {"x.py": UNTYPED},
            "x.py: missing type hints",
            id="global-ignore",
        ),
        pytest.param(
            'extend = "other.toml"\n[lint]\nselect = ["ANN"]\n',
            {"x.py": UNTYPED},
            "x.py: missing type hints",
            id="extend",
        ),
        pytest.param(
            'extend-exclude = ["x.py"]\n[lint]\nselect = ["ANN"]\n',
            {"x.py": UNTYPED},
            "x.py: missing type hints",
            id="exclude",
        ),
        pytest.param(
            '[lint]\nselect = ["ANN"]\n'
            "[lint.flake8-annotations]\nignore-fully-untyped = true\n",
            {"x.py": UNTYPED},
            "x.py: missing type hints",
            id="ignore-fully-untyped",
        ),
        pytest.param(
            BASE,
            {"old.py": UNTYPED, "x.py": "# ruff: noqa\n" + UNTYPED},
            "x.py: missing type hints",
            id="file-noqa",
        ),
        pytest.param(
            BASE,
            {
                "old.py": UNTYPED,
                "x.py": "def f(x):  # noqa: ANN001, ANN201\n    pass\n",
            },
            "x.py: missing type hints",
            id="line-noqa",
        ),
        pytest.param(
            BASE,
            {
                "old.py": UNTYPED,
                "x.py": "from typing import Any\n\n\ndef f(x: Any) -> None:\n    pass\n",
            },
            "x.py: missing type hints",
            id="any-without-noqa",
        ),
        pytest.param(
            BASE,
            {"old.py": UNTYPED, "x.py": "# flake8: noqa\n" + UNTYPED},
            "x.py: missing type hints",
            id="flake8-noqa",
        ),
    ],
)
def test_gate_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: str,
    files: dict[str, str],
    problem: str,
) -> None:
    _repo(tmp_path, config, files)
    result = _run(tmp_path, monkeypatch)
    assert result.status == "FAIL"
    assert any(text.startswith(problem) for text in (result.detail, *result.lines))


@pytest.mark.parametrize(
    "entry",
    [
        '[lint.per-file-ignores]\n"old.py" = ["ANN"]\n"new.py" = ["ANN"]\n',
        '[lint.per-file-ignores]\n"old.py" = ["ANN"]\n"new.py" = ["ANN001", "ANN201"]\n',
        '[lint.per-file-ignores]\n"old.py" = ["ANN"]\n"new.py" = ["ann0"]\n',
        '[lint.per-file-ignores]\n"old.py" = ["ANN"]\n"new.py" = ["ALL"]\n',
        '[lint.per-file-ignores]\n"old.py" = ["ANN"]\n'
        '[lint.extend-per-file-ignores]\n"new.py" = ["ANN"]\n',
    ],
    ids=["family", "codes", "prefix", "all", "extend"],
)
def test_pull_request_cannot_add_a_waiver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    _repo(tmp_path, BASE, {"old.py": UNTYPED, "new.py": TYPED})
    base = _commit(tmp_path)
    _write(
        tmp_path,
        {"new.py": UNTYPED, "ruff.toml": '[lint]\nselect = ["F", "ANN"]\n' + entry},
    )
    result = _run(tmp_path, monkeypatch, base)
    assert result.status == "FAIL"
    assert result.lines == ("new.py: new ANN waiver; annotate the file instead",)


def _fail_git_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `git diff` exit non-zero and let every other call through."""
    real_run = subprocess.run

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401  passthrough
        if argv[:2] == ["git", "diff"]:
            return subprocess.CompletedProcess(argv, 128, "", "fatal: stubbed")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize(
    ("move", "edits", "waived", "lookup_fails", "status", "named"),
    [
        pytest.param(
            ("old.py", "moved.py"),
            {"moved.py": UNTYPED + PADDING + "X = 1\n"},
            ("moved.py",),
            False,
            "PASS",
            (),
            id="renamed-keeps",
        ),
        pytest.param(
            ("typed.py", "moved.py"),
            {"moved.py": UNTYPED + PADDING},
            ("old.py", "moved.py"),
            False,
            "FAIL",
            ("moved.py",),
            id="renamed-new-debt",
        ),
        pytest.param(
            None,
            {"added.py": UNTYPED},
            ("old.py", "added.py"),
            False,
            "FAIL",
            ("added.py",),
            id="new-file",
        ),
        pytest.param(None, {}, ("old.py",), True, "FAIL", (), id="rename-lookup-fails"),
    ],
)
def test_pull_request_waivers_follow_renames(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    move: tuple[str, str] | None,
    edits: dict[str, str],
    waived: tuple[str, ...],
    lookup_fails: bool,
    status: str,
    named: tuple[str, ...],
) -> None:
    _repo(tmp_path, BASE, {"old.py": UNTYPED + PADDING, "typed.py": TYPED + PADDING})
    base = _commit(tmp_path)
    if move:
        _git(tmp_path, "mv", *move)
    _write(tmp_path, {**edits, "ruff.toml": _waiving(*waived)})
    _git(tmp_path, "add", "--all")
    if lookup_fails:
        _fail_git_diff(monkeypatch)
    result = _run(tmp_path, monkeypatch, base)
    assert result.status == status
    assert tuple(line.partition(":")[0] for line in result.lines) == named
    if lookup_fails:
        assert base in result.detail


def test_first_pull_request_seeds_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A base without `ANN` selected sets no ceiling, so the seeding change passes."""
    _repo(tmp_path, '[lint]\nselect = ["F"]\n', {"old.py": UNTYPED})
    base = _commit(tmp_path)
    _write(tmp_path, {"ruff.toml": BASE})
    assert _run(tmp_path, monkeypatch, base).status == "PASS"


def test_unreadable_base_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo(tmp_path, BASE, {"old.py": UNTYPED})
    _commit(tmp_path)
    result = _run(tmp_path, monkeypatch, "0" * 40)
    assert result.status == "FAIL"
    assert "0000000000000000000000000000000000000000:ruff.toml" in result.detail
