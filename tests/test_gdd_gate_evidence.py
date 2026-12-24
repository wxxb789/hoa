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
        "data = Path(sys.argv[1]).read_text(encoding='utf-8')\n"
        "if data == 'PASS':\n    raise SystemExit(0)\n"
        "print(data)\n"
        "print(Path('display.txt').read_text(encoding='utf-8'), file=sys.stderr)\n"
        "raise SystemExit(7)\n", encoding="utf-8",
    )
    linked = tmp_path / "linked"
    linked.mkdir()
    commands = (
        ("oracle", (sys.executable, str(gate), "oracle.json")),
        ("invariant", (sys.executable, str(gate), "one.json")),
        ("invariant", (sys.executable, str(gate), "two.json")),
    )
    run_root = tmp_path / "runs"
    oracle = SimpleNamespace(repo=tmp_path, checkouts=(linked,), commands=commands,
                             digest="oracle", attempts=tmp_path / "attempts")
    # Only the actual frozen execution and its receipt are under test here;
    # worktree inventory/relocation is separately exercised by CLI integration.
    monkeypatch.setattr(rules, "_drift", lambda _: {})
    monkeypatch.setattr(rules, "repo_worktree_paths", lambda _: ())
    monkeypatch.setattr(rules, "_check_command", lambda *_: None)
    monkeypatch.setattr(rules, "_candidate_matches", lambda *_: True)

    def run(name, candidate, left, right, display="wrapper --gate; 2 failed"):
        run_dir = run_root / "2026-01-01" / name
        run_dir.mkdir(parents=True)
        rules.record_dispatch(oracle, name, run_dir, run_root, "fix", None)
        for path, data in zip(("oracle.json", "one.json", "two.json"), ("PASS", left, right), strict=True):
            (oracle.repo / path).write_text(data, encoding="utf-8")
        (oracle.repo / "display.txt").write_text(display, encoding="utf-8")
        data = rules.verify_tree(oracle, "head", (), candidate, run_name=name)
        assert data["status"] == "FAILED" and "receipt" not in data
        return {"schema": rules.OBSERVATION_SCHEMA, "stage": "fix", "candidate_sha256": candidate,
                "failures": None, "verification": data}

    def view(name, row):
        path = oracle.attempts / f"run-{name}.json"
        record = json.loads(path.read_bytes()) if path.exists() else {}
        return rules._observation_view(oracle, name, row, record.get("worktree"))

    return rules, oracle, run, view


def diagnostics(*failures):
    return json.dumps({"schema": "gdd-gate-diagnostics:v1", "failure_ids": failures})


@pytest.mark.parametrize("independent_churn", [False, True])
def test_shrinking_executor_failure_sets_do_not_hide_churn(monkeypatch, independent_churn):
    scripts = Path(__file__).resolve().parents[1] / "skills" / "gdd" / "gdd" / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    rules = importlib.import_module("nonconvergence")
    history = []
    for stage, round_no, count in (("implement", 1, 9), ("fix", 2, 5), ("fix", 3, 2)):
        generation = 0 if independent_churn else round_no
        failures = [("executor:gate", "commit:slot", f"defect-{generation}-{i}") for i in range(count)]
        if independent_churn:
            failures.append(("result:finding", "app.txt", f"finding-{round_no}"))
        history.append({"stage": stage, "failures": failures, "known_gate_slots": {"commit:slot"}})
    codes = [reason["code"] for reason in rules.stop_reasons(history)]
    assert codes == (["repeated_failure"] if independent_churn else []) + ["fixes_not_converging"]


