"""Behavioral unit tests for mode-driven GDD nonconvergence classification and interrupt levels."""

from __future__ import annotations

import importlib
import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "gdd" / "gdd" / "scripts"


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


def _gate_sidecar(rules, run_dir, *failures):
    (run_dir / "gate-evidence.json").write_text(
        json.dumps({"run_name": run_dir.name, "failures": failures}), encoding="utf-8",
    )
    return rules._gate_evidence(run_dir, run_dir.name)


def _gate(command, counts=None, *, exit_code=1):
    return {"command": command, "exit_code": exit_code, "counts": counts}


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


def test_legacy_gate_evidence_keeps_aggregate_and_repeats(tmp_path, monkeypatch, make_result):
    rules = _load_nonconvergence(monkeypatch)
    evidence = _gate_sidecar(
        rules, tmp_path, {"gate": "pytest tests", "path": "tests/test_reader.py", "signature": "wrong reader"},
    )
    observed = rules._observed_failures(
        make_result(gates=[_gate("pytest tests", "1 failed")]), evidence, None, terminal_ok=False,
    )
    expected = [
        ("pytest tests", "tests/test_reader.py", "wrong reader"),
        ("result:gate", "pytest tests", "1", "1 failed"),
    ]
    assert observed == expected
    history = [
        {"stage": "review", "failures": [list(signature) for signature in expected]},
        {"stage": "review", "failures": observed},
    ]
    assert rules.stop_reasons(history) == [{"code": "repeated_failure", "signatures": expected}]


@pytest.mark.parametrize("arg, repeats", [
    pytest.param("tests/unit cases", True, id="equivalent-posix-quoting"),
    pytest.param("tests/unit  cases", False, id="different-argument-content"),
])
def test_gate_legacy_persisted_command_uses_posix_argv(monkeypatch, make_result, arg, repeats):
    rules = _load_nonconvergence(monkeypatch)
    observed = rules._observed_failures(
        make_result(gates=[_gate(f"pytest   '{arg}'")]), {}, None, terminal_ok=False,
    )
    assert observed == [("result:gate", f"pytest '{arg}'", "1", "")]
    history = [
        {"stage": "review", "failures": [["result:gate", 'pytest    "tests/unit cases"', "1", ""]]},
        {"stage": "review", "failures": observed},
    ]
    expected = ("result:gate", "pytest 'tests/unit cases'", "1", "")
    assert rules.stop_reasons(history) == (
        [{"code": "repeated_failure", "signatures": [expected]}] if repeats else []
    )


def test_gate_python_tasks_track_distinct_argv_across_review_and_fix(monkeypatch, make_result):
    rules = _load_nonconvergence(monkeypatch)
    history = [
        {"stage": stage, "failures": rules._observed_failures(
            make_result(stage=stage, gates=[_gate(command)]), {}, None, terminal_ok=False,
        )}
        for stage, command in (("review", "python -u A"), ("fix", "python -u B"), ("review", "python -u A"))
    ]
    assert history[1]["failures"] == [("result:gate", "python -u B", "1", "")]
    assert rules.stop_reasons(history[:2]) == []
    assert rules.stop_reasons(history) == [
        {"code": "repeated_failure", "signatures": [("result:gate", "python -u A", "1", "")]},
    ]


@pytest.mark.parametrize("argv, other_argv", [
    (["ruff", "--fix"], ["ruff", "check"]),
    (["python", "-m", "mypy"], ["python", "-m", "pytest"]),
])
@pytest.mark.parametrize("counts", ["2 failed", None], ids=["counts", "no-counts"])
@pytest.mark.parametrize("sidecar", ["missing", "legacy", "wrong-argv", "wrong-index", "exact"])
def test_gate_attribution_requires_matching_structured_evidence(
    tmp_path, monkeypatch, make_result, argv, other_argv, counts, sidecar,
):
    rules = _load_nonconvergence(monkeypatch)
    command = shlex.join(argv)
    entry = {"gate": command, "path": "src/parser.py", "signature": "bad type"}
    if sidecar not in ("missing", "legacy"):
        entry["argv"] = other_argv if sidecar == "wrong-argv" else argv
    if sidecar == "exact":
        entry["gate"] = "type checking"
    if sidecar == "wrong-index":
        entry["gate_index"] = 1
    evidence = (
        rules._gate_evidence(tmp_path, tmp_path.name) if sidecar == "missing"
        else _gate_sidecar(rules, tmp_path, entry)
    )
    expected = [] if sidecar == "missing" else [(
        shlex.join(other_argv) if sidecar == "wrong-argv" else command, "src/parser.py", "bad type",
    )]
    if sidecar != "exact":
        expected.append(("result:gate", command, "1", counts or ""))
    assert rules._observed_failures(
        make_result(gates=[_gate(command, counts), _gate(command, exit_code=0)]), evidence, None, terminal_ok=False,
    ) == sorted(expected)


