"""What `lib/affected.py` counts as an input of a test file, through its public functions.

Each row is a small repository given as source text. A skipped literal must not make an input, and
the same spelling used to read, run or load a file still must.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib import affected  # noqa: E402  # pyright: ignore[reportImplicitRelativeImport]

PACKAGE = "skills/cat/widget/"
SCRIPTS = PACKAGE + "scripts/"


def reads(files: dict[str, str], test: str) -> set[str]:
    blobs = {path: str(number) for number, path in enumerate(files)}
    graph = affected.build(files, blobs, lambda path: files[path].encode(), {})
    return affected.inputs(graph, test).read - {test}


def package(source: str) -> dict[str, str]:
    """A skill package whose `run.py` is `source`, and a test that imports it."""
    return {
        SCRIPTS + "run.py": source,
        SCRIPTS + "widget.py": "",
        SCRIPTS + "other.py": "",
        SCRIPTS + "routes/alpha.py": "",
        PACKAGE + "tests/test_run.py": "import run\n",
    }


@pytest.mark.parametrize(
    ("source", "names"),
    [
        # A docstring is documentation; the same words passed to code name the file.
        ('"""Formats what widget.py prints."""\n', False),
        ('def f() -> None:\n    """Like widget.py."""\n', False),
        ('class C:\n    """Like widget.py."""\n', False),
        ('LAUNCH = ["python", "widget.py"]\n', True),
        ('def f() -> None:\n    run("widget.py")\n', True),
        ('"""Like other.py."""\nNAME = "widget.py"\n', True),
        # The skill's own name is that name only where its position says so.
        ('skill_config.resolve("widget", "KEY")\n', False),
        ('skill_config.explain("widget", "KEY")\n', False),
        ('skill_config.config_path("widget")\n', False),
        ('os.path.join(state, "hoa", "widget", "ledger.tsv")\n', False),
        ('RUNS = STATE / "hoa" / "widget" / "runs"\n', False),
        # Anywhere else it may be a module name, however the file goes on to load it.
        (
            'name = "widget"\n'
            'runpy.run_path(Path(__file__).with_name(name).with_suffix(".py"))\n',
            True,
        ),
        ('name = "widget"\nimportlib.util.spec_from_file_location(name, path)\n', True),
        ('SourceFileLoader("widget", str(path)).load_module()\n', True),
        ('runpy.run_path((HERE / "widget").with_suffix(".py"))\n', True),
        ('registry.resolve("widget", root)\n', True),
        ('skill_config.resolve(skill, "widget")\n', True),
        ('skill_config.resolve("widget", "KEY")\nNAME = "widget"\n', True),
    ],
)
def test_a_docstring_or_the_skills_own_name_is_not_a_read(
    source: str, names: bool
) -> None:
    found = reads(package(source), PACKAGE + "tests/test_run.py")
    assert (SCRIPTS + "widget.py" in found) is names


WHOLE = {
    "widget/scripts/" + name for name in ("other.py", "routes/alpha.py", "widget.py")
}
ROUTES = {"widget/scripts/routes/alpha.py"}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A path that goes on from the file's own directory reads what it leads to.
        ('P = ROOT / "widget" / "scripts" / "routes"\n', ROUTES),
        ('P = Path(ROOT, "scripts", "routes")\n', ROUTES),
        (
            'P = os.path.join(ROOT, "scripts", "other.py")\n',
            {"widget/scripts/other.py"},
        ),
        (
            'P = os.path.join(SKILL, "..", "gadget", "scripts", "tool.py")\n',
            {"gadget/scripts/tool.py"},
        ),
        ('P = SCRIPT_DIR / "routes"\n', ROUTES),
        # The whole directory is read when the path stops there, lists it, or may lead anywhere.
        ('P = ROOT / "scripts"\n', WHOLE),
        ('P = Path(ROOT, "scripts", "*.py")\n', WHOLE),
        ('P = os.path.join(ROOT, "scripts", name)\n', WHOLE),
        ('P = ROOT / "scripts" / ".." / "scripts"\n', WHOLE),
        ('P = ROOT / "scripts" / "assets"\n', WHOLE),
        ('P = ROOT / "scripts" / "gone.py"\n', WHOLE),
    ],
)
def test_a_path_reads_where_it_leads(source: str, expected: set[str]) -> None:
    files = {**package(source), "skills/cat/gadget/scripts/tool.py": ""}
    found = reads(files, PACKAGE + "tests/test_run.py") - {SCRIPTS + "run.py"}
    assert found == {"skills/cat/" + name for name in expected}


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        # The graph's registry says which files other files read; it reads none of them.
        ("affected", {"tools/helper.py"}),
        # The same tables anywhere else name the files they spell.
        ("tables", {"tools/helper.py", "tools/scan.py"}),
    ],
)
def test_the_registry_makes_no_reads_of_its_own(
    module: str, expected: set[str]
) -> None:
    source = (
        'SCANS: dict[str, tuple[str, ...]] = {"tools/scan.py": ("assets/**",)}\n'
        'OTHER = "tools/helper.py"\n'
    )
    files = {
        f".harness/lib/{module}.py": source,
        "tools/scan.py": "",
        "tools/helper.py": "",
        "tests/test_gate.py": f"import {module}\n",
    }
    found = reads(files, "tests/test_gate.py") - {f".harness/lib/{module}.py"}
    assert found == expected


def test_a_module_loaded_by_name_after_a_sys_path_insert_is_read() -> None:
    files = {
        SCRIPTS + "run.py": "",
        "tests/test_load.py": (
            "import importlib\nimport sys\n\n"
            'sys.path.insert(0, str(ROOT / "skills" / "cat" / "widget" / "scripts"))\n'
            'RUN = importlib.import_module("run")\n'
        ),
    }
    assert reads(files, "tests/test_load.py") == {SCRIPTS + "run.py"}