@pytest.mark.parametrize(("failures", "expected"), [
    pytest.param(
        [[("oracle:gate", "oracle:0", "x")], [("oracle:gate", "invariant:1", "y")],
         [("oracle:gate", "oracle:0", "z")]],
        ["fixes_not_converging"], id="across-oracle-slots",
    ),
    pytest.param(
        [[("result:finding", "app.txt", "x")], [("oracle:gate", "oracle:0", "y")],
         [("result:finding", "app.txt", "z")]],
        ["fixes_not_converging"], id="finding-to-oracle-to-finding",
    ),
    pytest.param(
        [[("oracle:gate", "oracle:0", "x")], [("result:finding", "app.txt", "y")],
         [("oracle:gate", "oracle:0", "z")]],
        ["fixes_not_converging"], id="oracle-to-finding-to-oracle",
    ),
    pytest.param(
        [[("executor:gate", "commit:a", "x")], [("executor:gate", "freeze:a", "y")],
         [("executor:gate", "commit:a", "z")]],
        ["fixes_not_converging"], id="across-executors",
    ),
    pytest.param(
        [[("executor:gate", "commit:a", defect) for defect in defects] for defects in ("xyz", "xy", "x")],
        ["repeated_failure"], id="shrinking-retained-defect",
    ),
    pytest.param(
        [[("result:finding", "app.txt", defect) for defect in defects] for defects in ("abc", "de", "f")],
        [], id="findings-only-improvement",
    ),
    pytest.param(
        [[("oracle:gate", "oracle:0", "x")], [], [("oracle:gate", "oracle:0", "z")]],
        [], id="passing-round",
    ),
])
def test_round_replacement_counts_fully_attributed_identities_across_slots(monkeypatch, failures, expected):
    scripts = Path(__file__).resolve().parents[1] / "skills" / "gdd" / "gdd" / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    rules = importlib.import_module("nonconvergence")
    known = {"oracle:0", "invariant:1", "commit:a", "freeze:a"}
    history = [
        {"stage": stage, "failures": observed, "known_gate_slots": known}
        for stage, observed in zip(("implement", "fix", "fix"), failures, strict=True)
    ]
    assert [reason["code"] for reason in rules.stop_reasons(history)] == expected


def test_gate_slots_distinguish_argv_and_ignore_display_changes(observe):
    rules, oracle, run, view = observe
    one = run("one", "candidate-one", diagnostics("missing-input"), "PASS", "pytest 'case'; 2 failed")
    two = run("two", "candidate-two", diagnostics("missing-input"), "PASS", 'env pytest "case"; 2 failed')
    prior = view("one", one)
    current = view("two", two)
    assert prior["gate_coverage"] == "complete"
    assert rules.stop_reasons([prior, current]) == [{"code": "repeated_failure", "signatures": [("oracle:gate", "invariant:1", "missing-input")]}]
    moved = run("three", "candidate-three", "PASS", diagnostics("missing-input"))
    assert rules.stop_reasons([prior, view("three", moved)]) == []

    # Even the same executable and defect in the same slot number cannot reuse
    # evidence recorded for different argv. Mutate both reported argv fields.
    foreign = copy.deepcopy(two)
    foreign["verification"]["commands"][1]["argv"] = list(oracle.commands[2][1])
    foreign["verification"]["gate_evidence"]["failures"][0]["argv"] = list(oracle.commands[2][1])
    unknown = view("two", foreign)
    assert unknown["gate_coverage"] == "unavailable" and unknown["failures"] is None
    assert rules.stop_reasons([prior, unknown]) == []


@pytest.mark.parametrize("field,value", [
    ("run_name", "other"), ("candidate_sha256", "other"), ("oracle_sha256", "other"),
    ("cwd", "../foreign"), ("cwd", None),
])
def test_foreign_or_missing_identity_never_becomes_clean_or_a_repeat(observe, field, value):
    rules, _, run, view = observe
    raw = run("current", "candidate", diagnostics("same"), "untyped")
    raw["verification"]["gate_evidence"][field] = value
    unknown = view("current", raw)
    assert unknown["failures"] is None and unknown["gate_coverage"] == "unavailable"
    assert rules.stop_reasons([unknown, unknown]) == []


