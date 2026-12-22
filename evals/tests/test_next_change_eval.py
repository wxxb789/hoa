"""Offline contract tests for follow-up and reverse-alignment evidence."""

from __future__ import annotations

import hashlib
import json
import runpy
import shutil
import subprocess
import sys
from importlib import import_module
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

from evals.next_change_eval import (
    comprehension_answer_digest,
    evaluate_next_change,
    git_diff_digest,
    main,
    verify_comprehension,
)

SYNTHETIC = "synthetic_fixture"
MEASURED = "measured_public_pinned"


def _load_standalone(path, method, monkeypatch):
    if method == "runpy":
        return runpy.run_path(str(path))
    if method == "dotted-runpy":
        return runpy.run_path(str(path), run_name=f"evals.{path.stem}")
    spec = spec_from_file_location(f"_standalone_{path.stem}", path)
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return vars(module)


def _assert_digest_raises_bundle_error(entry, error_type, message=r"probe_record\.respondent"):
    probe = {
        "evidence_kind": SYNTHETIC,
        "baseline_sha": "a" * 40,
        "candidate_sha": "b" * 40,
        "diff_sha256": "c" * 64,
        "respondent": "",
    }
    assert entry["EvidenceError"] is error_type
    with pytest.raises(error_type, match=message) as exc:
        entry["comprehension_answer_digest"](probe, {}, {})
    assert type(exc.value) is error_type


@pytest.mark.parametrize("method", ["runpy", "dotted-runpy", "importlib"])
@pytest.mark.parametrize("standalone_first", [False, True])
@pytest.mark.parametrize("package_kind", ["ordinary", "namespace", "mixed-namespace"])
def test_standalone_evaluators_bind_to_their_own_siblings(
    tmp_path, monkeypatch, method, standalone_first, package_kind
):
    source = Path(__file__).resolve().parents[1]
    tmp_path = tmp_path.resolve()
    checkout_a, checkout_b = (tmp_path / name / "evals" for name in ("a", "b"))
    entries = ("next_change_eval", "comprehension_eval")
    for bundle in (checkout_a, checkout_b):
        bundle.mkdir(parents=True)
        for path in (*source.glob("_*.py"), *(source / f"{name}.py" for name in entries)):
            shutil.copyfile(path, bundle / path.name)

    with (checkout_b / "comprehension_eval.py").open("a", encoding="utf-8") as file:
        file.write(
            "\n_original_digest = comprehension_answer_digest\n"
            "def comprehension_answer_digest(*args):\n"
            "    try:\n"
            "        return _original_digest(*args)\n"
            "    except EvidenceError as exc:\n"
            "        raise EvidenceError(f'checkout B: {exc}') from exc\n"
        )

    if package_kind == "ordinary":
        (checkout_a / "__init__.py").touch()
    paths = [str(checkout_a.parent)]
    if package_kind == "mixed-namespace":
        paths.append(str(checkout_b.parent))
    paths.extend(path for path in sys.path if not (Path(path) / "evals").is_dir())
    monkeypatch.setattr(sys, "path", paths)
    existing_modules = set(sys.modules)
    for name in existing_modules:
        if name == "evals" or name.startswith("evals."):
            monkeypatch.delitem(sys.modules, name)

    def load_a_standalone():
        return [
            _load_standalone(checkout_a / f"{name}.py", method, monkeypatch)
            for name in reversed(entries)
        ]

    try:
        if standalone_first:
            bare_comprehension, bare_next = load_a_standalone()
            if method == "importlib":
                assert bare_next["comprehension_answer_digest"] is bare_comprehension[
                    "comprehension_answer_digest"
                ]
        packaged_next, packaged_comprehension = (
            import_module(f"evals.{name}") for name in entries
        )
        if not standalone_first:
            bare_comprehension, bare_next = load_a_standalone()

        package_error = packaged_next.EvidenceError
        for entry in (vars(packaged_next), vars(packaged_comprehension), bare_comprehension, bare_next):
            _assert_digest_raises_bundle_error(entry, package_error)

        # Leave A's package modules cached while B takes over on sys.path.
        paths.remove(str(checkout_a.parent))
        if package_kind != "mixed-namespace":
            paths.insert(0, str(checkout_b.parent))
        b_next, b_comprehension = (
            _load_standalone(checkout_b / f"{name}.py", "dotted-runpy", monkeypatch)
            for name in entries
        )
        b_error = b_next["EvidenceError"]
        assert b_error is not package_error
        for entry in (b_next, b_comprehension):
            _assert_digest_raises_bundle_error(entry, b_error, r"checkout B: probe_record\.respondent")
    finally:
        for name, module in list(sys.modules.items()):
            filename = getattr(module, "__file__", None)
            if name == "evals" or name.startswith("evals.") or (
                name not in existing_modules and filename and tmp_path in Path(filename).parents
            ):
                del sys.modules[name]


