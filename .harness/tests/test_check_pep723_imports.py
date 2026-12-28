"""Run the portable Python metadata gate against tracked source fixtures."""

from __future__ import annotations

import json
import shutil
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


def _gate(root: Path, files: dict[str, str | bytes]):
    for filename, source in files.items():
        path = root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.encode("utf-8") if isinstance(source, str) else source)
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
        ('example = """\n' + EMPTY + '"""\n', "outside a top-level Python comment"),
        ("value = (\n" + EMPTY + "None\n)\n", "outside a top-level Python comment"),
        (
            "@decorate(\n" + EMPTY + "None\n)\ndef sample():\n    pass\n",
            "outside a top-level Python comment",
        ),
        (
            "@(\n" + EMPTY + "decorate\n)\ndef sample():\n    pass\n",
            "outside a top-level Python comment",
        ),
        ("\ufeff" + EMPTY, "uv did not select the authored PEP 723 header"),
        (START + "# dependencies = []\n", "uv rejected PEP 723 metadata"),
        (START + "# dependencies = []\n# /// \n", "uv rejected PEP 723 metadata"),
        (EMPTY + "\n" + EMPTY, "duplicate PEP 723 script block"),
        (START + "# dependencies = [\n" + END, "uv rejected PEP 723 metadata"),
        (START + "# dependencies = 6\n" + END, "uv rejected PEP 723 metadata"),
        (
            START + '# dependencies = ["yaml=>6"]\n' + END,
            "uv rejected PEP 723 metadata",
        ),
        (
            START + '# requires-python = "3.x"\n' + END,
            "uv rejected PEP 723 metadata",
        ),
        (START + "# requires-python = 3\n" + END, "uv rejected PEP 723 metadata"),
        (START + "# tool = 3\n" + END, "uv rejected PEP 723 metadata"),
        ('example = """\n' + EMPTY + '"""\n\n' + EMPTY, "uv rejected PEP 723 metadata"),
        ("value = (\n" + EMPTY + "None\n)\n\n" + EMPTY, "uv rejected PEP 723 metadata"),
        (
            'example = """ # /// script\n"""\n\n' + EMPTY,
            "uv did not select the authored",
        ),
        (
            'example = """\n' + EMPTY + '"""\n\n# /// example\n' + EMPTY,
            "uv selected a different PEP 723 opener",
        ),
        (
            START + "# [tool.uv]\n# offlinee = true\n" + END,
            "uv rejected PEP 723 metadata",
        ),
        (EMPTY.replace("\n", "\r"), "uv did not select the authored"),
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


@pytest.mark.parametrize("script", [SCRIPT, "scripts/opt_in.py", "evals/opt_in.py"])
def test_bom_does_not_hide_an_authored_opt_in_header(tmp_path, script):
    result = _gate(tmp_path, {script: "\ufeff" + EMPTY})
    assert result.status == "FAIL"
    assert result.lines == (f"{script}: uv did not select the authored PEP 723 header",)


def test_bom_before_multiline_fstring_preserves_tokens_and_header_offset(tmp_path):
    source = '\ufefff"{\n    1\n}"\n\n' + EMPTY + ENTRYPOINT
    assert _gate(tmp_path, {SCRIPT: source}).status == "PASS"


def test_native_parser_only_reads_metadata_not_scripts_or_requirement_urls(tmp_path):
    source = (
        '"""prélude"""\n\n'
        + START
        + '# dependencies = ["PyYAML @ https://example.invalid/never.whl"]\n'
        + END
        + 'raise RuntimeError("never execute the inspected script")\n'
        + "import yaml\n"
        + ENTRYPOINT
    ).replace("\n", "\r\n")
    assert _gate(tmp_path, {SCRIPT: source.encode("utf-8")}).status == "PASS"


def test_missing_native_parser_fails_closed(tmp_path, monkeypatch):
    target = tmp_path / "redirected-target"
    monkeypatch.setenv("CARGO_TARGET_DIR", str(target))
    result = _gate(tmp_path, {SCRIPT: EMPTY + ENTRYPOINT})
    assert result.status == "FAIL" and result.setup_error
    assert str(target / "debug") in result.detail


