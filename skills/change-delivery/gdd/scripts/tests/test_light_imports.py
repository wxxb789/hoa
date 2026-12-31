"""`gdd.py --help` and light verbs do not import the runner, the nonconvergence engine or the freeze gate.

On Python 3.15 `__lazy_modules__` defers those imports until a verb uses them (PEP 810). An eager
import that creeps back in (a module-level call into one of them, or a parser builder that touches
one) costs every invocation and every CLI test about 0.3 s. Older interpreters ignore the attribute,
so this contract applies on 3.15 and later.
"""

from __future__ import annotations

import sys
from pathlib import Path

import gdd_process
import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
HEAVY = ("agent_run", "freeze_gate", "nonconvergence")


@pytest.mark.skipif(sys.version_info < (3, 15), reason="PEP 810 lazy imports start in 3.15")
@pytest.mark.parametrize("argv", [["--help"], ["status", "--help"], ["commit", "--help"]])
def test_light_invocations_leave_heavy_modules_unimported(argv: list[str]) -> None:
    proc = gdd_process.run(
        [sys.executable, "-X", "importtime", str(SCRIPTS / "gdd.py"), *argv],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    imported = {line.rsplit("|", 1)[-1].strip() for line in proc.stderr.splitlines() if "|" in line}
    assert imported & set(HEAVY) == set()
    assert "usage:" in proc.stdout