@pytest.mark.parametrize("gate_index, remaining_counts", [
    pytest.param(None, ["1 failed", "2 failed"], id="ambiguous"),
    pytest.param(0, ["2 failed"], id="first-row-only"),
    pytest.param(2, ["1 failed"], id="index-includes-successful-row"),
    pytest.param(3, ["1 failed", "2 failed"], id="index-and-argv-disagree"),
])
def test_gate_duplicate_argv_requires_exact_index(tmp_path, monkeypatch, make_result, gate_index, remaining_counts):
    rules = _load_nonconvergence(monkeypatch)
    argv = ["tool", "-k", ""]
    command = shlex.join(argv)
    entry = {"gate": command, "argv": argv, "path": "src/parser.py", "signature": "bad type"}
    if gate_index is not None:
        entry["gate_index"] = gate_index
    evidence = _gate_sidecar(rules, tmp_path, entry)
    result = make_result(
        gates=[
            _gate('tool -k ""', "1 failed"), _gate(command, exit_code=0), _gate(command, "2 failed"),
            _gate("python -m mypy", "3 failed"),
        ],
        findings=[{"id": "R1", "severity": "P2", "location": "src/other.py:7", "claim": "wrong reader", "fix": None}],
    )
    assert rules._observed_failures(result, evidence, None, terminal_ok=False) == sorted([
        (command, "src/parser.py", "bad type"),
        ("result:gate", "python -m mypy", "1", "3 failed"),
        ("result:finding", "src/other.py", "wrong reader"),
        *(("result:gate", command, "1", counts) for counts in remaining_counts),
    ])


@pytest.mark.parametrize("command, sidecar_argv", [
    pytest.param('pytest "tests/unit', ["pytest", '"tests/unit'], id="malformed-quoting"),
    pytest.param("'   '   foo", None, id="blank-executable"),
    pytest.param("pytest   'a\0b'", None, id="nul-argument"),
])
def test_gate_invalid_argv_cannot_match_evidence(tmp_path, monkeypatch, make_result, command, sidecar_argv):
    rules = _load_nonconvergence(monkeypatch)
    entry = {"gate": command, "path": "tests/test_reader.py", "signature": "wrong reader"}
    if sidecar_argv is not None:
        entry.update(argv=sidecar_argv, gate_index=0)
    evidence = _gate_sidecar(rules, tmp_path, entry)
    observed = rules._observed_failures(
        make_result(gates=[_gate(command, "1 failed")]), evidence, None, terminal_ok=False,
    )
    assert observed == sorted([
        (shlex.join(sidecar_argv) if sidecar_argv is not None else command, "tests/test_reader.py", "wrong reader"),
        ("result:gate", command, "1", "1 failed"),
    ])


@pytest.mark.parametrize("fields, error", [
    pytest.param({"argv": []}, "argv", id="empty-argv"),
    pytest.param({"argv": ["", "-k"]}, "argv", id="empty-executable"),
    pytest.param({"argv": ["   ", "foo"]}, "argv", id="blank-executable"),
    pytest.param({"argv": ["pytest", 7]}, "argv", id="non-string-argument"),
    pytest.param({"argv": ["pytest", "a\0b"]}, "argv", id="nul-argument"),
    pytest.param({"argv": ["pytest"], "gate_index": True}, "gate_index must be", id="bool-index"),
    pytest.param({"argv": ["pytest"], "gate_index": -1}, "gate_index must be", id="negative-index"),
    pytest.param({"gate_index": 0}, "gate_index requires argv", id="orphan-index"),
])
def test_gate_sidecar_rejects_invalid_attribution_fields(tmp_path, monkeypatch, fields, error):
    rules = _load_nonconvergence(monkeypatch)
    with pytest.raises(ValueError, match=error):
        _gate_sidecar(rules, tmp_path, {
            "gate": "pytest", "path": "tests/test_reader.py", "signature": "wrong reader", **fields,
        })


@pytest.mark.parametrize("persisted", ["observed", "current", "legacy"])
def test_finding_family_ignores_metadata_and_line_movement(monkeypatch, make_result, persisted):
    rules = _load_nonconvergence(monkeypatch)
    old = {"id": "R1", "severity": "P1", "location": "  src\\parser.py:14:2  ", "claim": "wrong  reader", "fix": None}

    def observe(row):
        return rules._observed_failures(make_result(findings=[row]), {}, None, terminal_ok=False)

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
    assert rules._observed_failures(result, {}, None, terminal_ok=False) == [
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