def _json(path, value):
    path.write_text(json.dumps(value) + "\n", encoding="utf-8", newline="\n")
    return path


def _git(workspace, *args):
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "core.hooksPath=.git/no-hooks",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        cwd=workspace,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


@pytest.fixture(scope="module")
def change(tmp_path_factory):
    workspace = tmp_path_factory.mktemp("next-change-workspace")
    _git(workspace, "init", "--quiet")
    src = workspace / "src"
    src.mkdir()
    engine = src / "engine.py"
    parser = src / "parser.py"
    for stage, capacity, mode in (
        ("baseline", 0, "empty"),
        ("candidate", 1, "strict"),
        ("followup", 2, "strict"),
    ):
        comment = (
            "# Capacity configuration" if stage == "baseline" else "# Engine capacity"
        )
        engine.write_text(
            f"capacity = {capacity}\n\n\n\n{comment}\n",
            encoding="utf-8",
            newline="\n",
        )
        if stage == "candidate":
            (src / "marker").touch()
        parser.write_text(f"mode = {mode!r}\n", encoding="utf-8", newline="\n")
        _git(workspace, "add", "src")
        _git(workspace, "commit", "--quiet", "-m", stage)
        if stage == "baseline":
            baseline = _git(workspace, "rev-parse", "HEAD")
        elif stage == "candidate":
            candidate = _git(workspace, "rev-parse", "HEAD")
    return workspace, baseline, candidate, _git(workspace, "rev-parse", "HEAD")


@pytest.fixture
def hidden_trial(tmp_path, hidden_checks):
    spec = _json(
        tmp_path / "sealed.json",
        {
            "prompt": "Increase default engine capacity to two without changing parsing.",
            "expected_modules": ["src"],
            "protected_api_surfaces": ["src/parser.py"],
            "author": "spec-owner",
            "hidden_checks": ["capacity-two"],
            "regression_checks": ["strict-mode"],
        },
    )
    return spec, {
        "evidence_kind": SYNTHETIC,
        "reviewer": "independent-runner",
        "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
        **{
            label: {**checks, "regression": dict(checks["regression"])}
            for label, checks in hidden_checks.items()
        },
    }


@pytest.fixture(scope="module")
def hidden_checks(change):
    workspace, _, candidate, followup = change

    def check_head(head):
        engine, parser = {}, {}
        exec(_git(workspace, "show", f"{head}:src/engine.py"), engine)
        exec(_git(workspace, "show", f"{head}:src/parser.py"), parser)
        return {
            "head": head,
            "hidden": {"capacity-two": "pass" if engine["capacity"] == 2 else "fail"},
            "regression": {
                "strict-mode": "pass" if parser["mode"] == "strict" else "fail"
            },
        }

    return {"before": check_head(candidate), "after": check_head(followup)}


def test_hidden_followup_scores_actual_diff_and_exact_head_tests(change, hidden_trial):
    workspace, _, candidate, followup = change
    spec, receipt = hidden_trial
    report = evaluate_next_change(
        workspace, candidate, followup, spec, receipt, evidence_kind=SYNTHETIC
    )
    assert report["evidence_kind"] == SYNTHETIC
    assert report["passed"], report["findings"]
    footprint = report["footprint"]
    assert footprint["files_changed"] == 1
    assert footprint["loc_changed"] == 2
    assert report["tests"]["before"]["hidden"] == {"capacity-two": "fail"}
    assert report["tests"]["after"]["regression"] == {"strict-mode": "pass"}


