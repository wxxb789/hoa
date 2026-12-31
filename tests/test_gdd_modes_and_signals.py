"""Behavioral unit tests for mode-driven GDD nonconvergence classification and interrupt levels."""

from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "change-delivery" / "gdd" / "scripts"


def _load_nonconvergence(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("nonconvergence")


@pytest.fixture
def make_result(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    stage_result = importlib.import_module("stage_result")
    schema = json.loads(Path(stage_result.SCHEMA).read_text(encoding="utf-8"))

    def build(*, stage="review", gates=(), findings=()):
        result = {
            "stage": stage, "verdict": "MUST_FIX" if stage == "review" else "BLOCKED",
            "summary": "Observed failures", "changed_files": [], "unmet_criteria": [],
            "gates": list(gates), "findings": list(findings),
        }
        assert stage_result.error(result, schema) == ""
        return result

    return build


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


@pytest.mark.parametrize("persisted", ["observed", "current", "legacy"])
def test_finding_family_ignores_metadata_and_line_movement(monkeypatch, make_result, persisted):
    rules = _load_nonconvergence(monkeypatch)
    old = {"id": "R1", "severity": "P1", "location": "  src\\parser.py:14:2  ", "claim": "wrong  reader", "fix": None}

    def observe(row):
        return rules._observed_failures(make_result(findings=[row]), terminal_ok=False)

    if persisted == "legacy":
        previous = [["result:finding", old["id"], old["severity"], old["location"], old["claim"]]]
    elif persisted == "current":
        previous = [["result:finding", old["location"], old["claim"]]]
    else:
        previous = observe(old)
    current = {"id": "R2", "severity": "P2", "location": "src/parser.py:28:9", "claim": "wrong reader", "fix": None}
    history = [{"stage": "review", "failures": previous}, {"stage": "review", "failures": observe(current)}]
    assert rules.stop_reasons(history) == [
        {"code": "repeated_failure", "signatures": [("result:finding", "src/parser.py", "wrong reader")]},
    ]
    for changed in ({"location": "src/other.py:28:9"}, {"claim": "wrong writer"}):
        history[-1]["failures"] = observe({**current, **changed})
        assert rules.stop_reasons(history) == []


@pytest.mark.parametrize("location, path", [
    ("./src/parser.py:14", "src/parser.py"),
    ("src//parser.py:28", "src/parser.py"),
    ("src/parser.py:14:", "src/parser.py"),
    (r"src\parser.py:29:4", "src/parser.py"),
    (r"C:\src\parser.py:14:2", "C:/src/parser.py"),
])
def test_finding_family_canonicalizes_location(monkeypatch, make_result, location, path):
    rules = _load_nonconvergence(monkeypatch)
    result = make_result(findings=[{
        "id": "R1", "severity": "P2", "location": location, "claim": "wrong  reader", "fix": None,
    }])
    assert rules._observed_failures(result, terminal_ok=False) == [
        ("result:finding", path, "wrong reader"),
    ]


@pytest.mark.parametrize("state, wrong_head, blocking", [
    ({"state": "done", "exit": 1}, True, "oracle_head_mismatch"),
    ({"state": "done", "exit": 1}, False, "stage_terminal_exit_unverified"),
    ({"state": "running"}, False, "previous_attempt_not_terminal"),
])
def test_reconcile_keeps_frozen_drift_with_attempt_refusals(tmp_path, monkeypatch, state, wrong_head, blocking):
    rules = _load_nonconvergence(monkeypatch)
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    ledger = tmp_path / "ledger.tsv"
    run_root = tmp_path / "runs"
    monkeypatch.setenv("GDD_STATE_FILE", str(ledger))
    monkeypatch.setenv("GDD_RUN_ROOT", str(run_root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-q", "--template=")
    for name in ("oracle.py", "invariant.txt"):
        (repo / name).write_bytes(b"original")
    git("add", "--", "oracle.py", "invariant.txt")
    git("-c", "user.name=Test Operator", "-c", "user.email=operator@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "freeze inputs")
    rules.freeze_oracle(repo, "0123", ["python", "oracle.py"], ["oracle.py"], manifest={"paths": ["invariant.txt"]})
    oracle = rules.load_oracle(repo, "0123")
    name = "repo-0123-implement-a1"
    run_dir = run_root / "2026-01-01" / name
    run_dir.mkdir(parents=True)
    (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    rules.record_dispatch(oracle, name, run_dir, run_root, "implement", None)
    ledger.write_text(f"repo\tgoal\tstage\tnote\nrepo\t0123\timplement\trun={name}\n", encoding="utf-8")
    for path in (*oracle.targets, *oracle.invariants):
        (repo / path).write_bytes(b"changed")

    target_head = "0" * len(oracle.base) if wrong_head else None
    verification, reasons, _ = rules.reconcile(oracle, "repo", "review", target_head=target_head)
    assert verification is None
    assert {row["code"]: row.get("paths") for row in reasons} == {
        blocking: None,
        "frozen_oracle_drift": ["oracle.py"],
        "frozen_invariant_drift": ["invariant.txt"],
    }
    signal = rules.refusal(reasons)
    assert (signal["interrupt_level"], signal["recommended_action"], signal["defect_class"]) == (
        "immediate_pause_affected", "rethink_premise", "missing_contract",
    )


def test_worktree_repository_identity_uses_git_common_directory(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    identity = importlib.import_module("repo_identity")
    for key, dirname in (("HOME", "home"), ("USERPROFILE", "home"), ("XDG_CONFIG_HOME", "config"),
                         ("XDG_STATE_HOME", "state"), ("GDD_REPO_ROOT", ".")):
        monkeypatch.setenv(key, str(tmp_path / dirname))

    def git(repo, *args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    primary, worktree = tmp_path / "primary", tmp_path / "linked with space"
    primary.mkdir()
    git(primary, "init", "-q", "--template=")
    git(primary, "-c", "user.name=Test Operator", "-c", "user.email=operator@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "seed")
    git(primary, "worktree", "add", "--detach", str(worktree))
    separate, common = tmp_path / "separate-checkout", tmp_path / "git-metadata"
    separate.mkdir()
    git(separate, "init", "-q", "--template=", "--separate-git-dir", str(common))
    unrelated = tmp_path / "unrelated.git"
    git(tmp_path, "init", "-q", "--bare", "--template=", str(unrelated))

    assert identity.repo_common_root(primary) == identity.repo_common_root(worktree) == str(primary.resolve())
    assert identity.repo_common_root(separate) == str(common.resolve())
    assert identity.repo_common_root(unrelated) == str(unrelated.resolve())
    assert identity.normalize_repo(worktree.name) == primary.name
    assert identity.normalize_repo(separate.name, default_root=tmp_path) == common.name
    assert set(identity.repo_worktree_paths(worktree)) == {primary.resolve(), worktree.resolve()}
    canonical, *aliases = identity.repo_legacy_names(worktree.name)
    assert (canonical, *aliases) == (primary.name, worktree.name)
    nested = worktree / "source-directory"
    nested.mkdir()
    assert nested.resolve() in identity.repo_worktree_paths(nested)
    assert identity.repo_legacy_names(str(nested)) == (canonical, *aliases)
    assert identity.repo_legacy_names("unresolved-short-name") == ("unresolved-short-name",)


def test_check_skill_links_rejects_broken_intra_skill_markdown_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / ".harness" / "checks"))
    check_skill_links = importlib.import_module("check_skill_links")

    skills_root = tmp_path / "skills"
    pkg = skills_root / "change-delivery" / "demo-skill"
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
