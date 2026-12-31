"""The shipped skill catalog passes its own set-level audit."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2] / "skills"
INVENTORY = SKILLS / "agent-equipment" / "hoa-skill-audit" / "scripts" / "inventory.py"


def test_every_shipped_skill_is_audited_without_a_warning_or_error() -> None:
    proc = subprocess.run(
        [sys.executable, str(INVENTORY), "--root", str(SKILLS)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    assert proc.stdout, proc.stderr
    report = json.loads(proc.stdout)
    assert [f for f in report["findings"] if f["severity"] in ("warn", "error")] == []
    assert proc.returncode == 0, proc.stderr
    assert len(report["skills"]) == len(list(SKILLS.glob("*/*/SKILL.md")))
