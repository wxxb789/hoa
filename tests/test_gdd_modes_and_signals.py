"""Behavioral unit tests for mode-driven GDD nonconvergence classification and interrupt levels."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "gdd" / "gdd" / "scripts"


def _load_nonconvergence(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("nonconvergence")


def test_repeated_finding_vs_distinct_defects_and_interrupt_levels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = _load_nonconvergence(monkeypatch)
    sig_a = ("review", "src/parser.py", "missing BOM strip")
    sig_b = ("review", "src/cli.py", "wrong exit code on empty stdin")

    # Separate non-repeating defects across one round do NOT trigger repeated_failure.
    distinct = rules.stop_reasons([
        {"stage": "review", "failures": [sig_a]},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": [sig_b]},
    ])
    assert not any(r["code"] == "repeated_failure" for r in distinct)

    # The same failure signature repeating across inspection rounds triggers repeated_failure
    # with checkpoint_surface interrupt and reset_by_handoff_allowed=False.
    repeated = rules.stop_reasons([
        {"stage": "review", "failures": [sig_a]},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": [sig_a]},
    ])
    assert [r["code"] for r in repeated] == ["repeated_failure"]
    signal_repeat = rules.refusal(repeated)
    assert signal_repeat["status"] == "NONCONVERGENT"
    assert signal_repeat["interrupt_level"] == "checkpoint_surface"
    assert signal_repeat["defect_class"] == "implementation_defect"
    assert signal_repeat["reset_by_handoff_allowed"] is False
    assert signal_repeat["hard_gates_bypassed"] is False
    assert set(signal_repeat["recovery_options"]) >= {
        "redesign",
        "reslice",
        "clarify",
        "justified_retry",
        "abandon",
    }

    # Broken premise / oracle drift escalates to immediate_pause_affected + missing_contract.
    signal_premise = rules.refusal([{"code": "frozen_oracle_drift", "paths": ["oracle.py"]}])
    assert signal_premise["recommended_action"] == "rethink_premise"
    assert signal_premise["interrupt_level"] == "immediate_pause_affected"
    assert signal_premise["defect_class"] == "missing_contract"
    assert signal_premise["reset_by_handoff_allowed"] is False

    # Out-of-scope / diff growth classifies as scope_expansion + checkpoint_surface.
    signal_scope = rules.refusal([{"code": "out_of_scope", "paths": ["unrelated.py"]}])
    assert signal_scope["recommended_action"] == "reverse_align"
    assert signal_scope["interrupt_level"] == "checkpoint_surface"
    assert signal_scope["defect_class"] == "scope_expansion"
    assert signal_scope["reset_by_handoff_allowed"] is False

    # Combined oracle drift + weaker scope/convergence reason MUST prioritize immediate pause.
    signal_combined = rules.refusal([
        {"code": "mixed_without_preserved_challenge"},
        {"code": "frozen_oracle_drift", "paths": ["oracle.py"]},
    ])
    assert signal_combined["recommended_action"] == "rethink_premise"
    assert signal_combined["interrupt_level"] == "immediate_pause_affected"
    assert signal_combined["defect_class"] == "missing_contract"
    assert signal_combined["reset_by_handoff_allowed"] is False

    signal_combined_fix = rules.refusal([
        {"code": "fixes_not_converging"},
        {"code": "frozen_invariant_drift", "paths": ["previous.txt"]},
    ])
    assert signal_combined_fix["recommended_action"] == "rethink_premise"
    assert signal_combined_fix["interrupt_level"] == "immediate_pause_affected"
    assert signal_combined_fix["defect_class"] == "missing_contract"


def test_finding_family_and_per_gate_evidence_attribution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = _load_nonconvergence(monkeypatch)

    # 1. Shifted line number + renumbered ID + severity change + backslash path still map to the same finding family,
    # and an unattributed gate failure is preserved unless gate-evidence.json explicitly covers that gate.
    round1 = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [
                {"id": "R1", "severity": "P1", "location": r"src\parser.py:12", "claim": "missing BOM strip"},
            ],
            "gates": [],
        },
        {},
        None,
        terminal_ok=True,
    )
    round2 = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [
                {"id": "R9", "severity": "P2", "location": "src/parser.py:29:4", "claim": "missing BOM strip"},
            ],
            "gates": [],
        },
        {},
        None,
        terminal_ok=True,
    )
    assert round1 == [("result:finding", "src/parser.py", "missing BOM strip")]
    assert round2 == round1
    reasons = rules.stop_reasons([
        {"stage": "review", "failures": round1},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": round2},
    ])
    assert [r["code"] for r in reasons] == ["repeated_failure"]

    # Legacy 5-tuple persisted finding entries match current 3-tuple families across upgrade.
    legacy_reasons = rules.stop_reasons([
        {
            "stage": "review",
            "failures": [("result:finding", "R1", "P1", r"src\parser.py:12", "missing BOM strip")],
        },
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": round2},
    ])
    assert [r["code"] for r in legacy_reasons] == ["repeated_failure"]

    # 2. Two independent failing gates: finer-grained evidence for pytest MUST NOT suppress a
    # persistently failing independent mypy gate (regression test for R3 finding #7).
    r1_multi = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [
                {"command": "python -m pytest", "exit_code": 1, "counts": "1 failed"},
                {"command": "python -m mypy src", "exit_code": 1, "counts": None},
            ],
        },
        {"failures": [{"gate": "pytest", "path": "tests/test_a.py", "signature": "AssertionError: A"}]},
        None,
        terminal_ok=True,
    )
    r2_multi = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [
                {"command": "python -m pytest", "exit_code": 1, "counts": "1 failed"},
                {"command": "python -m mypy src", "exit_code": 1, "counts": None},
            ],
        },
        {"failures": [{"gate": "pytest", "path": "tests/test_b.py", "signature": "AssertionError: B"}]},
        None,
        terminal_ok=True,
    )
    assert ("result:gate", "python -m mypy src", "1", "") in r1_multi
    assert ("result:gate", "python -m mypy src", "1", "") in r2_multi
    assert not any(f[0] == "result:gate" and "pytest" in f[1] for f in r1_multi)
    multi_reasons = rules.stop_reasons([
        {"stage": "review", "failures": r1_multi},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": r2_multi},
    ])
    assert [r["code"] for r in multi_reasons] == ["repeated_failure"]
    assert ("result:gate", "python -m mypy src", "1", "") in multi_reasons[0]["signatures"]

    # 2b. Unrelated review findings MUST NOT suppress an independent failing gate without gate-evidence.json.
    r1_unrel = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [{"id": "R1", "severity": "P2", "location": "docs/a.md:10", "claim": "bad example"}],
            "gates": [{"command": "python -m mypy src", "exit_code": 1, "counts": None}],
        },
        {},
        None,
        terminal_ok=True,
    )
    r2_unrel = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [{"id": "R2", "severity": "P2", "location": "docs/b.md:20", "claim": "broken link"}],
            "gates": [{"command": "python -m mypy src", "exit_code": 1, "counts": None}],
        },
        {},
        None,
        terminal_ok=True,
    )
    assert ("result:gate", "python -m mypy src", "1", "") in r1_unrel
    unrel_reasons = rules.stop_reasons([
        {"stage": "review", "failures": r1_unrel},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": r2_unrel},
    ])
    assert [r["code"] for r in unrel_reasons] == ["repeated_failure"]
    assert ("result:gate", "python -m mypy src", "1", "") in unrel_reasons[0]["signatures"]

    # 2c. Two commands using the same tool (`pytest tests/unit` vs `pytest tests/integration`):
    # evidence for unit MUST NOT suppress persistent failure of integration.
    r1_same_tool = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [
                {"command": "pytest tests/unit", "exit_code": 1, "counts": "1 failed"},
                {"command": "pytest tests/integration", "exit_code": 1, "counts": "1 failed"},
            ],
        },
        {"failures": [{"gate": "pytest tests/unit", "path": "tests/unit/test_a.py", "signature": "A"}]},
        None,
        terminal_ok=True,
    )
    r2_same_tool = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [
                {"command": "pytest tests/unit", "exit_code": 1, "counts": "1 failed"},
                {"command": "pytest tests/integration", "exit_code": 1, "counts": "1 failed"},
            ],
        },
        {"failures": [{"gate": "pytest tests/unit", "path": "tests/unit/test_b.py", "signature": "B"}]},
        None,
        terminal_ok=True,
    )
    assert ("result:gate", "pytest tests/integration", "1", "1 failed") in r1_same_tool
    assert not any(f[0] == "result:gate" and f[1] == "pytest tests/unit" for f in r1_same_tool)
    same_tool_reasons = rules.stop_reasons([
        {"stage": "review", "failures": r1_same_tool},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": r2_same_tool},
    ])
    assert [r["code"] for r in same_tool_reasons] == ["repeated_failure"]
    assert ("result:gate", "pytest tests/integration", "1", "1 failed") in same_tool_reasons[0]["signatures"]

    # 2d. Launcher value-taking options (`uv run --python 3.13 pytest tests`) still attribute shorthand `pytest` evidence.
    r1_uv = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "uv run --python 3.13 pytest tests", "exit_code": 1, "counts": "1 failed"}],
        },
        {"failures": [{"gate": "pytest", "path": "tests/test_a.py", "signature": "A"}]},
        None,
        terminal_ok=True,
    )
    r2_uv = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "uv run --python 3.13 pytest tests", "exit_code": 1, "counts": "1 failed"}],
        },
        {"failures": [{"gate": "pytest", "path": "tests/test_b.py", "signature": "B"}]},
        None,
        terminal_ok=True,
    )
    assert not rules.stop_reasons([
        {"stage": "review", "failures": r1_uv},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": r2_uv},
    ])

    # 2e. Alternating shorthand (`pytest`) vs full command (`python -m pytest tests`) evidence
    # canonicalizes to the same gate identity so repeated defects are still detected (P2-1).
    r1_alt = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "python -m pytest tests", "exit_code": 1, "counts": "1 failed"}],
        },
        {"failures": [{"gate": "pytest", "path": "tests/test_a.py", "signature": "AssertionError: A"}]},
        None,
        terminal_ok=True,
    )
    r2_alt = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "python -m pytest tests", "exit_code": 1, "counts": "1 failed"}],
        },
        {"failures": [{"gate": "python -m pytest tests", "path": "tests/test_a.py", "signature": "AssertionError: A"}]},
        None,
        terminal_ok=True,
    )
    alt_reasons = rules.stop_reasons([
        {"stage": "review", "failures": r1_alt},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": r2_alt},
    ])
    assert [r["code"] for r in alt_reasons] == ["repeated_failure"]

    # 2f. Quoted whitespace in argv (`pytest "tests/unit cases"` vs `pytest "tests/unit  cases"`)
    # stays distinct so evidence for one does not suppress the other (P2-2).
    r1_quoted = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [
                {"command": 'pytest "tests/unit cases"', "exit_code": 1, "counts": "1 failed"},
                {"command": 'pytest "tests/unit  cases"', "exit_code": 1, "counts": "1 failed"},
            ],
        },
        {"failures": [{"gate": 'pytest "tests/unit cases"', "path": "t.py", "signature": "A"}]},
        None,
        terminal_ok=True,
    )
    assert ('result:gate', 'pytest "tests/unit  cases"', '1', '1 failed') in r1_quoted
    assert not any(f[0] == "result:gate" and f[1] == 'pytest "tests/unit cases"' for f in r1_quoted)

    # 2g. Versioned python / env / `--` launchers (`python3.13 -m pytest`, `env CI=1 python -m pytest`,
    # `uv run -- python -m pytest`) and mypy aggregate count summaries (P2-3, P2-4).
    for cmd in (
        "python3.13 -m pytest tests",
        "env CI=1 python -m pytest tests",
        "uv run -- python -m pytest tests",
    ):
        a = rules._observed_failures(
            {"verdict": "MUST_FIX", "findings": [], "gates": [{"command": cmd, "exit_code": 1, "counts": "1 failed"}]},
            {"failures": [{"gate": "pytest", "path": "tests/t.py", "signature": "A"}]},
            None,
            terminal_ok=True,
        )
        b = rules._observed_failures(
            {"verdict": "MUST_FIX", "findings": [], "gates": [{"command": cmd, "exit_code": 1, "counts": "1 failed"}]},
            {"failures": [{"gate": "pytest", "path": "tests/t.py", "signature": "B"}]},
            None,
            terminal_ok=True,
        )
        assert not rules.stop_reasons([
            {"stage": "review", "failures": a},
            {"stage": "fix", "failures": []},
            {"stage": "review", "failures": b},
        ]), cmd

    mypy_a = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "python -m mypy src", "exit_code": 1, "counts": "Found 1 error in 1 file (checked 12 source files)"}],
        },
        {"failures": [{"gate": "mypy", "path": "src/a.py", "signature": "incompatible assignment"}]},
        None,
        terminal_ok=True,
    )
    mypy_b = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "python -m mypy src", "exit_code": 1, "counts": "Found 1 error in 1 file (checked 12 source files)"}],
        },
        {"failures": [{"gate": "mypy", "path": "src/b.py", "signature": "missing return"}]},
        None,
        terminal_ok=True,
    )
    assert not rules.stop_reasons([
        {"stage": "review", "failures": mypy_a},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": mypy_b},
    ])

    # 3. Single gate whose evidence explains two distinct pytest failures across rounds does NOT false-trigger.
    r1_distinct = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "pytest", "exit_code": 1, "counts": "1 failed, 5 passed in 0.4s"}],
        },
        {"failures": [{"gate": "pytest", "path": "tests/test_a.py", "signature": "AssertionError: A"}]},
        None,
        terminal_ok=True,
    )
    r2_distinct = rules._observed_failures(
        {
            "verdict": "MUST_FIX",
            "findings": [],
            "gates": [{"command": "pytest", "exit_code": 1, "counts": "1 failed, 5 passed in 0.5s"}],
        },
        {"failures": [{"gate": "pytest", "path": "tests/test_b.py", "signature": "AssertionError: B"}]},
        None,
        terminal_ok=True,
    )
    assert not rules.stop_reasons([
        {"stage": "review", "failures": r1_distinct},
        {"stage": "fix", "failures": []},
        {"stage": "review", "failures": r2_distinct},
    ])


def test_check_skill_links_rejects_broken_intra_skill_markdown_links(tmp_path: Path) -> None:
    import sys

    checks_dir = str(ROOT / ".harness" / "checks")
    if checks_dir not in sys.path:
        sys.path.insert(0, checks_dir)
    import check_skill_links

    skills_root = tmp_path / "skills"
    pkg = skills_root / "gdd" / "demo-skill"
    refs = pkg / "references"
    refs.mkdir(parents=True)
    (refs / "valid doc.md").write_text("# Valid\n", encoding="utf-8")
    (refs / "GUIDE.MD").write_text("[broken from upper](missing-upper.MD)\n", encoding="utf-8")
    (pkg / "SKILL.md").write_text(
        "# Demo\n\n"
        "- [good encoded](references/valid%20doc.md#section)\n"
        "- [broken](references/does-not-exist.md)\n"
        "- [broken upper](references/missing.MD)\n"
        "- `[code-example](references/ignored-in-code.md)`\n",
        encoding="utf-8",
    )
    errs = check_skill_links.script_reference_errors(pkg, skills_root)
    assert len(errs) == 3
    joined = "\n".join(errs)
    assert "does-not-exist.md" in joined
    assert "missing.MD" in joined
    assert "missing-upper.MD" in joined
    assert "valid" not in joined
    assert "ignored-in-code.md" not in joined
