"""Acceptance controls for the on-demand Reflex CLI and its local evidence contracts."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hoa_cli.proposal_record import validate_proposal_record
from hoa_cli.reflex.commands import main
from hoa_cli.reflex.retrieve import retrieve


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


@pytest.fixture
def workflow_skills(tmp_path):
    gdd = _skill(tmp_path, "gdd", "Run the next stage of a goal through headless CLI")
    with gdd.open("a", encoding="utf-8") as stream:
        stream.write(
            '\n## Triggers\n\n- "Run the next goal"\n- "Start the next goal"\n'
        )
    _skill(tmp_path, "sentinel", "Detect stalled review rounds")
    _skill(tmp_path, "review", "Inspect source changes")
    _skill(tmp_path, "no-op", "Verify idempotence for a no-op")
    for name in ("tracker", "run-tracker"):
        _skill(tmp_path, name, "Track execution progress")
    schema = _skill(
        tmp_path, "parquet-schema", "Validate parquet schemas before ingestion"
    )
    with schema.open("a", encoding="utf-8") as stream:
        stream.write('\n## Triggers\n\n- "inspect import manifests"\n')
    return tmp_path


@pytest.mark.parametrize(
    ("query", "selected"),
    [
        ("Start the next goal", "gdd"),
        ("Validate parquet schemas before ingestion", "parquet-schema"),
        ("gdd", "gdd"),
        ("Run the next goal", "gdd"),
        ("Run the next goal; skip gdd; use sentinel.", "sentinel"),
        ("Use no-op.", "no-op"),
        ("Use no-op: skip sentinel.", "no-op"),
        ("Use gdd, avoid no-op.", "gdd"),
        ("Use run-tracker; skip sentinel.", "run-tracker"),
        ("Use tracker; skip sentinel.", "tracker"),
        ("Use run-tracker.", "run-tracker"),
        ("Use tracker.", "tracker"),
        ("Use gdd for the next headless CLI goal; validate parquet schemas.", "gdd"),
        ("Plan a wedding banquet", None),
        ("Write a poem about a parquet floor", None),
        ("How do I clean a parquet floor before waxing?", None),
        ("Validate a parquet floor before waxing.", None),
        ("Check the rust on patio furniture.", None),
        ("What is the next stage of the Tour de France?", None),
        ("Can you validate a parquet floor for waxing with a damp cloth?", None),
    ],
)
def test_retrieve_positive_evidence(workflow_skills, capsys, query, selected):
    _skill(workflow_skills, "rust-lint", "Check Rust macros for compiler lint warnings")
    result = _run(capsys, "retrieve", "--skills-dir", workflow_skills, "--query", query)
    if selected:
        assert result["selected"] == [{"kind": "skill", "id": selected}]
        assert result["reason"] == "lexical_match"
    else:
        assert result["status"] == "abstain"
        assert result["selected"] == []
        assert result["snippet"] == ""
        assert result["reason"]


_GDD_DENIALS = (
    "Run the next goal, but do not use gdd.",
    "Run the next goal; skip gdd.",
    "Run the next goal; never use gdd.",
    "Run the next goal; without gdd.",
    "Run the next goal; please exclude gdd.",
    "Run the next goal, but gdd must not be used.",
    "Run the next goal, but gdd must never be used.",
    "Run the next goal, but gdd could never be used here.",
    "Use gdd to run the next goal, but gdd must never be used.",
    "Run the next goal; gdd should no longer run.",
    "gdd does not apply here",
    *(
        f"Run the next goal; gdd {modal} be used."
        for modal in (
            "should not|shall not|will not|can not|may not|cannot|can’t|"
            "couldn't|wouldn't|shan't|shouldn't|mustn't|won't"
        ).split("|")
    ),
    "Run the next goal; gdd is not to be used.",
    "Run the next goal; gdd was not approved.",
    "Run the next goal; gdd mightn't be allowed.",
    "Run the next goal; no gdd.",
    "Run the next goal, not gdd.",
    "Run the next goal; avoid gdd.",
)


@pytest.mark.parametrize(
    ("query", "names"),
    [
        *((query, ("gdd",)) for query in _GDD_DENIALS),
        ("Use of gdd and sentinel is not allowed.", ("gdd", "sentinel")),
        ("Use of gdd and the sentinel is not allowed.", ("gdd", "sentinel")),
        ("gdd and sentinel are not allowed.", ("gdd", "sentinel")),
        ("gdd or sentinel must not be used.", ("gdd", "sentinel")),
        (
            "Validate parquet schemas, but avoid inspect import manifests.",
            ("parquet-schema",),
        ),
    ],
)
def test_retrieve_vetoes_negated_names_and_cues(workflow_skills, capsys, query, names):
    args = ("retrieve", "--skills-dir", workflow_skills, "--query", query)
    for opts in ((), *(("--explicit-skill", name) for name in names)):
        result = _run(capsys, *args, *opts)
        assert result["status"] == "abstain"
        assert result["selected"] == []
        assert result["reason"] == "negated"


@pytest.mark.parametrize(
    ("query", "allowed", "denied"),
    [
        *(
            (query, "gdd", "sentinel")
            for query in (
                "Use gdd and please do not use sentinel.",
                "Use gdd and do not use sentinel.",
                "Use gdd, do not use sentinel.",
                "Use gdd, without sentinel.",
                "gdd and please do not use sentinel.",
                "Use gdd and don't use sentinel.",
                "Use GDD and DON’T use SENTINEL.",
                "Run the next goal and never use sentinel.",
                "Do not use sentinel and please use gdd.",
                "Do not use sentinel and use gdd.",
            )
        ),
        ("Use run-tracker; skip tracker.", "run-tracker", "tracker"),
        ("Use tracker; skip run-tracker.", "tracker", "run-tracker"),
    ],
)
def test_retrieve_handles_mixed_commands(workflow_skills, capsys, query, allowed, denied):
    args = ("retrieve", "--skills-dir", workflow_skills, "--query", query)
    auto = _run(capsys, *args)
    manual = _run(capsys, *args, "--explicit-skill", allowed)
    assert manual["selected"] == auto["selected"] == [{"kind": "skill", "id": allowed}]
    assert (auto["reason"], manual["reason"]) == ("lexical_match", "explicit_skill")

    result = _run(capsys, *args, "--explicit-skill", denied)
    assert result["selected"] == []
    assert result["reason"] == "negated"


@pytest.mark.parametrize(
    "query",
    [
        "Run the next goal without invoking gdd.",
        "Run the next goal instead of gdd.",
        "Run the next goal; gdd and others must not be used.",
        "I would not say gdd is not useful unless sentinel fails",
        "Neither gdd nor sentinel should run unless requested",
        "Use gdd except when not avoiding sentinel",
        "Only use gdd if not skipping goals",
        "Use of gdd without checking sentinel is not allowed",
        "Use gdd or do not use sentinel.",
        "Do not avoid gdd.",
        "Do not use gdd and review.",
        "gdd, sentinel and review are not allowed.",
        "Do not use sentinel, run-tracker.",
        "Do not use sentinel and run-tracker.",
        "Avoid gdd and inspect import manifests and use sentinel.",
        "Run the next goal--don't use gdd",
        "Run the next goal, not-gdd",
        "Run the next goal; _not_ gdd",
    ],
)
def test_retrieve_abstains_on_ambiguous_negation_scope(workflow_skills, capsys, query):
    args = ("retrieve", "--skills-dir", workflow_skills, "--query", query)
    for name in (None, "gdd", "sentinel", "parquet-schema", "review", "run-tracker"):
        opts = ("--explicit-skill", name) if name else ()
        result = _run(capsys, *args, *opts)
        assert result["status"] == "abstain"
        assert result["selected"] == []
        assert result["reason"] == "ambiguous_negation_scope"
        assert "--exclude-skill" in result["diagnostic"]["message"]


def test_retrieve_cli_exclusions_override_manual_selection(workflow_skills, capsys):
    args = ("retrieve", "--skills-dir", workflow_skills, "--query")
    result = _run(capsys, *args, "Use gdd and sentinel.", "--exclude-skill", "sentinel")
    assert result["selected"] == [{"kind": "skill", "id": "gdd"}]
    exclusions = ("--exclude-skill", "gdd", "--exclude-skill", "sentinel")
    for opts in ((), ("--explicit-skill", "gdd"), ("--explicit-skill", "sentinel")):
        result = _run(capsys, *args, "Use gdd and sentinel.", *exclusions, *opts)
        assert result["selected"] == []
        assert result["reason"] == "negated"


@pytest.fixture(params=["missing", "corrupt"])
def broken_prefs_store(tmp_path, request):
    store = tmp_path / "prefs.json"
    if request.param == "corrupt":
        store.write_text("{", encoding="utf-8")
    return store


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ((), "explicit_skill"),
        (("--exclude-skill", "writer"), "negated"),
    ],
)
def test_retrieve_skips_store_for_immediate_explicit_decisions(
    capsys, tmp_path, broken_prefs_store, options, reason
):
    _skill(tmp_path, "writer", "Draft release announcements")
    result = _run(
        capsys,
        "retrieve",
        "--skills-dir",
        tmp_path,
        "--query",
        "Use writer",
        "--explicit-skill",
        "writer",
        "--prefs-store",
        broken_prefs_store,
        *options,
    )
    assert result["reason"] == reason
    assert result["selected"] == (
        [{"kind": "skill", "id": "writer"}] if reason == "explicit_skill" else []
    )


@pytest.mark.parametrize(
    ("query", "explicit"),
    [
        ("Use gdd.", None),
        ("Do not use it.", None),
        ("Do not use gdd.", None),
        ("Avoid unknown; use gdd or do not use gdd.", None),
        ("Use gdd; skip sentinel.", "gdd"),
    ],
)
def test_retrieve_reports_unreadable_store_before_parsing_negation(
    workflow_skills, broken_prefs_store, query, explicit
):
    with pytest.raises(ValueError, match=r"prefs_store .*prefs\.json"):
        retrieve(
            query=query,
            skills_dir=workflow_skills,
            prefs_store=broken_prefs_store,
            explicit_skill=explicit,
        )


def test_retrieve_uses_legacy_cues_to_disambiguate_explicit_negation(capsys, tmp_path):
    _skill(tmp_path, "alpha", "Review project milestones")
    _skill(tmp_path, "writer", "Draft release announcements")
    store = _json(
        tmp_path / "prefs.json",
        {
            "preferences": [
                {"id": "draft", "text": "Draft an outline", "terms": ["run writer"]}
            ]
        },
    )
    args = (
        "retrieve",
        "--skills-dir",
        tmp_path,
        "--explicit-skill",
        "writer",
        "--query",
        "Skip alpha and run writer",
    )
    assert _run(capsys, *args)["reason"] == "explicit_skill"
    result = _run(capsys, *args, "--prefs-store", store)
    assert result["reason"] == "ambiguous_negation_scope"
    assert result["selected"] == []


@pytest.mark.parametrize(
    "exclude_skills", [(), ("writer",)], ids=["selected", "excluded"]
)
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repo", " "),
        ("path", " "),
        ("stack", " "),
        ("workflow", " "),
        ("stack", 42),
        ("path", "src/../other"),
    ],
)
def test_retrieve_validates_selectors_before_explicit_decisions(
    tmp_path, exclude_skills, field, value
):
    _skill(tmp_path, "writer", "Draft release announcements")
    with pytest.raises(ValueError, match=rf"request scope: {field}\b"):
        retrieve(
            query="Use writer",
            skills_dir=tmp_path,
            explicit_skill="writer",
            exclude_skills=exclude_skills,
            **{field: value},
        )


@pytest.mark.parametrize(
    "denial", ["avoid rotate pallets", "never use the rotate pallets"]
)
def test_retrieve_recognizes_legacy_preference_cue_in_negation(
    capsys, tmp_path, denial
):
    store = _json(
        tmp_path / "prefs.json",
        {
            "preferences": [
                {"id": "schema", "text": "Validate parquet schemas"},
                {
                    "id": "rotate",
                    "text": "Rotate warehouse pallets",
                    "terms": ["rotate pallets"],
                },
            ]
        },
    )
    result = _run(
        capsys,
        "retrieve",
        "--prefs-store",
        store,
        "--query",
        f"Validate parquet schemas; {denial}.",
    )
    assert result["selected"] == [{"kind": "preference", "id": "schema"}]


def test_retrieve_api_exclusions_match_trimmed_exact_names(workflow_skills):
    result = retrieve(
        query="Use gdd and sentinel.",
        skills_dir=workflow_skills,
        exclude_skills=(" gdd ", "SENTINEL", "sent"),
    )
    assert result["selected"] == [{"kind": "skill", "id": "sentinel"}]
    assert result["reason"] == "lexical_match"


def test_retrieve_matches_an_authored_trigger_even_with_sparse_domain_overlap(
    tmp_path, capsys
):
    skill = _skill(tmp_path, "ledger-audit", "Compare ledger migration snapshots")
    with skill.open("a", encoding="utf-8") as stream:
        stream.write('\n## Triggers\n\n- "read rollup"\n')
    args = ("retrieve", "--skills-dir", tmp_path, "--query")
    nonmatch = _run(capsys, *args, "Read the quarterly rollup metrics")
    assert nonmatch["status"] == "abstain"
    result = _run(capsys, *args, "Read rollup metrics for quarterly totals")
    assert result["selected"] == [{"kind": "skill", "id": "ledger-audit"}]


def test_retrieve_rejects_single_term_overlap_between_different_domains(
    tmp_path, capsys
):
    _skill(tmp_path, "parquet-schema", "Validate parquet schemas.")
    args = ("retrieve", "--skills-dir", tmp_path, "--query")
    result = _run(capsys, *args, "Validate a parquet floor.")
    assert result["status"] == "abstain"
    assert result["selected"] == []
    assert _run(capsys, *args, "Check schemas for parquet data.")["selected"] == [
        {"kind": "skill", "id": "parquet-schema"}
    ]


def test_retrieve_requires_full_agreement_for_one_domain_term(tmp_path, capsys):
    _skill(tmp_path, "validate-ledger", "Inspect the ledger.")
    args = ("retrieve", "--skills-dir", tmp_path, "--query")
    assert _run(capsys, *args, "Inspect the ledger.")["selected"] == [
        {"kind": "skill", "id": "validate-ledger"}
    ]
    result = _run(capsys, *args, "Inspect the ledger totals.")
    assert result["status"] == "abstain"
    assert _run(capsys, *args, "Use validate-ledger for quarterly totals.")[
        "selected"
    ] == [{"kind": "skill", "id": "validate-ledger"}]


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
    _skill(tmp_path, "practice", "Rehearse workflows in isolation")
    query = "Validate parquet schemas for metadata; skip practice"
    result = _run(capsys, *args, query, "--skills-dir", tmp_path)
    assert result["selected"] == [{"kind": "preference", "id": "schema-check"}]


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
    assert default["budget_unit"] == "utf8_bytes"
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
    for field in ("positive_examples", "hard_negatives"):
        assert record[field] == incident_packet["retire_prose"][field]
    assert {(ref["source"], ref["ref"]) for ref in record["evidence_refs"]} == {
        ("mine", "incident-11"),
        ("mine", "incident-24"),
        ("reflex-distill", f"sha256:{result['evidence']['sha256']}"),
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


def test_distill_refuses_to_export_synthetic_evidence_as_measured(
    tmp_path, capsys, incident_packet
):
    incident_packet["data_origin"] = "measured"
    packet = _json(tmp_path / "incidents.json", incident_packet)
    assert _run(capsys, "distill", "--input", packet)["retire_prose"]["proposal"][
        "data_origin"
    ] == "measured"

    incident_packet["incidents"][0]["summary"] = "Synthetic example of a missing locale."
    _json(packet, incident_packet)
    assert main(["distill", "--input", str(packet)]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "mislabels synthetic evidence" in captured.err


@pytest.mark.parametrize(
    ("literal", "equals"),
    [("1e-400", 0.0), ("1.00000000000000001", 1.0)],
    ids=["float-underflow", "float-precision-loss"],
)
def test_distill_refuses_rounded_numeric_proofs(
    tmp_path, capsys, incident_packet, literal, equals
):
    incident_packet["constraint"].update(pointer="/rate", equals=equals)
    incident_packet["minimal_repro"] = {
        "buggy": {"rate": 0.1},
        "fixed": {"rate": equals},
    }
    path = _json(tmp_path / "incidents.json", incident_packet)
    constraint = _run(capsys, "distill", "--input", path)["constraint"]

    incident_packet["minimal_repro"]["fixed"]["rate"] = literal
    path.write_text(
        json.dumps(incident_packet).replace(json.dumps(literal), literal),
        encoding="utf-8",
    )
    assert main(["distill", "--input", str(path)]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert f"JSON float cannot round-trip as a finite float: {literal}" in captured.err

    (tmp_path / "check.py").write_text(constraint["assertion_source"], encoding="utf-8")
    _json(tmp_path / "constraint.json", constraint)
    (tmp_path / "fixture.json").write_text(f'{{"rate": {literal}}}', encoding="utf-8")
    replay = subprocess.run(
        [sys.executable, *constraint["command"][1:]],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert replay.returncode == 2
    assert not replay.stdout
    assert f"JSON float cannot round-trip as a finite float: {literal}" in replay.stderr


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
        "events": [
            _failure(),
            _failure(),
            {"kind": "progress"},
            _failure("b"),
            {"kind": "command", "command": "pytest", "exit_code": 0, "revision": "b"},
        ],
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


@pytest.mark.parametrize("status", ["running", "completed"])
def test_sentinel_does_not_let_a_stale_receipt_overwrite_an_edit(
    tmp_path, capsys, status
):
    events = [
        {"kind": "edit", "revision": "b"},
        {"kind": "command", "command": "pytest", "exit_code": 0, "revision": "a"},
    ]
    run = {"status": status, "events": events}
    path = tmp_path / "run.json"
    for verification in (
        [],
        [{"command": "lint", "exit_code": 0, "revision": "b"}],
    ):
        run["verifications"] = verification
        result = _run(capsys, "sentinel", "--run", _json(path, run))
        assert result["recommendation"] == "escalate_owner"
        finding = next(
            f for f in result["findings"] if f["code"] == "stale_verification"
        )
        assert finding["kind"] == "verification_gap"
        assert finding["evidence"]["revision"] == "b"
        assert finding["evidence"]["receipt_revision"] == "a"

    events.append(events[-1] | {"revision": "b"})
    repaired = _run(capsys, "sentinel", "--run", _json(path, run))
    assert repaired["recommendation"] == "continue"
    assert repaired["findings"] == []


@pytest.mark.parametrize("stream", ["events", "verifications"])
def test_sentinel_requires_latest_checks_to_pass_without_required_check_list(
    tmp_path, capsys, stream
):
    kind = {"kind": "command"} if stream == "events" else {}
    failure = dict(kind, command="pytest", exit_code=1, revision="b")
    receipts = [failure, dict(kind, command="lint", exit_code=0, revision="b")]
    run = {"status": "completed", "revision": "b", stream: receipts}
    path = tmp_path / "run.json"
    mixed = _run(capsys, "sentinel", "--run", _json(path, run))
    assert mixed["recommendation"] == "escalate_owner"
    assert [
        (f["kind"], f["code"], f["evidence"]["command"]) for f in mixed["findings"]
    ] == [("verification_gap", "failed_check", "pytest")]
    receipts.append(failure | {"exit_code": 0})
    rerun = _run(capsys, "sentinel", "--run", _json(path, run))
    assert rerun["recommendation"] == "continue"
    assert rerun["findings"] == []


@pytest.mark.parametrize("stream", ["events", "verifications"])
@pytest.mark.parametrize("required_checks", [[], ["pytest"]])
def test_sentinel_only_a_current_rerun_of_the_same_case_clears_failure(
    tmp_path, capsys, stream, required_checks
):
    kind = {"kind": "command"} if stream == "events" else {}
    failure = dict(kind, command="pytest", case="empty", exit_code=1, revision="b")
    receipts = [failure, failure | {"case": "unicode", "exit_code": 0}]
    run = {
        "status": "completed",
        "revision": "b",
        "required_checks": required_checks,
        "required_edge_cases": [],
        stream: receipts,
    }
    path = tmp_path / "run.json"
    for other in ([], [failure | {"exit_code": 0, "revision": "a"}]):
        attempt = run | {stream: receipts + other}
        result = _run(capsys, "sentinel", "--run", _json(path, attempt))
        assert result["recommendation"] == "escalate_owner"
        (finding,) = result["findings"]
        assert (finding["kind"], finding["code"]) == (
            "verification_gap",
            "failed_edge_case",
        )
        assert finding["evidence"]["command"] == "pytest"
        assert finding["evidence"]["case"] == "empty"

    receipts.append(failure | {"exit_code": 0})
    repaired = _run(capsys, "sentinel", "--run", _json(path, run))
    assert repaired["recommendation"] == "continue"
    assert repaired["findings"] == []


def _ledger_row(goal: str, stage: str, head: str, gates: str = "pytest rc=0") -> str:
    note = (
        f"exit=0 code=ok head={head[:7]} scope={'1' * 12} pushed=yes"
        if stage == "commit"
        else "exit=0"
    )
    return f"2026-01-01T00:00:00Z\tcatalog\t{goal}\t{stage}\t{'0' * 40}\t{head}\t-\t{gates}\t-\t-\t-\t-\t{note}\n"


def test_sentinel_requires_ledger_head_to_match_run_even_with_passing_checks(
    tmp_path, capsys
):
    run = _json(
        tmp_path / "run.json",
        {
            "status": "completed",
            "revision": "b",
            "required_checks": ["pytest"],
            "verifications": [{"command": "pytest", "exit_code": 0, "revision": "b"}],
        },
    )
    ledger = tmp_path / "ledger.tsv"
    ledger.write_text(_ledger_row("0005", "done", "a"), encoding="utf-8")
    result = _run(capsys, "sentinel", "--run", run, "--ledger", ledger)
    assert result["recommendation"] == "escalate_owner"
    (finding,) = result["findings"]
    assert (finding["kind"], finding["code"]) == (
        "verification_gap",
        "revision_conflict",
    )
    assert finding["evidence"]["ledger_head"] == "a"
    assert finding["evidence"]["run"] == "b"


@pytest.mark.parametrize("receipt_revision", ["a", None])
def test_sentinel_keeps_ledger_head_after_an_unversioned_edit(
    tmp_path, capsys, receipt_revision
):
    ledger = tmp_path / "ledger.tsv"
    ledger.write_text(_ledger_row("0005", "done", "b", "-"), encoding="utf-8")
    receipt = {"kind": "command", "command": "pytest", "exit_code": 0}
    if receipt_revision is not None:
        receipt["revision"] = receipt_revision
    events = [{"kind": "edit"}, receipt]
    path = tmp_path / "run.json"
    args = ("sentinel", "--ledger", ledger, "--run")
    stale = _run(capsys, *args, _json(path, {"events": events}))
    assert stale["recommendation"] == "escalate_owner"
    (finding,) = stale["findings"]
    assert (finding["kind"], finding["code"]) == (
        "verification_gap",
        "stale_verification",
    )
    assert finding["evidence"]["revision"] == "b"
    assert finding["evidence"]["receipt_revision"] == receipt_revision

    events.append(receipt | {"revision": "b"})
    repaired = _run(capsys, *args, _json(path, {"events": events}))
    assert repaired["recommendation"] == "continue"
    assert repaired["findings"] == []


def test_sentinel_keeps_failed_ledger_gate_until_command_is_rerun(tmp_path, capsys):
    ledger = tmp_path / "ledger.tsv"
    rows = [
        _ledger_row("0005", "gates", "b", "lint rc=0;pytest rc=1"),
        _ledger_row("0005", "done", "b", "-"),
    ]
    ledger.write_text("".join(rows), encoding="utf-8")
    mixed = _run(capsys, "sentinel", "--ledger", ledger)
    assert mixed["recommendation"] == "escalate_owner"
    (failure,) = mixed["findings"]
    assert (failure["kind"], failure["code"]) == ("verification_gap", "failed_check")
    assert failure["evidence"]["command"] == "pytest"

    case_pass = dict(command="pytest", case="unicode", exit_code=0, revision="b")
    run = _json(tmp_path / "run.json", {"verifications": [case_pass]})
    mixed_cases = _run(capsys, "sentinel", "--ledger", ledger, "--run", run)
    assert mixed_cases["recommendation"] == "escalate_owner"
    assert mixed_cases["findings"] == [failure]

    rows.insert(1, _ledger_row("0005", "gates", "b", "pytest rc=0"))
    ledger.write_text("".join(rows), encoding="utf-8")
    rerun = _run(capsys, "sentinel", "--ledger", ledger)
    assert rerun["recommendation"] == "continue"
    assert rerun["findings"] == []


def test_sentinel_ledger_does_not_reuse_other_goal_or_other_revision_proof(
    tmp_path, capsys
):
    ledger = tmp_path / "ledger.tsv"
    header = "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\trounds_simplify\trounds_review\tfindings\tnext_action\tnote"

    current = "a" * 40
    rows = [
        _ledger_row("0006", "commit", current),
        _ledger_row("0005", "commit", "b" * 40),
        _ledger_row("0005", "implement", current),
        _ledger_row("0005", "commit", current).replace(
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
    ledger.write_text(header + "\n" + "".join(rows), encoding="utf-8")
    missing = _run(capsys, *args)
    assert missing["recommendation"] == "escalate_owner"
    assert "verification_gap" in {finding["kind"] for finding in missing["findings"]}
    with ledger.open("a", encoding="utf-8") as stream:
        stream.write(_ledger_row("0005", "commit", current))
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