@pytest.mark.parametrize(
    ("failure", "diagnostic"),
    [
        ("stale-head", "not bound to its exact head"),
        ("regression", "after regression failures"),
        ("protected-api", "touch protected API surfaces"),
        ("unexpected-module", "outside expected modules"),
    ],
)
def test_hidden_followup_detects_regressions_and_boundary_leakage(
    change, hidden_trial, failure, diagnostic
):
    workspace, _, candidate, followup = change
    spec, receipt = hidden_trial
    if failure == "stale-head":
        receipt["after"]["head"] = candidate
    elif failure == "regression":
        receipt["after"]["regression"]["strict-mode"] = "fail"
    else:
        changed = json.loads(spec.read_text(encoding="utf-8"))
        if failure == "protected-api":
            changed["protected_api_surfaces"].append("src/engine.py")
        else:
            changed["expected_modules"] = ["other"]
        _json(spec, changed)
        receipt["spec_sha256"] = hashlib.sha256(spec.read_bytes()).hexdigest()
    report = evaluate_next_change(
        workspace, candidate, followup, spec, receipt, evidence_kind=SYNTHETIC
    )
    assert not report["passed"]
    assert any(diagnostic in finding for finding in report["findings"])


@pytest.mark.parametrize(
    "placement",
    [
        "inside",
        "copy",
        "formatted",
        "ignored-notes",
        "unreadable-notes",
        "duplicate-keys",
    ],
)
def test_hidden_spec_inside_workspace_is_rejected(
    change, hidden_trial, placement, tmp_path, monkeypatch
):
    workspace, _, candidate, followup = change
    workspace = shutil.copytree(workspace, tmp_path / "contaminated")
    spec, receipt = hidden_trial
    leaked = workspace / "unrelated-name.json"
    if placement in {"ignored-notes", "unreadable-notes", "duplicate-keys"}:
        leaked = workspace / "notes.txt"
        with (workspace / ".git/info/exclude").open("a", encoding="utf-8") as stream:
            stream.write("\nnotes.txt\n")
    if placement in {"inside", "copy"}:
        leaked.write_bytes(spec.read_bytes())
    else:
        obj = json.loads(spec.read_text(encoding="utf-8"))
        content = json.dumps(obj, indent=4, sort_keys=True)
        if placement == "duplicate-keys":
            content = '{"author": "overridden",' + content[1:]
        leaked.write_text(content, encoding="utf-8")
    if placement == "unreadable-notes":
        read_bytes = type(leaked).read_bytes

        def deny_notes(path):
            if path == leaked:
                raise PermissionError("cannot read notes.txt")
            return read_bytes(path)

        monkeypatch.setattr(type(leaked), "read_bytes", deny_notes)
    report = evaluate_next_change(
        workspace,
        candidate,
        followup,
        leaked if placement == "inside" else spec,
        receipt,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    if placement == "unreadable-notes":
        assert report["findings"] == ["cannot read notes.txt"]
    else:
        assert any(
            "hidden spec" in reason and "workspace" in reason
            for reason in report["findings"]
        )


@pytest.fixture
def probe(change):
    workspace, baseline, candidate, _ = change
    binding = {
        "evidence_kind": SYNTHETIC,
        "baseline_sha": baseline,
        "candidate_sha": candidate,
        "diff_sha256": git_diff_digest(workspace, baseline, candidate),
    }
    engine = {"path": "src/engine.py", "side": "candidate", "line": 1}
    parser = {"path": "src/parser.py", "side": "candidate", "line": 1}
    inventory = {
        **binding,
        "reviewer": "inventory-reviewer",
        "incidental": [
            {
                "path": "src/engine.py",
                "side": "candidate",
                "line": 5,
                "rationale": "Changes only the wording of a comment.",
            },
            {
                "path": "src/marker",
                "side": "file",
                "rationale": "Adds an empty housekeeping marker with no source lines.",
            },
        ],
        "decisions": [
            {
                "id": "capacity",
                "kind": "architecture",
                "summary": "Default to a nonzero capacity.",
                "anchors": [engine],
            },
            {
                "id": "strict",
                "kind": "architecture",
                "summary": "Reject malformed input strictly.",
                "anchors": [parser],
            },
            {
                "id": "assuming-strict",
                "kind": "assumption",
                "summary": "Callers can handle errors.",
                "anchors": [parser],
            },
            {
                "id": "hardening",
                "kind": "hardening",
                "summary": "No eager repair of invalid input.",
                "anchors": [parser],
            },
        ],
    }
    questions = [
        (
            "capacity",
            "What happens to the first request at capacity one?",
            "The first request can be admitted; zero would reject it.",
        ),
        (
            "strict",
            "What does a caller observe on malformed input?",
            "The parser returns an error rather than silently repairing the payload.",
        ),
    ]
    probe_record = {
        **binding,
        "facilitator": "facilitator",
        "respondent": "developer",
        "disclosures": [
            {
                "decision_id": decision["id"],
                "summary": decision["summary"],
                "rejected_alternative": "Keep the old default.",
                "disposition": "keep",
            }
            for decision in inventory["decisions"]
        ],
        "rounds": [
            {
                "id": f"round-{i}",
                "decision_id": decision,
                "question": question,
                "answer": answer,
                "verdict": "aligned",
            }
            for i, (decision, question, answer) in enumerate(questions)
        ],
    }
    attestations = [
        {
            **binding,
            "round_id": row["id"],
            "decision_id": row["decision_id"],
            "reviewer": "answer-reviewer",
            "question": row["question"],
            "answer": row["answer"],
            "answer_context_sha256": comprehension_answer_digest(
                probe_record,
                next(
                    decision
                    for decision in inventory["decisions"]
                    if decision["id"] == row["decision_id"]
                ),
                row,
            ),
            "assessment": "mechanism",
            "reasoning": "Names the changed behavior, its cause, and the boundary case.",
        }
        for row in probe_record["rounds"]
    ]
    return inventory, probe_record, attestations


def test_reverse_align_verifies_a_complete_diff_bound_receipt(change, probe):
    workspace, baseline, candidate, _ = change
    report = verify_comprehension(
        workspace, baseline, candidate, *probe, evidence_kind=SYNTHETIC
    )
    assert report["evidence_kind"] == SYNTHETIC
    assert report["passed"], report["findings"]


@pytest.mark.parametrize("binary_blob", [None, b"\0\n", b"\xff\n"])
def test_reverse_align_requires_all_text_hunks_despite_git_attributes(
    change, probe, tmp_path, binary_blob
):
    workspace, baseline, candidate, _ = change
    workspace = shutil.copytree(workspace, tmp_path / "attributes")
    _git(workspace, "checkout", "--detach", candidate)
    (workspace / "src/engine.py").write_bytes(
        b"capacity = 1\n\n\n\nbackpressure = True\n"
    )
    (workspace / ".git/info/attributes").write_bytes(
        b"src/engine.py -diff\nsrc/blob.dat diff\n"
    )
    inventory = probe[0]
    # The second engine hunk adds backpressure, not a comment.
    inventory["incidental"].pop(0)
    if binary_blob is not None:
        (workspace / "src/blob.dat").write_bytes(binary_blob)
        inventory["incidental"].append(
            {
                "path": "src/blob.dat",
                "side": "file",
                "rationale": "Adds a binary asset.",
            }
        )
    _git(workspace, "add", "src")
    _git(workspace, "commit", "--quiet", "-m", "Add backpressure")
    candidate = _git(workspace, "rev-parse", "HEAD")
    inventory.update(
        candidate_sha=candidate,
        diff_sha256=git_diff_digest(workspace, baseline, candidate),
    )

    report = verify_comprehension(
        workspace, baseline, candidate, *probe, evidence_kind=SYNTHETIC
    )
    assert not report["passed"]
    assert report["findings"] == [
        "inventory does not classify all changed hunks (path, hunk; 0 means no lines): "
        "[('src/engine.py', 2)]"
    ]


def test_hidden_and_comprehension_receipts_cannot_be_relabeled(
    change, hidden_trial, probe
):
    workspace, baseline, candidate, followup = change
    spec, receipt = hidden_trial
    reports = (
        evaluate_next_change(
            workspace, candidate, followup, spec, receipt, evidence_kind=MEASURED
        ),
        verify_comprehension(
            workspace, baseline, candidate, *probe, evidence_kind=MEASURED
        ),
    )
    for report in reports:
        assert not report["passed"]
        assert any(
            "evidence_kind does not match" in reason for reason in report["findings"]
        )


@pytest.mark.parametrize(
    ("missing", "diagnostic"),
    [
        ("inventory_surface", "inventory does not classify all changed hunks"),
        ("decision_probe", "lack independently verified understanding"),
        ("answer_attestation", "lack an independent answer attestation"),
        ("answer_binding", "does not bind the exact decision, question and answer"),
        ("one_probe", "must contain one question"),
    ],
)
def test_reverse_align_rejects_missing_or_unverified_decisions(
    change, probe, missing, diagnostic
):
    workspace, baseline, candidate, _ = change
    inventory, record, answers = probe
    if missing == "inventory_surface":
        inventory["decisions"] = inventory["decisions"][:1]
        record["disclosures"] = record["disclosures"][:1]
        record["rounds"] = record["rounds"][:1]
        answers = answers[:1]
    elif missing == "decision_probe":
        record["rounds"].pop()
        answers.pop()
    elif missing == "answer_attestation":
        answers.pop()
    elif missing == "answer_binding":
        answers[-1]["answer"] = "A different answer."
    else:
        record["rounds"][-1]["question"] += " Does it also preserve valid input?"
        answers[-1]["question"] = record["rounds"][-1]["question"]
    report = verify_comprehension(
        workspace,
        baseline,
        candidate,
        inventory,
        record,
        answers,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    assert any(diagnostic in finding for finding in report["findings"])


@pytest.mark.parametrize(
    "placement", ["original candidate", "follow-up", "unavailable"]
)
def test_hidden_spec_scans_all_pinned_tree_blobs(
    change, hidden_trial, tmp_path, placement
):
    workspace, _, candidate, followup = change
    workspace = shutil.copytree(workspace, tmp_path / "pinned-trees")
    spec, receipt = hidden_trial
    notes = workspace / "notes.txt"
    pinned_candidate = placement != "follow-up"
    if pinned_candidate:
        _git(workspace, "checkout", "--quiet", "--detach", candidate)
    if placement == "unavailable":
        notes.write_text("This blob is not the hidden spec.\n", encoding="utf-8")
    else:
        content = json.loads(spec.read_bytes())
        notes.write_text(
            json.dumps(content, indent=4, sort_keys=True), encoding="utf-8"
        )
    _git(workspace, "add", "notes.txt")
    _git(workspace, "commit", "--quiet", "--amend", "--no-edit")
    if pinned_candidate:
        candidate = _git(workspace, "rev-parse", "HEAD")
        _git(workspace, "cherry-pick", "--no-commit", followup)
        _git(workspace, "rm", "--quiet", "notes.txt")
        _git(workspace, "commit", "--quiet", "-m", "followup without notes")
    followup = _git(workspace, "rev-parse", "HEAD")
    receipt["before"]["head"], receipt["after"]["head"] = candidate, followup
    if placement == "unavailable":
        oid = _git(workspace, "rev-parse", f"{candidate}:notes.txt")
        blob = workspace / ".git/objects" / oid[:2] / oid[2:]
        blob.chmod(0o600)
        blob.unlink()
        diagnostic = "cannot read blob"
    else:
        diagnostic = f"a hidden spec copy is tracked in the {placement} tree"
    report = evaluate_next_change(
        workspace, candidate, followup, spec, receipt, evidence_kind=SYNTHETIC
    )
    assert not report["passed"]
    assert any(diagnostic in finding for finding in report["findings"])


@pytest.mark.parametrize(
    "classified", ["omitted", "assumption_and_hardening", "file_level", "overlap"]
)
def test_reverse_align_requires_disjoint_classification_of_each_hunk(
    change, probe, classified
):
    workspace, baseline, candidate, _ = change
    inventory, record, answers = probe
    changed_comment = inventory["incidental"].pop(0)
    capacity, _, assumption, hardening = inventory["decisions"]
    # Neither non-architectural decision can supply the missing classification.
    anchor = (
        changed_comment
        if classified == "assumption_and_hardening"
        else capacity["anchors"][0]
    )
    for decision in (assumption, hardening):
        decision["anchors"] = [{key: anchor[key] for key in ("path", "side", "line")}]
    if classified == "file_level":
        inventory["incidental"].append(
            {**changed_comment, "side": "file", "line": None}
        )
        expected = "incidental anchor is not a changed line"
    elif classified == "overlap":
        inventory["incidental"].extend(
            [
                changed_comment,
                {**changed_comment, **capacity["anchors"][0]},
            ]
        )
        expected = "architectural incidental classification"
    else:
        expected = "('src/engine.py', 2)"
    report = verify_comprehension(
        workspace,
        baseline,
        candidate,
        inventory,
        record,
        answers,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    assert any(expected in finding for finding in report["findings"])


@pytest.mark.parametrize("changed", ["summary", "anchor", "kind", "respondent"])
def test_reverse_align_answer_digest_binds_reviewed_context(change, probe, changed):
    workspace, baseline, candidate, _ = change
    inventory, record, answers = probe
    decision = inventory["decisions"][0]
    if changed == "summary":
        decision["summary"] = "Admit the first request."
        record["disclosures"][0]["summary"] = decision["summary"]
    elif changed == "anchor":
        decision["anchors"][0]["side"] = "baseline"  # Same hunk; still valid coverage.
    elif changed == "kind":
        decision["kind"] = "hardening"
        inventory["incidental"].append(
            {
                **decision["anchors"][0],
                "rationale": "The inventory no longer treats this hunk as architectural.",
            }
        )
    else:
        record["respondent"] = "other-developer"
    report = verify_comprehension(
        workspace,
        baseline,
        candidate,
        inventory,
        record,
        answers,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    assert report["findings"] == ["answer context digest does not match in round-0"]


@pytest.mark.parametrize("aliased_inventory", [False, True])
def test_reverse_align_rejects_padded_alias_for_later_gap(
    change, probe, aliased_inventory
):
    workspace, baseline, candidate, _ = change
    inventory, record, answers = probe
    record["rounds"].append(
        {
            **record["rounds"][0],
            "id": "later-capacity-gap",
            "decision_id": " capacity ",
            "verdict": "gap",
            "scope": "src/engine.py",
            "reason": "The respondent no longer explains the admission boundary.",
        }
    )
    if aliased_inventory:
        inventory["decisions"].append({**inventory["decisions"][0], "id": " capacity "})
        record["disclosures"].append(
            {**record["disclosures"][0], "decision_id": " capacity "}
        )
    report = verify_comprehension(
        workspace,
        baseline,
        candidate,
        inventory,
        record,
        answers,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    label = "decision.id" if aliased_inventory else "round.decision_id"
    assert report["findings"] == [f"{label} must not have surrounding whitespace"]


@pytest.mark.parametrize(
    ("section", "field", "label"),
    [
        ("disclosures", "decision_id", "disclosure.decision_id"),
        ("rounds", "id", "round.id"),
        ("answers", "round_id", "attestation.round_id"),
        ("answers", "decision_id", "attestation.decision_id"),
    ],
)
def test_reverse_align_rejects_padded_ids_at_every_reference(
    change, probe, section, field, label
):
    workspace, baseline, candidate, _ = change
    inventory, record, answers = probe
    first = (answers if section == "answers" else record[section])[0]
    first[field] = f" {first[field]} "
    report = verify_comprehension(
        workspace,
        baseline,
        candidate,
        inventory,
        record,
        answers,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    assert report["findings"] == [f"{label} must not have surrounding whitespace"]


def test_comprehension_cli_reads_context_bound_receipts(
    change, probe, tmp_path, capsys
):
    workspace, baseline, candidate, _ = change
    inputs = [
        str(_json(tmp_path / f"record-{i}.json", value))
        for i, value in enumerate(probe)
    ]
    status = main(
        [
            "comprehension",
            str(workspace),
            baseline,
            candidate,
            *inputs,
            "--evidence-kind",
            SYNTHETIC,
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert status == 0
    assert report["verified_decisions"] == ["capacity", "strict"]
