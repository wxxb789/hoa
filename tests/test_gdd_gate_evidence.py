"""Cross-platform contracts for the frozen gate executor's failure evidence."""

import copy
import importlib
import json
import sys
from itertools import product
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


@pytest.fixture
def stop_rules(monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "skills" / "gdd" / "gdd" / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    return importlib.import_module("nonconvergence")


_GATE_SLOTS = frozenset({"oracle:0", "invariant:1", "commit:A", "commit:B", "freeze:A"})
_STOP = ["fixes_not_converging"]
_REPEAT = ["repeated_failure"]


def _findings(*ids):
    return [("result:finding", "app.py", defect) for defect in ids]


def _oracle(slot, *ids):
    return [("oracle:gate", slot, defect) for defect in ids]


def _executor(slot, *ids):
    return [("executor:gate", slot, defect) for defect in ids]


def _row(*groups, unknown=()):
    return {
        "failures": [item for group in groups for item in group],
        "known_gate_slots": _GATE_SLOTS.difference(unknown),
    }


def _fresh(prefix, size):
    return [f"{prefix}{index}" for index in range(size)]


_UNIT_SLOT_CASES = {
    "across-oracle-slots": (
        [
            _row(_oracle("oracle:0", "x")),
            _row(_oracle("invariant:1", "y")),
            _row(_oracle("oracle:0", "z")),
        ],
        _STOP,
    ),
    "finding-to-oracle-to-finding": (
        [_row(_findings("x")), _row(_oracle("oracle:0", "y")), _row(_findings("z"))],
        _STOP,
    ),
    "oracle-to-finding-to-oracle": (
        [
            _row(_oracle("oracle:0", "x")),
            _row(_findings("y")),
            _row(_oracle("oracle:0", "z")),
        ],
        _STOP,
    ),
    "across-executors": (
        [
            _row(_executor("commit:A", "x")),
            _row(_executor("freeze:A", "y")),
            _row(_executor("commit:A", "z")),
        ],
        _STOP,
    ),
    "shrinking-retained-defect": (
        [_row(_executor("commit:A", *ids)) for ids in ("xyz", "xy", "x")],
        _REPEAT,
    ),
    "findings-only-improvement": (
        [_row(_findings(*ids)) for ids in ("abc", "de", "f")],
        [],
    ),
    "passing-round": (
        [_row(_oracle("oracle:0", "x")), _row(), _row(_oracle("oracle:0", "z"))],
        [],
    ),
    "shrinking-fresh-executor": (
        [
            _row(_executor("commit:A", *_fresh(c, n)))
            for c, n in zip("abc", (9, 5, 2), strict=True)
        ],
        _STOP,
    ),
    "shrinking-executor-plus-finding-churn": (
        [
            _row(_executor("commit:A", *_fresh(c, n)), _findings("f" + c))
            for c, n in zip("abc", (9, 5, 2), strict=True)
        ],
        _STOP,
    ),
    "shrinking-executor-plus-oracle-churn": (
        [
            _row(_executor("commit:A", *_fresh(c, n)), _oracle("oracle:0", "d" + c))
            for c, n in zip("abc", (9, 5, 2), strict=True)
        ],
        _STOP,
    ),
    "shrinking-repeated-executor": (
        [_row(_executor("commit:A", *_fresh("g", n))) for n in (9, 5, 2)],
        _REPEAT,
    ),
    "shrinking-repeated-executor-plus-oracle-churn": (
        [
            _row(_executor("commit:A", *_fresh("g", n)), _oracle("oracle:0", "d" + c))
            for c, n in zip("abc", (9, 5, 2), strict=True)
        ],
        _REPEAT + _STOP,
    ),
    "shrinking-repeated-executor-plus-finding-churn": (
        [
            _row(_executor("commit:A", *_fresh("g", n)), _findings("f" + c))
            for c, n in zip("abc", (9, 5, 2), strict=True)
        ],
        _REPEAT + _STOP,
    ),
    "oracle-churn": ([_row(_oracle("oracle:0", "d" + c)) for c in "abc"], _STOP),
    "finding-churn": ([_row(_findings("f" + c)) for c in "abc"], _STOP),
    "unknown-executor-plus-finding-churn": (
        [_row(_findings("f" + c), unknown={"commit:A"}) for c in "abc"],
        _STOP,
    ),
    "unknown-executor-plus-typed-executor-churn": (
        [_row(_executor("commit:B", "d" + c), unknown={"commit:A"}) for c in "abc"],
        _STOP,
    ),
    "alternating-unknown": (
        [
            _row(_executor("commit:A", "x"), unknown={"commit:B"}),
            _row(_executor("commit:B", "y"), unknown={"commit:A"}),
            _row(_executor("commit:A", "z"), unknown={"commit:B"}),
        ],
        [],
    ),
    "across-executor-invocations": (
        [
            _row(_executor("commit:A", "x")),
            _row(_executor("commit:B", "y")),
            _row(_executor("commit:A", "z")),
        ],
        _STOP,
    ),
    "finding-only-three-two-one": (
        [_row(_findings(*_fresh(c, n))) for c, n in zip("abc", (3, 2, 1), strict=True)],
        [],
    ),
    "finding-only-equal-weight": (
        [_row(_findings(*_fresh(c, 3))) for c in "abc"],
        _STOP,
    ),
    "oracle-churn-with-shrinking-id-count": (
        [
            _row(_oracle("oracle:0", "g1", "g2", "g3"), _findings("a")),
            _row(_oracle("oracle:0", "g4"), _findings("b")),
            _row(_oracle("oracle:0", "g5"), _findings("c")),
        ],
        _STOP,
    ),
    "own-gate-churn-despite-finding-progress": (
        [
            _row(_executor("commit:A", "g1", "g2", "g3"), _findings("a1", "a2")),
            _row(_executor("commit:A", "g4"), _findings("b1", "b2")),
            _row(_executor("commit:A", "g5"), _findings("c1")),
        ],
        _STOP,
    ),
    "own-gate-churn-with-finding-churn": (
        [
            _row(_executor("commit:A", "g1", "g2", "g3"), _findings("a1", "a2")),
            _row(_executor("commit:A", "g4"), _findings("b1", "b2")),
            _row(_executor("commit:A", "g5"), _findings("c1", "c2")),
        ],
        _STOP,
    ),
    "unknown-final-executor-with-finding-progress": (
        [
            _row(_executor("commit:A", "g1", "g2", "g3"), _findings("a1", "a2")),
            _row(_executor("commit:A", "g4"), _findings("b1", "b2")),
            _row(_findings("c1"), unknown={"commit:A"}),
        ],
        [],
    ),
    "retained-oracle-defect-with-finding-progress": (
        [
            _row(_oracle("oracle:0", "g"), _findings(*_fresh(c, n)))
            for c, n in zip("abc", (3, 2, 1), strict=True)
        ],
        _REPEAT,
    ),
    "gate-and-two-findings-fixed": (
        [
            _row(_oracle("oracle:0", "g1"), _findings("f1", "f2")),
            _row(_findings("f3")),
            _row(_findings("f4")),
        ],
        [],
    ),
    "five-to-two-to-one": (
        [
            _row(_oracle("oracle:0", "g1"), _findings("f1", "f2", "f3", "f4")),
            _row(_findings("f5", "f6")),
            _row(_oracle("oracle:0", "g2")),
        ],
        [],
    ),
    "executor-passes-on-last-fix": (
        [
            _row(_executor("commit:A", "x"), _findings("f1", "f2")),
            _row(_executor("commit:A", "y"), _findings("f3", "f4")),
            _row(_findings("f5")),
        ],
        [],
    ),
    "same-source-slots-are-two-resolved-units": (
        [
            _row(_oracle("oracle:0", "a"), _oracle("invariant:1", "b")),
            _row(_findings("f1")),
            _row(_findings("f2")),
        ],
        [],
    ),
    "same-source-slots-replace-two-findings": (
        [
            _row(_findings("f1", "f2")),
            _row(_oracle("oracle:0", "a"), _oracle("invariant:1", "b")),
            _row(_findings("f3", "f4")),
        ],
        _STOP,
    ),
    "different-slots-do-not-replace-within-a-slot": (
        [
            _row(_oracle("oracle:0", "x"), _findings("f1", "f2")),
            _row(_oracle("invariant:1", "y"), _findings("f3")),
            _row(_oracle("oracle:0", "z")),
        ],
        [],
    ),
}


def _unit_slot_verdict(rows):
    """Reference model for implement → fix → fix, with no follow-up inspection."""

    def project(row, comparable):
        units = {}
        for source, owner, defect in row["failures"]:
            if source == "result:finding":
                units[source, owner, defect] = {defect}
            elif owner in comparable:
                units.setdefault((source, owner), set()).add(defect)
        return units

    def churn(before, after):
        comparable = before["known_gate_slots"] & after["known_gate_slots"]
        prior, current = project(before, comparable), project(after, comparable)
        if any(
            not prior[unit].issubset(current[unit])
            and not current[unit].issubset(prior[unit])
            for unit in prior.keys() & current.keys()
        ):
            return True
        identities_before = {
            (unit, item) for unit, items in prior.items() for item in items
        }
        identities_after = {
            (unit, item) for unit, items in current.items() for item in items
        }
        return bool(
            len(current) >= len(prior)
            and identities_before - identities_after
            and identities_after - identities_before
        )

    repeated = set(rows[-2]["failures"]).intersection(rows[-1]["failures"])
    unsettled = churn(rows[0], rows[1]) and churn(rows[1], rows[2])
    return (_REPEAT if repeated else []) + (_STOP if unsettled else [])


def _stop_codes(rules, rows):
    return [
        reason["code"]
        for reason in rules.stop_reasons(
            [
                {**row, "stage": stage}
                for row, stage in zip(rows, ("implement", "fix", "fix"), strict=True)
            ]
        )
    ]


@pytest.mark.parametrize(
    ("rows", "expected"), _UNIT_SLOT_CASES.values(), ids=_UNIT_SLOT_CASES
)
def test_round_replacement_matches_unit_slot_cases(stop_rules, rows, expected):
    assert _unit_slot_verdict(rows) == expected
    assert _stop_codes(stop_rules, rows) == expected


def test_round_replacement_matches_unit_slot_model_on_generated_histories(stop_rules):
    snapshots = [
        _row(
            _findings(*findings),
            _oracle("oracle:0", *(oracle or ())),
            _executor("commit:A", *(executor or ())),
            unknown={
                slot
                for slot, ids in (("oracle:0", oracle), ("commit:A", executor))
                if ids is None
            },
        )
        for findings, oracle, executor in product(
            ((), ("f1",), ("f2", "f3")),
            (None, (), ("x", "y"), ("z",)),
            (None, (), ("x",), ("x", "z")),
        )
    ]
    for rows in product(snapshots, repeat=3):
        assert _stop_codes(stop_rules, rows) == _unit_slot_verdict(rows), rows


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