def test_gate_evidence_rejects_another_absolute_worktree(observe):
    rules, oracle, run, view = observe
    raw = run("current", "candidate", diagnostics("same"), "PASS")
    good = view("current", raw)
    assert good["gate_coverage"] == "complete"
    foreign, = oracle.checkouts
    assert "execution_cwd" not in raw["verification"]
    raw["verification"]["gate_evidence"]["cwd"] = str(foreign)
    unknown = view("current", raw)
    assert unknown["failures"] is None and unknown["gate_coverage"] == "unavailable"
    assert rules.stop_reasons([good, unknown]) == []


def test_persisted_evidence_survives_source_worktree_removal(observe):
    rules, oracle, run, view = observe
    legacy = {"stage": "fix", "failures": [["result:gate", "pytest cases", "7", "2 failed"], ["pytest cases", "app.py", "missing-input"]]}
    old = view("legacy", legacy)
    assert old["gate_coverage"] == "legacy/unattributed" and old["failures"] is None
    assert len(legacy["failures"]) == 2
    original, = oracle.checkouts
    live = oracle.repo
    oracle.repo = original
    restored = json.loads(json.dumps(run("current", "candidate", diagnostics("missing-input"), "not diagnostics")))
    oracle.repo = live
    oracle.checkouts = ()
    for path in original.iterdir():
        path.unlink()
    original.rmdir()
    linked = view("current", restored)
    assert linked["failures"] == [("oracle:gate", "invariant:1", "missing-input")]
    assert not rules.stop_reasons([old, linked])
    later = run("later", "later-candidate", diagnostics("missing-input"), "not diagnostics")
    assert rules.stop_reasons([linked, view("later", later)]) == [
        {"code": "repeated_failure", "signatures": [("oracle:gate", "invariant:1", "missing-input")]}
    ]
    unknown = copy.deepcopy(restored)
    del unknown["verification"]["gate_evidence"]
    assert view("current", unknown)["failures"] is None


@pytest.mark.parametrize("legacy_field, payload", [
    ("legacy_sidecar", True),
    ("legacy_gates", [{"command": "mypy .", "exit_code": 1}]),
])
def test_worker_gate_data_cannot_disable_typed_churn(observe, legacy_field, payload):
    rules, _, run, view = observe
    history = []
    for stage, name in zip(("implement", "fix", "fix"), "abc", strict=True):
        row = run(name, f"candidate-{name}", diagnostics(f"defect-{name}"), "PASS")
        row.update(stage=stage, **{legacy_field: payload})
        history.append(view(name, row))
    assert all(row["gate_coverage"] == "complete" for row in history)
    assert rules.stop_reasons(history) == [{"code": "fixes_not_converging"}]


@pytest.mark.parametrize("source", ["finding", "typed-slot"])
def test_untyped_gate_does_not_hide_independent_churn(observe, source):
    rules, _, run, view = observe
    history = []
    for stage, name in zip(("implement", "fix", "fix"), "abc", strict=True):
        data = diagnostics(f"defect-{name}") if source == "typed-slot" else "PASS"
        row = run(name, f"candidate-{name}", data, "always untyped")
        row.update(stage=stage, failures=[("result:finding", "app.py", f"finding-{name}")] if source == "finding" else None)
        history.append(view(name, row))
    assert all(row["gate_coverage"] == "unavailable" for row in history)
    assert rules.stop_reasons(history) == [{"code": "fixes_not_converging"}]


def test_untyped_slot_is_not_resolved_by_attributing_another_slot(observe):
    rules, _, run, view = observe
    seed = run("a", "candidate-a", diagnostics("a"), "untyped")
    first = run("b", "candidate-b", "untyped", diagnostics("b"))
    second = run("c", "candidate-c", diagnostics("c"), "untyped")
    seed["stage"] = "implement"
    history = [view(name, row)
               for name, row in zip("abc", (seed, first, second), strict=True)]
    assert rules.stop_reasons(history) == []
