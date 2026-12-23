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


def test_check_skill_links_rejects_broken_intra_skill_markdown_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / ".harness" / "checks"))
    check_skill_links = importlib.import_module("check_skill_links")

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
        "- [Document identifier](urn:example:manual.md)\n"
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
    assert "urn:example" not in joined
    assert "manual.md" not in joined
