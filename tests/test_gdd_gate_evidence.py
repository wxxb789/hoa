"""Cross-platform contracts for the frozen gate executor's failure evidence."""

import copy
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def observe(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "skills" / "gdd" / "gdd" / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    rules = importlib.import_module("nonconvergence")
    gate = tmp_path / "gate.py"
    gate.write_text(
        "import sys\nfrom pathlib import Path\n"
        "print(Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
        "print(Path('display.txt').read_text(encoding='utf-8'), file=sys.stderr)\n"
        "raise SystemExit(7)\n", encoding="utf-8",
    )
    linked = tmp_path / "linked"
    linked.mkdir()
    commands = (
        ("oracle", (sys.executable, str(gate), "one.json")),
        ("invariant", (sys.executable, str(gate), "two.json")),
    )
    oracle = SimpleNamespace(repo=tmp_path, checkouts=(linked,), commands=commands, digest="oracle")
    # Only the actual frozen execution and its receipt are under test here;
    # worktree inventory/relocation is separately exercised by CLI integration.
    monkeypatch.setattr(rules, "_drift", lambda _: {})
    monkeypatch.setattr(rules, "repo_worktree_paths", lambda _: ())
    monkeypatch.setattr(rules, "_check_command", lambda *_: None)
    monkeypatch.setattr(rules, "_candidate_matches", lambda *_: True)

    def run(name, candidate, left, right, display="wrapper --gate; 2 failed"):
        for path, data in zip(("one.json", "two.json"), (left, right), strict=True):
            (tmp_path / path).write_text(data, encoding="utf-8")
        (tmp_path / "display.txt").write_text(display, encoding="utf-8")
        data = rules.verify_tree(oracle, "head", (), candidate, run_name=name)
        assert data["status"] == "FAILED" and "receipt" not in data
        return {"schema": rules.OBSERVATION_SCHEMA, "stage": "fix", "candidate_sha256": candidate,
                "failures": None, "verification": data}

    return rules, oracle, run


def diagnostics(*failures):
    return json.dumps({"schema": "gdd-gate-diagnostics:v1", "failure_ids": failures})


def test_gate_slots_distinguish_argv_and_ignore_display_changes(observe):
    rules, oracle, run = observe
    one = run("one", "candidate-one", diagnostics("missing-input"), "exit 7", "pytest 'case'; 2 failed")
    two = run("two", "candidate-two", diagnostics("missing-input"), diagnostics("missing-input"), 'env pytest "case"; 2 failed')
    prior = rules._observation_view(oracle, "one", one)
    current = rules._observation_view(oracle, "two", two)
    assert prior["gate_coverage"] == "unavailable"
    assert current["failures"] == [("oracle:gate", "invariant:1", "missing-input"), ("oracle:gate", "oracle:0", "missing-input")]
    assert rules.stop_reasons([prior, current]) == [{"code": "repeated_failure", "signatures": [("oracle:gate", "oracle:0", "missing-input")]}]
    moved = run("three", "candidate-three", diagnostics("wrong-status"), diagnostics("missing-input"))
    assert rules.stop_reasons([prior, rules._observation_view(oracle, "three", moved)]) == []


@pytest.mark.parametrize("field,value", [("run_name", "other"), ("candidate_sha256", "other"), ("oracle_sha256", "other"), ("cwd", "../foreign")])
def test_foreign_or_missing_identity_never_becomes_clean_or_a_repeat(observe, field, value):
    rules, oracle, run = observe
    raw = run("current", "candidate", diagnostics("same"), "untyped")
    raw["verification"]["gate_evidence"][field] = value
    view = rules._observation_view(oracle, "current", raw)
    assert view["failures"] is None and view["gate_coverage"] == "unavailable"
    assert rules.stop_reasons([view, view]) == []


def test_persisted_history_preserves_legacy_and_links_only_matching_producer_worktree(observe):
    rules, oracle, run = observe
    legacy = {"stage": "fix", "failures": [["result:gate", "pytest cases", "7", "2 failed"], ["pytest cases", "app.py", "missing-input"]]}
    old = rules._observation_view(oracle, "legacy", legacy)
    assert old["gate_coverage"] == "legacy/unattributed" and old["failures"] is None
    assert len(legacy["failures"]) == 2
    raw = run("current", "candidate", diagnostics("missing-input"), "not diagnostics")
    restored = json.loads(json.dumps(raw))
    restored["verification"]["gate_evidence"]["cwd"] = str(oracle.checkouts[0])
    linked = rules._observation_view(oracle, "current", restored)
    assert linked["failures"] == [("oracle:gate", "oracle:0", "missing-input")]
    assert not rules.stop_reasons([old, linked])
    unknown = copy.deepcopy(restored)
    del unknown["verification"]["gate_evidence"]
    assert rules._observation_view(oracle, "current", unknown)["failures"] is None