def test_redirected_native_parser_rejects_stale_build(tmp_path, monkeypatch):
    binary = check_pep723_imports._native_binary()
    crate = tmp_path / "native"
    shutil.copytree(
        check_pep723_imports.NATIVE_DIR, crate, ignore=shutil.ignore_patterns("target")
    )
    monkeypatch.setenv("CARGO_TARGET_DIR", str(binary.parent.parent))
    monkeypatch.setattr(check_pep723_imports, "NATIVE_DIR", crate)
    root = tmp_path / "scripts-root"
    source = {SCRIPT: EMPTY + ENTRYPOINT}
    baseline = _gate(root, source)
    assert baseline.status == "PASS", baseline.detail

    for path, addition in (
        ("src/main.rs", b"\n// Edited.\n"),
        ("Cargo.lock", b"\n# Edited.\n"),
        ("src/new_module.rs", b"pub const NEW: bool = true;\n"),
    ):
        build_input = crate / path
        original = build_input.read_bytes() if build_input.exists() else None
        build_input.write_bytes((original or b"") + addition)
        result = _gate(root, source)
        assert result.status == "FAIL" and result.setup_error, path
        assert str(binary) in result.detail
        if original is None:
            build_input.unlink()
        else:
            build_input.write_bytes(original)

    config = crate / ".cargo" / "config.toml"
    config.parent.mkdir(exist_ok=True)
    target = json.dumps(binary.parent.parent.as_posix())
    config.write_text(f"[build]\ntarget-dir = {target}\n", encoding="utf-8")
    monkeypatch.delenv("CARGO_TARGET_DIR", raising=False)
    monkeypatch.delenv("CARGO_BUILD_TARGET_DIR", raising=False)
    result = _gate(root, source)
    assert result.status == "FAIL" and result.setup_error
    assert str(binary) in result.detail


def test_native_results_stay_with_their_own_scripts(tmp_path):
    good = "scripts/declared.py"
    wrong_tool = "scripts/invalid.py"
    missing_dep = "scripts/undeclared.py"
    result = _gate(
        tmp_path,
        {
            good: START + '# dependencies = ["PyYAML"]\n' + END + "import yaml\n",
            wrong_tool: START + "# [tool.uv]\n# offlinee = true\n" + END,
            missing_dep: EMPTY + "import yaml\n",
        },
    )
    assert result.status == "FAIL"
    assert len(result.lines) == 2
    assert result.lines[0].startswith(f"{wrong_tool}: uv rejected PEP 723 metadata:")
    assert result.lines[1] == (
        f"{missing_dep}: imports yaml not declared in PEP 723 dependencies"
    )


def test_header_below_the_project_floor_fails(tmp_path):
    floor = '[project]\nname = "x"\nrequires-python = ">=3.14"\n'
    low = (
        START + '# requires-python = ">=3.13"\n# dependencies = []\n' + END + ENTRYPOINT
    )
    result = _gate(tmp_path, {"pyproject.toml": floor, SCRIPT: low})
    assert result.status == "FAIL"
    assert any("below the project floor >=3.14" in line for line in result.lines)


def test_header_at_the_project_floor_passes(tmp_path):
    floor = '[project]\nname = "x"\nrequires-python = ">=3.14"\n'
    ok = (
        START + '# requires-python = ">=3.14"\n# dependencies = []\n' + END + ENTRYPOINT
    )
    assert _gate(tmp_path, {"pyproject.toml": floor, SCRIPT: ok}).status == "PASS"


def test_floor_is_parsed_from_toml_not_from_its_spelling(tmp_path):
    floor = "[project]\nname = 'x'\nrequires-python = '>= 3.14'\n"
    single = (
        START
        + "# requires-python = '>=3.14,<4'\n# dependencies = []\n"
        + END
        + ENTRYPOINT
    )
    assert _gate(tmp_path, {"pyproject.toml": floor, SCRIPT: single}).status == "PASS"


def test_single_quoted_project_floor_still_enforces(tmp_path):
    floor = "[project]\nname = 'x'\nrequires-python = '>=3.14'\n"
    low = (
        START + "# requires-python = '>=3.13'\n# dependencies = []\n" + END + ENTRYPOINT
    )
    assert _gate(tmp_path, {"pyproject.toml": floor, SCRIPT: low}).status == "FAIL"


def test_floor_reads_past_a_delimiter_inside_a_toml_string(tmp_path):
    floor = '[project]\nname = "x"\nrequires-python = ">=3.14"\n'
    header = (
        START
        + '# requires-python = ">=3.14"\n# dependencies = []\n'
        + '# [tool.example]\n# notes = """\n# ///\n# """\n'
        + END
    )
    assert (
        _gate(tmp_path, {"pyproject.toml": floor, SCRIPT: header + ENTRYPOINT}).status
        == "PASS"
    )


def test_floor_ignores_trailing_zero_parts(tmp_path):
    floor = '[project]\nname = "x"\nrequires-python = ">=3.14.0"\n'
    ok = (
        START + '# requires-python = ">=3.14"\n# dependencies = []\n' + END + ENTRYPOINT
    )
    assert _gate(tmp_path, {"pyproject.toml": floor, SCRIPT: ok}).status == "PASS"
