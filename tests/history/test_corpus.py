"""Every corpus case replays to its golden observation.

Add a case by adding a directory; never by adding code. Regenerate a golden only on purpose,
with ``HOA_UPDATE_GOLDEN=1`` (the diff is the review).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import corpus_runner as cr
from hoa_cli.history.redact import SECRET_PATTERNS


@pytest.mark.parametrize(
    "case", cr.cases(), ids=lambda p: p.relative_to(cr.CORPUS).as_posix()
)
def test_case_replays_to_its_golden(case: Path, tmp_path: Path) -> None:
    """The replay matches the golden, and no secret planted in the input reaches any output."""
    observed = cr.replay(case, tmp_path)
    planted = {
        match.group(0)
        for path in case.rglob("*")
        if path.is_file() and path.name not in ("expected.json", "case.json")
        for pattern, _ in SECRET_PATTERNS
        for match in pattern.finditer(
            cr.plant_tokens(path.read_bytes()).decode("utf-8", "replace")
        )
    }
    seen = json.dumps(observed)
    assert not [secret[:8] for secret in planted if secret in seen]
    if os.environ.get("HOA_UPDATE_GOLDEN") == "1":
        cr.write_golden(case, observed)
    expected = cr.golden(case)
    assert expected is not None, (
        f"{case}: no expected.json; run with HOA_UPDATE_GOLDEN=1"
    )
    assert json.loads(json.dumps(cr.digest(observed))) == expected
