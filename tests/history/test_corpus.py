"""Every corpus case replays to its claims, and every replay keeps the corpus-wide properties.

A case's ``claims.json`` names only the facts that case exists to prove; properties every case
shares (exit codes, no traceback, the manifest equals stdout, no planted secret in any output)
are checked here once per replay instead of being re-pinned in each case. Add a case by adding a
directory; never by adding code. Re-record claim values only on purpose, with
``HOA_UPDATE_GOLDEN=1`` (the diff is the review); that never adds or removes an address.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import corpus_runner as cr
from hoa_cli.history.redact import SECRET_PATTERNS


def _planted(case: Path) -> set[str]:
    return {
        match.group(0)
        for path in cr.input_files(case)
        for pattern, _ in SECRET_PATTERNS
        for match in pattern.finditer(
            cr.plant_tokens(path.read_bytes()).decode("utf-8", "replace")
        )
    }


@pytest.mark.parametrize(
    "case", cr.cases(), ids=lambda p: p.relative_to(cr.CORPUS).as_posix()
)
def test_case_replays_to_its_claims(case: Path, tmp_path: Path) -> None:
    observed = cr.replay(case, tmp_path)
    steps = cr.load(case)["steps"]
    for n, (step, seen) in enumerate(zip(steps, observed, strict=True), 1):
        assert seen["rc"] == step["rc"], f"step {n}: {seen['stderr']}"
        assert "Traceback" not in seen["stderr"], f"step {n}"
        for name, value in seen["files"].items():
            if name.endswith("/extract-manifest.json"):
                assert value == seen["stdout"], f"step {n}: {name}"
    leaked = [s[:8] for s in _planted(case) if s in json.dumps(observed)]
    assert not leaked
    if os.environ.get("HOA_UPDATE_GOLDEN") == "1":
        cr.write_claims(case, observed)
    assert cr.mismatches(case, observed) == {}
