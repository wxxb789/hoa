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
    distinct = rules.stop_reasons(
        [
            {"stage": "review", "failures": [sig_a]},
            {"stage": "fix", "failures": []},
            {"stage": "review", "failures": [sig_b]},
        ]
    )
    assert not any(r["code"] == "repeated_failure" for r in distinct)

    # The same failure signature repeating across inspection rounds triggers repeated_failure
    # with checkpoint_surface interrupt and reset_by_handoff_allowed=False.
    repeated = rules.stop_reasons(
        [
            {"stage": "review", "failures": [sig_a]},
            {"stage": "fix", "failures": []},
            {"stage": "review", "failures": [sig_a]},
        ]
    )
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
    signal_premise = rules.refusal(
        [{"code": "frozen_oracle_drift", "paths": ["oracle.py"]}]
    )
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
    signal_combined = rules.refusal(
        [
            {"code": "mixed_without_preserved_challenge"},
            {"code": "frozen_oracle_drift", "paths": ["oracle.py"]},
        ]
    )
    assert signal_combined["recommended_action"] == "rethink_premise"
    assert signal_combined["interrupt_level"] == "immediate_pause_affected"
    assert signal_combined["defect_class"] == "missing_contract"
    assert signal_combined["reset_by_handoff_allowed"] is False

    signal_combined_fix = rules.refusal(
        [
            {"code": "fixes_not_converging"},
            {"code": "frozen_invariant_drift", "paths": ["previous.txt"]},
        ]
    )
    assert signal_combined_fix["recommended_action"] == "rethink_premise"
    assert signal_combined_fix["interrupt_level"] == "immediate_pause_affected"
    assert signal_combined_fix["defect_class"] == "missing_contract"


