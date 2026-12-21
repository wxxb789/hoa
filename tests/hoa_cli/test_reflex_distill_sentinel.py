"""Acceptance controls for the on-demand Reflex CLI and its local evidence contracts."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hoa_cli.personal.proposal import validate_proposal_record
from hoa_cli.reflex.commands import main, register


def _run(capsys, *args: object, code: int = 0) -> dict:
    result = main([str(arg) for arg in args])
    captured = capsys.readouterr()
    assert result == code, captured
    assert not captured.err
    return json.loads(captured.out)


def _json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _skill(root: Path, name: str, description: str, *, hidden: bool = False) -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    path = directory / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: {json.dumps(description, ensure_ascii=False)}\n"
        f"disable-model-invocation: {str(hidden).lower()}\n---\n# {name}\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    "query", ["Plan a wedding banquet", "Write a poem about a parquet floor"]
)
def test_retrieve_abstains_on_hard_negatives(tmp_path, capsys, query):
    _skill(tmp_path, "parquet-schema", "Validate parquet schemas before ingestion")
    result = _run(capsys, "retrieve", "--query", query, "--skills-dir", tmp_path)
    assert result["status"] == "abstain"
    assert result["selected"] == []
    assert result["snippet"] == ""
    assert result["reason"]


def test_retrieve_hidden_requires_explicit_caller_choice(tmp_path, capsys):
    _skill(
        tmp_path,
        "parquet-audit",
        "Audit parquet schemas for malformed metadata",
        hidden=True,
    )
    query = (
        "retrieve",
        "--query",
        "Inspect schemas for malformed metadata",
        "--skills-dir",
        tmp_path,
    )
    unrelated = _run(
        capsys,
        "retrieve",
        "--query",
        "Plan a wedding banquet",
        "--skills-dir",
        tmp_path,
    )
    assert unrelated["skipped_hidden"] == []
    autonomous = _run(capsys, *query)
    assert autonomous["status"] == "abstain"
    assert autonomous["skipped_hidden"] == ["parquet-audit"]
    assert autonomous["selected"] == []
    assert autonomous["snippet"] == ""
    explicit = _run(capsys, *query, "--explicit-skill", "parquet-audit")
    assert explicit["status"] == "selected"
    assert [(item["kind"], item["id"]) for item in explicit["selected"]] == [
        ("skill", "parquet-audit")
    ]
    assert explicit["skipped_hidden"] == []


def test_retrieve_does_not_use_skill_exclusions_as_positive_cues(tmp_path, capsys):
    _skill(
        tmp_path,
        "probe-runner",
        "Run hermetic verification probes. Not for CI gate policy design.",
    )
    args = ("retrieve", "--skills-dir", tmp_path, "--query")
    assert _run(capsys, *args, "Run hermetic verification probes")["selected"] == [
        {"kind": "skill", "id": "probe-runner"}
    ]
    excluded = _run(capsys, *args, "Design CI gate policy")
    assert excluded["status"] == "abstain"
    assert excluded["selected"] == []


def test_retrieve_abstains_on_a_declared_hard_negative_despite_strong_overlap(
    tmp_path, capsys
):
    query = "Validate parquet schemas for practice"
    store = _json(
        tmp_path / "store.json",
        {
            "preferences": [
                {
                    "id": "schema-check",
                    "text": "Validate parquet schemas",
                    "hard_negatives": [query],
                }
            ]
        },
    )
    args = ("retrieve", "--prefs-store", store, "--query")
    assert _run(capsys, *args, "Validate parquet schemas")["status"] == "selected"
    result = _run(capsys, *args, query)
    assert result["status"] == "abstain"
    assert result["reason"] == "hard_negative"
    assert result["selected"] == []


def test_retrieve_does_not_choose_arbitrarily_between_tied_skills(tmp_path, capsys):
    description = "Validate parquet schemas before ingestion"
    _skill(tmp_path, "alpha", description)
    args = ("retrieve", "--query", description, "--skills-dir", tmp_path)
    assert [item["id"] for item in _run(capsys, *args)["selected"]] == ["alpha"]
    _skill(tmp_path, "bravo", description)
    result = _run(capsys, *args)
    assert result["status"] == "abstain"
    assert result["reason"] == "ambiguous"
    assert result["selected"] == []


def test_retrieve_scope_and_verified_incident_eligibility(tmp_path, capsys):
    store = _json(
        tmp_path / "store.json",
        {
            "preferences": [
                {
                    "id": "schema-preference",
                    "text": "Validate parquet schemas before ingestion.",
                    "terms": ["parquet schemas"],
                    "scope": {
                        "repo": "catalog",
                        "path": "src/import",
                        "workflow": "ingest",
                    },
                },
            ],
            "incidents": [
                {
                    "id": "schema-mismatch",
                    "text": "Parquet schemas rejected a missing field.",
                    "terms": ["parquet schemas"],
                    "verified": True,
                    "evidence_ref": "run-17",
                    "scope": {
                        "repo": "catalog",
                        "path": "src/import",
                        "workflow": "ingest",
                    },
                },
                {
                    "id": "unverified",
                    "text": "Validate parquet schemas before ingestion.",
                    "verified": False,
                },
            ],
        },
    )
    args = (
        "retrieve",
        "--query",
        "Validate parquet schemas before ingestion",
        "--prefs-store",
        store,
        "--repo",
        "catalog",
        "--workflow",
        "ingest",
    )
    picked = _run(capsys, *args, "--path", "src/import/read.py")
    assert {(item["kind"], item["id"]) for item in picked["selected"]} == {
        ("preference", "schema-preference"),
        ("incident", "schema-mismatch"),
    }
    outside = _run(capsys, *args, "--path", "src/importer/read.py")
    assert outside["status"] == "abstain"
    assert outside["selected"] == []


def test_retrieve_budget_counts_actual_utf8_snippet_and_never_truncates(
    tmp_path, capsys
):
    text = "Validate parquet schemas before ingestion — 检查表结构 🧪"
    store = _json(
        tmp_path / "store.json",
        {"preferences": [{"id": "parquet-import", "text": text}]},
    )
    args = (
        "retrieve",
        "--query",
        "Validate parquet schemas before ingestion",
        "--prefs-store",
        store,
    )
    default = _run(capsys, *args)
    assert default["status"] == "selected"
    assert text in default["snippet"]
    tokens = len(default["snippet"].encode("utf-8"))
    assert default["tokens"] == tokens
    assert 1 < tokens <= 300
    fits = _run(capsys, *args, "--max-tokens", tokens)
    assert fits["snippet"] == default["snippet"]
    for budget in (0, tokens - 1):
        refused = _run(capsys, *args, "--max-tokens", budget)
        assert refused["status"] == "abstain"
        assert refused["selected"] == []
        assert refused["snippet"] == ""
        assert refused["tokens"] == 0


@pytest.fixture
def incident_packet():
    return {
        "incidents": [
            {
                "incident_id": "missing-locale",
                "origin_fingerprint": "origin-1",
                "source": "mine",
                "ref": "incident-11",
                "summary": "Import yielded a null locale.",
            },
            {
                "incident_id": "missing-locale",
                "origin_fingerprint": "origin-2",
                "source": "mine",
                "ref": "incident-24",
                "summary": "Retry yielded a null locale again.",
            },
        ],
        "data_origin": "synthetic",
        "minimal_repro": {"buggy": {"locale": None}, "fixed": {"locale": "en"}},
        "constraint": {"constraint_type": "test", "pointer": "/locale", "equals": "en"},
        "retire_prose": {
            "target_skill": "import-workflow",
            "target_section": "Preferences",
            "target_text": "Remember to supply the default locale during import.",
            "positive_examples": [
                {"prompt": "Import rows with a missing locale", "expected_match": True}
            ],
            "hard_negatives": [
                {"prompt": "Export rows for all locales", "expected_match": False}
            ],
        },
    }


@pytest.mark.parametrize(
    ("buggy", "fixed", "must_fail", "clean_pass"),
    [("en", "en", False, True), ("en", "es", False, False), (None, "es", True, False)],
    ids=["vacuous", "reversed", "broken"],
)
def test_distill_refuses_prose_retirement_without_both_proofs(
    tmp_path,
    capsys,
    incident_packet,
    buggy,
    fixed,
    must_fail,
    clean_pass,
):
    incident_packet["minimal_repro"] = {
        "buggy": {"locale": buggy},
        "fixed": {"locale": fixed},
    }
    incident_packet.update(must_fail_verified=True, clean_pass_verified=True)
    packet = _json(tmp_path / "incidents.json", incident_packet)
    result = _run(capsys, "distill", "--input", packet, code=1)
    assert result["status"] == "rejected"
    assert result["must_fail_verified"] is must_fail
    assert result["clean_pass_verified"] is clean_pass
    assert result["retire_prose"] is None


def test_distill_positive_proof_emits_canonical_retirement_candidate(
    tmp_path, capsys, incident_packet
):
    packet = _json(tmp_path / "incidents.json", incident_packet)
    original = packet.read_bytes()
    result = _run(capsys, "distill", "--input", packet)
    assert packet.read_bytes() == original
    assert result["status"] == "verified"
    assert result["must_fail_verified"] is True
    assert result["clean_pass_verified"] is True
    assert result["minimal_repro"] == incident_packet["minimal_repro"]
    constraint = result["constraint"]
    assert constraint["constraint_type"] == "test"
    assert result["proofs"]["buggy"]["returncode"] == 1
    assert result["proofs"]["fixed"]["returncode"] == 0
    candidate = result["retire_prose"]
    assert candidate["action"] == "retire"
    assert candidate["target_text"] == incident_packet["retire_prose"]["target_text"]
    record = candidate["proposal"]
    assert validate_proposal_record(record) == record
    assert record["schema_version"] == "hoa.proposal.v1"
    assert record["data_origin"] == "synthetic"
    assert record["weakens_gate"] is False
    assert {"incident-11", "incident-24"} <= {
        ref["ref"] for ref in record["evidence_refs"]
    }

    (tmp_path / "check.py").write_text(constraint["assertion_source"], encoding="utf-8")
    _json(tmp_path / "constraint.json", constraint)
    for side, expected in [("buggy", 1), ("fixed", 0)]:
        _json(tmp_path / "fixture.json", result["minimal_repro"][side])
        proof = subprocess.run(
            [sys.executable, *constraint["command"][1:]],
            cwd=tmp_path,
            capture_output=True,
            timeout=10,
        )
        assert proof.returncode == expected, proof.stderr


def test_distill_does_not_turn_duplicate_incident_rows_into_recurrence(
    tmp_path, capsys, incident_packet
):
    incident_packet["incidents"][1]["origin_fingerprint"] = incident_packet[
        "incidents"
    ][0]["origin_fingerprint"]
    packet = _json(tmp_path / "incidents.json", incident_packet)
    result = _run(capsys, "distill", "--input", packet, code=1)
    assert result["status"] == "rejected"
    assert result["retire_prose"] is None
    assert result["must_fail_verified"] is False
    assert result["clean_pass_verified"] is False


def _review(*ids: str) -> dict:
    return {"findings": [{"id": identifier, "severity": "high"} for identifier in ids]}


def _failure(revision: str = "a") -> dict:
    return {
        "kind": "command",
        "command": "pytest",
        "exit_code": 1,
        "error_signature": "unexpected locale",
        "revision": revision,
    }


@pytest.mark.parametrize(
    ("run", "kind", "recommendation"),
    [
        ({"events": [_failure()] * 3}, "spin", "reopen_premise"),
        (
            {"events": [{"kind": "command", "command": "pytest", "exit_code": 1}] * 3},
            "spin",
            "reopen_premise",
        ),
        (
            {"events": [{"kind": "edit", "revision": rev} for rev in "abab"]},
            "spin",
            "reopen_premise",
        ),
        (
            {
                "target_paths": ["src/import/"],
                "changed_paths": ["src/importer/unplanned.py"],
            },
            "drift",
            "reopen_premise",
        ),
        (
            {"expected_contracts": {"api": "v1"}, "observed_contracts": {"api": "v2"}},
            "drift",
            "escalate_owner",
        ),
        (
            {"status": "completed", "required_checks": ["pytest"], "verifications": []},
            "verification_gap",
            "escalate_owner",
        ),
        (
            {"review_rounds": [_review("same")] * 3},
            "review_non_convergence",
            "reopen_premise",
        ),
        (
            {"review_rounds": [_review("same"), _review("same", "new")]},
            "review_non_convergence",
            "escalate_owner",
        ),
    ],
    ids=[
        "identical-failures",
        "exit-only-failures",
        "oscillation",
        "scope",
        "contract",
        "missing-proof",
        "stalled-review",
        "expanding-review",
    ],
)
def test_sentinel_flags_specific_risks(tmp_path, capsys, run, kind, recommendation):
    path = _json(tmp_path / "run.json", run)
    original = path.read_bytes()
    result = _run(capsys, "sentinel", "--run", path)
    assert result["recommendation"] == recommendation
    assert result["advisory_only"] is True
    assert kind in {finding["kind"] for finding in result["findings"]}
    assert path.read_bytes() == original


def test_sentinel_progress_requires_current_and_passing_edge_evidence(tmp_path, capsys):
    run = {
        "status": "completed",
        "revision": "b",
        "target_paths": ["src/import/"],
        "changed_paths": ["src/import/loader.py"],
        "required_checks": ["pytest"],
        "required_edge_cases": ["empty"],
        "verifications": [
            {"command": "pytest", "exit_code": 0, "revision": "b", "case": "empty"}
        ],
        "events": [_failure(), _failure(), {"kind": "progress"}, _failure("b")],
        "review_rounds": [_review("derived", "same"), _review("same"), _review()],
    }
    path = _json(tmp_path / "run.json", run)
    good = _run(capsys, "sentinel", "--run", path)
    assert good["recommendation"] == "continue"
    assert good["review_trajectory"] == "converging"
    assert good["findings"] == []

    for change in ({"revision": "a"}, {"case": "other"}):
        check = run["verifications"][0]
        bad = dict(run, verifications=[check | change])
        result = _run(capsys, "sentinel", "--run", _json(path, bad))
        assert result["recommendation"] == "escalate_owner"
        assert "verification_gap" in {finding["kind"] for finding in result["findings"]}

    run["verifications"].append(run["verifications"][0] | {"exit_code": 1})
    failed = _run(capsys, "sentinel", "--run", _json(path, run))
    assert failed["recommendation"] == "escalate_owner"
    assert "verification_gap" in {finding["kind"] for finding in failed["findings"]}


def test_sentinel_flags_completion_bound_to_a_revision_before_an_observed_edit(
    tmp_path, capsys
):
    run = _json(
        tmp_path / "run.json",
        {
            "status": "completed",
            "revision": "a",
            "required_checks": ["pytest"],
            "events": [{"kind": "edit", "revision": "b"}],
            "verifications": [{"command": "pytest", "exit_code": 0, "revision": "a"}],
        },
    )
    result = _run(capsys, "sentinel", "--run", run)
    assert result["recommendation"] == "escalate_owner"
    assert "revision_conflict" in {finding["code"] for finding in result["findings"]}


def test_sentinel_ledger_does_not_reuse_other_goal_or_other_revision_proof(
    tmp_path, capsys
):
    ledger = tmp_path / "ledger.tsv"
    header = "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\trounds_simplify\trounds_review\tfindings\tnext_action\tnote"

    def row(goal: str, stage: str, head: str) -> str:
        note = (
            f"exit=0 code=ok head={head[:7]} scope={'1' * 12} pushed=yes"
            if stage == "commit"
            else "exit=0"
        )
        return f"2026-01-01T00:00:00Z\tcatalog\t{goal}\t{stage}\t{'0' * 40}\t{head}\t-\tpytest rc=0\t-\t-\t-\t-\t{note}"

    current = "a" * 40
    rows = [
        row("0006", "commit", current),
        row("0005", "commit", "b" * 40),
        row("0005", "implement", current),
        row("0005", "commit", current).replace(
            "exit=0 code=ok", "exit=2 code=HEAD_MOVED"
        ),
    ]
    path = _json(
        tmp_path / "run.json",
        {"status": "completed", "revision": current, "required_checks": ["pytest"]},
    )
    args = (
        "sentinel",
        "--run",
        path,
        "--ledger",
        ledger,
        "--repo",
        "catalog",
        "--goal",
        "0005",
    )
    ledger.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    missing = _run(capsys, *args)
    assert missing["recommendation"] == "escalate_owner"
    assert "verification_gap" in {finding["kind"] for finding in missing["findings"]}
    with ledger.open("a", encoding="utf-8") as stream:
        stream.write(row("0005", "commit", current) + "\n")
    verified = _run(capsys, *args)
    assert verified["recommendation"] == "continue"
    assert verified["findings"] == []


def test_sentinel_checks_both_sides_of_renames_and_reads_review_log(tmp_path, capsys):
    run = _json(tmp_path / "run.json", {"target_paths": ["src/import/"]})
    diff = tmp_path / "changes.diff"
    diff.write_text(
        "diff --git a/src/other/loader.py b/src/import/loader.py\n"
        "similarity index 100%\nrename from src/other/loader.py\nrename to src/import/loader.py\n",
        encoding="utf-8",
    )
    log = tmp_path / "reviews.jsonl"
    log.write_text(
        "\n".join(map(json.dumps, [_review("same", "fixed"), _review("same")])) + "\n",
        encoding="utf-8",
    )
    result = _run(capsys, "sentinel", "--run", run, "--diff", diff, "--review-log", log)
    assert result["recommendation"] == "reopen_premise"
    assert result["review_trajectory"] == "converging"
    assert {finding["kind"] for finding in result["findings"]} == {"drift"}
    assert "src/other/loader.py" in json.dumps(result["findings"])


def test_module_entrypoint_and_host_registration_use_same_contract(capsys):
    parser = argparse.ArgumentParser(prog="hoa")
    register(parser.add_subparsers(dest="group", required=True))
    args = parser.parse_args(
        ["reflex", "retrieve", "--query", "Plan a wedding banquet"]
    )
    assert args.func(args) == 0
    hosted = json.loads(capsys.readouterr().out)

    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "hoa_cli.reflex",
            "retrieve",
            "--query",
            "Plan a wedding banquet",
        ],
        env=os.environ | {"PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert json.loads(result.stdout) == hosted
    assert hosted["status"] == "abstain"
