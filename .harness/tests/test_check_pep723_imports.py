"""Run the portable Python metadata gate against tracked source fixtures."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path, PurePosixPath
from textwrap import dedent

import pytest

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from checks import check_pep723_imports  # noqa: E402
from lib.result import CheckContext  # noqa: E402

SCRIPT = "skills/engineering/example/scripts/script.py"
ENTRYPOINT = 'if "__main__" == (__name__):\n    pass\n'
START = "# /// script\n"
END = "# ///\n"
EMPTY = START + "# dependencies = []\n" + END


def _gate(root: Path, files: dict[str, str]):
    for filename, source in files.items():
        path = root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    for args in (("init", "--quiet"), ("add", "--", *files)):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return check_pep723_imports.run(CheckContext(root))


def test_header_after_a_long_docstring_uses_toml_and_pep508(tmp_path):
    source = (
        f'"""{"Documentation. " * 50}"""\n'
        + dedent('''\
            # /// script
            # requires-python = ">=3.13,<4"
            # dependencies = [
            #   "PyYAML[extra] >= 6 ; python_version >= '3.13'",
            # ]
            # [tool.example]
            # notes = """
            # ///
            # Metadata delimiter inside a TOML multiline value.
            # """
            # ///

            import yaml
            ''')
        + ENTRYPOINT
    )
    result = _gate(tmp_path, {SCRIPT: source})
    assert result.status == "PASS"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "missing required PEP 723 script block"),
        ('example = """\n' + EMPTY + '"""\n', "missing required PEP 723 script block"),
        ("value = (\n" + EMPTY + "None\n)\n", "missing required PEP 723 script block"),
        (
            "@decorate(\n" + EMPTY + "None\n)\ndef sample():\n    pass\n",
            "missing required PEP 723 script block",
        ),
        (
            "@(\n" + EMPTY + "decorate\n)\ndef sample():\n    pass\n",
            "missing required PEP 723 script block",
        ),
        ("\ufeff" + EMPTY, "missing required PEP 723 script block"),
        (START + "# dependencies = []\n", "unclosed PEP 723 script block"),
        (START + "# dependencies = []\n# /// \n", "unclosed PEP 723 script block"),
        (EMPTY + "\n" + EMPTY, "duplicate PEP 723 script block"),
        (START + "# dependencies = [\n" + END, "invalid PEP 723 TOML"),
        (START + "# dependencies = 6\n" + END, "array of requirement strings"),
        (
            START + '# dependencies = ["yaml=>6"]\n' + END,
            "invalid PEP 723 dependency requirement",
        ),
        (
            START + '# requires-python = "3.x"\n' + END,
            "invalid PEP 723 requires-python",
        ),
        (START + "# requires-python = 3\n" + END, "requires-python must be a string"),
        (START + "# tool = 3\n" + END, "tool must be a table"),
    ],
)
def test_invalid_or_missing_required_metadata_fails(tmp_path, text, reason):
    result = _gate(tmp_path, {SCRIPT: text + "\n" + ENTRYPOINT})
    assert result.status == "FAIL"
    assert len(result.lines) == 1
    assert reason in result.lines[0]


def test_ast_imports_of_sibling_helpers_need_a_declared_dependency(tmp_path):
    helper = PurePosixPath(SCRIPT).with_name("helper.py").as_posix()
    result = _gate(
        tmp_path,
        {
            SCRIPT: EMPTY + "\nimport helper\n" + ENTRYPOINT,
            helper: "from yaml import safe_load\n",
        },
    )
    assert result.status == "FAIL"
    assert result.lines == (
        f"{SCRIPT}: imports yaml not declared in PEP 723 dependencies",
    )


def test_helpers_and_repository_only_scripts_can_omit_inline_metadata(tmp_path):
    result = _gate(
        tmp_path,
        {
            SCRIPT: "decoy = 'if __name__ == \"__main__\":'\n",
            "evals/local_only.py": ENTRYPOINT,
        },
    )
    assert result.status == "PASS"