def test_linked_worktree_shares_repo_identity_and_oracle_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os
    import subprocess

    monkeypatch.syspath_prepend(str(SCRIPTS))
    repo_identity = importlib.import_module("repo_identity")
    rules = importlib.import_module("nonconvergence")
    for key in list(os.environ):
        if key.startswith(("GIT_", "GDD_", "XDG_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)

    main_repo = tmp_path / "primary-repo"
    main_repo.mkdir()
    subprocess.run(
        ["git", "-C", str(main_repo), "init", "-q", "-b", "main", "--template="],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(main_repo), "config", "user.name", "t"], check=True
    )
    subprocess.run(
        ["git", "-C", str(main_repo), "config", "user.email", "t@example.invalid"],
        check=True,
    )
    (main_repo / "a.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(main_repo), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(main_repo), "commit", "-q", "-m", "init"], check=True
    )

    linked = tmp_path / "linked-handoff-wt"
    subprocess.run(
        [
            "git",
            "-C",
            str(main_repo),
            "worktree",
            "add",
            "-q",
            "-b",
            "wt-branch",
            str(linked),
        ],
        check=True,
    )
    try:
        assert (
            repo_identity.normalize_repo(str(main_repo))
            == repo_identity.normalize_repo(str(linked))
            == "primary-repo"
        )
        assert repo_identity.repo_common_root(
            str(main_repo)
        ) == repo_identity.repo_common_root(str(linked))
        assert rules._oracle_path(main_repo, "0099") == rules._oracle_path(
            linked, "0099"
        )
        # Cross-worktree absolute verifier paths (including --opt=/wt-a/...) must fail closed.
        (main_repo / "oracle.py").write_text("assert True\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(main_repo), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(main_repo), "commit", "-q", "-m", "add oracle"],
            check=True,
        )
        rules.freeze_oracle(
            main_repo,
            "0098",
            ["make", f"--directory={main_repo}", "test"],
            ["oracle.py"],
        )
        with pytest.raises(ValueError, match="binds absolute path"):
            rules.load_oracle(linked, "0098")
    finally:
        subprocess.run(
            ["git", "-C", str(main_repo), "worktree", "remove", "--force", str(linked)],
            check=False,
        )


def test_finding_family_and_aggregate_gate_nonconvergence_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = _load_nonconvergence(monkeypatch)
    assert rules._strip_line_col("src/a.py:10:5") == "src/a.py"
    assert rules._strip_line_col(r"C:\repo\a.py") == "C:/repo/a.py"
    assert rules._strip_line_col(r"C:\repo\a.py:42") == "C:/repo/a.py"
    r1 = {
        "verdict": "MUST_FIX",
        "findings": [
            {
                "id": "R1",
                "severity": "P1",
                "location": "src/a.py:10:5",
                "claim": "null deref on empty payload",
                "fix": "guard",
            },
        ],
        "gates": [{"command": "pytest", "exit_code": 1, "counts": "1 failed"}],
    }
    # Round 2 renumbers ID, changes severity, shifts line number -> SAME finding family -> repeated_failure!
    r2_same_family = {
        "verdict": "MUST_FIX",
        "findings": [
            {
                "id": "R9",
                "severity": "P2",
                "location": "src/a.py:42:9",
                "claim": "null deref on empty payload",
                "fix": "guard",
            },
        ],
        "gates": [{"command": "pytest", "exit_code": 1, "counts": "1 failed"}],
    }
    # Round 2 fixes bug A and finds genuinely distinct bug B even though aggregate gate count is still "1 failed".
    r2_distinct = {
        "verdict": "MUST_FIX",
        "findings": [
            {
                "id": "R2",
                "severity": "P1",
                "location": "src/b.py:5",
                "claim": "missing timeout option",
                "fix": "add",
            },
        ],
        "gates": [{"command": "pytest", "exit_code": 1, "counts": "1 failed"}],
    }
    f1 = rules._observed_failures(r1, {}, None, terminal_ok=True)
    f2_same = rules._observed_failures(r2_same_family, {}, None, terminal_ok=True)
    f2_distinct = rules._observed_failures(r2_distinct, {}, None, terminal_ok=True)

    assert [
        r["code"]
        for r in rules.stop_reasons(
            [
                {"stage": "review", "failures": f1},
                {"stage": "fix", "failures": []},
                {"stage": "review", "failures": f2_same},
            ]
        )
    ] == ["repeated_failure"]
    assert not any(
        r["code"] == "repeated_failure"
        for r in rules.stop_reasons(
            [
                {"stage": "review", "failures": f1},
                {"stage": "fix", "failures": []},
                {"stage": "review", "failures": f2_distinct},
            ]
        )
    )
    # Non-aggregate failing gates (e.g. mypy error) are retained even when findings exist,
    # while aggregate counts are suppressed when gate-evidence.json already supplies specific failures.
    r_mypy = {
        "verdict": "MUST_FIX",
        "findings": [
            {
                "id": "R1",
                "severity": "P2",
                "location": "src/x.py:1",
                "claim": "style note",
                "fix": "fix",
            },
        ],
        "gates": [
            {
                "command": "mypy src/api.py",
                "exit_code": 1,
                "counts": "incompatible return type",
            }
        ],
    }
    f_mypy = rules._observed_failures(r_mypy, {}, None, terminal_ok=True)
    assert ("result:gate", "mypy src/api.py", "1", "incompatible return type") in f_mypy
    ev_a = {"failures": [{"gate": "pytest", "path": "a.py", "signature": "err-a"}]}
    ev_b = {"failures": [{"gate": "pytest", "path": "b.py", "signature": "err-b"}]}
    g_only = {
        "verdict": "MUST_FIX",
        "findings": [],
        "gates": [{"command": "pytest", "exit_code": 1, "counts": "1 failed"}],
    }
    fa = rules._observed_failures(g_only, ev_a, None, terminal_ok=True)
    fb = rules._observed_failures(g_only, ev_b, None, terminal_ok=True)
    assert not any(
        r["code"] == "repeated_failure"
        for r in rules.stop_reasons(
            [
                {"stage": "review", "failures": fa},
                {"stage": "fix", "failures": []},
                {"stage": "review", "failures": fb},
            ]
        )
    )
    # Specific test-name counts are retained, while counts=None is suppressed when findings pin defects.
    r_specific = {
        "verdict": "MUST_FIX",
        "findings": [
            {
                "id": "R1",
                "severity": "P2",
                "location": "src/x.py:1",
                "claim": "note",
                "fix": "fix",
            },
        ],
        "gates": [
            {
                "command": "pytest",
                "exit_code": 1,
                "counts": "1 failed: tests/test_api.py::test_timeout",
            },
            {"command": "pytest", "exit_code": 1, "counts": None},
        ],
    }
    f_spec = rules._observed_failures(r_specific, {}, None, terminal_ok=True)
    assert (
        "result:gate",
        "pytest",
        "1",
        "1 failed: tests/test_api.py::test_timeout",
    ) in f_spec
    assert ("result:gate", "pytest", "1", "") not in f_spec
    # Legacy 5-tuple persisted finding matches current 3-tuple finding family across upgrade.
    legacy = {
        "stage": "review",
        "failures": [["result:finding", "R1", "P1", r"src\a.py:10", "null deref"]],
    }
    current = {
        "stage": "review",
        "failures": [["result:finding", "src/a.py", "null deref"]],
    }
    assert [
        r["code"]
        for r in rules.stop_reasons([legacy, {"stage": "fix", "failures": []}, current])
    ] == ["repeated_failure"]
