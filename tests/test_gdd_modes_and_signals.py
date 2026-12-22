"""Unit tests for mode-driven GDD nonconvergence classification, interrupt levels, and cadence retirement."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "gdd" / "gdd" / "scripts"


def _load_nonconvergence(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("nonconvergence")


def test_repeated_finding_vs_distinct_defects_and_interrupt_levels(monkeypatch):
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


def test_two_rhythm_cadence_retired_from_live_gdd_and_docs():
    forbidden = re.compile(r"(two[- ]rhythm\s+cadence|rhythm\s*[12]\b|every\s+1[–-]2\s+days)", re.I)
    live_targets = [
        ROOT / "skills" / "gdd" / "gdd" / "SKILL.md",
        ROOT / "skills" / "gdd" / "gdd" / "references" / "phases" / "00-contract.md",
        ROOT / "skills" / "gdd" / "gdd" / "references" / "phases" / "03-simplify-apply.md",
        ROOT / "skills" / "gdd" / "gdd" / "references" / "phases" / "04-review-fix.md",
        ROOT / "skills" / "gdd" / "gdd-consolidate" / "SKILL.md",
        ROOT / "skills" / "gdd" / "gdd-consolidate" / "scripts" / "batch_audit.py",
        ROOT / "docs" / "development-paradigm.md",
        ROOT / "docs" / "development-paradigm.zh-CN.md",
        ROOT / "README.md",
        ROOT / "README.zh-CN.md",
        ROOT / "llms.txt",
    ]
    for path in live_targets:
        text = path.read_text(encoding="utf-8")
        match = forbidden.search(text)
        assert match is None, f"stale Two-Rhythm Cadence wording {match.group(0)!r} in {path}"
