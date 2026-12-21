"""Offline mining CLI contracts and the mine-to-retro evidence handoff."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hoa_cli.cli import main
from hoa_cli.decisions import client
from hoa_cli.io import read_json, read_jsonl, write_jsonl

_AUDIT = Path(__file__).resolve().parents[2] / "skills/skill-authoring/hoa-retro/scripts/audit.py"


def _run(*args):
    return main(["mine", *map(str, args)])


def _scored(span, session, *, status="target_gap", taxonomy="config_ownership_drift", **fields):
    return {
        "id": span, "session_id": session, "runtime": "fixture-agent", "project": "fixture-project",
        "error_signature": "Overlay cannot load", **fields, "l1_taxonomy": taxonomy,
        "judgment": {"ok": True, "answers": {"novelty_status": {"choice": status}}},
    }


def test_digest_collapses_replayed_origins_and_groups_incidents_without_endpoint(tmp_path, monkeypatch):
    def offline(*args):
        pytest.fail("offline commands must not use the decision endpoint")

    monkeypatch.setattr(client, "_post", offline)
    source, output, outcomes = (tmp_path / name for name in ("l3-scored.jsonl", "signals.jsonl", "outcomes.jsonl"))
    breach = _scored("a", "s1", status="already_covered", rule_id="fixture:overlay")
    copy = {**breach, "id": "a-copy", "l1_taxonomy": " CONFIG_OWNERSHIP_DRIFT ",
            "error_signature": " Overlay CANNOT\tload "}
    other = {**breach, "id": "b", "session_id": "s2"}
    unclassified = _scored("c", "s2", taxonomy="novel_systemic_lesson", status="route_to_sibling_repo")
    unclassified["judgment"]["answers"]["novelty_status"]["probabilities"] = {
        "route_to_sibling_repo": 0.53, "false_alarm_or_local_detail": 0.47,
    }
    clean = _scored("d", "s3", status="false_alarm_or_local_detail")
    independent_failure = {**breach, "id": "a2", "error_signature": "Overlay cannot save"}
    rows = [breach, other, copy, unclassified, clean, independent_failure]
    write_jsonl(outcomes, [{
        "join_key": {"session_id": "s2", "project": "fixture-project"}, "outcome": "review_p1",
        "summary": "Integration evidence is missing.",
    }, {
        "join_key": {"session_id": "s1", "project": "other-project"}, "outcome": "ci_failed",
        "summary": "This outcome must not join.",
    }])

    def digest(source_rows):
        write_jsonl(source, source_rows)
        assert _run("digest", "--scored", source, "--outcomes", outcomes, "--output", output) == 0
        return read_jsonl(output)

    signals = digest(rows)
    assert len(signals) == 3
    repeated = next(row for row in signals if "repeat_friction" in row["kinds"])
    assert repeated["kinds"] == ["guard_breach", "repeat_friction"]
    assert repeated["recurrence_count"] == len(set(repeated["origin_fingerprints"])) == 2
    assert len(repeated["evidence"]) == 2
    assert repeated["guard_breach_rate"] == {"breaches": 3, "scored_sessions": 3, "per_100_scored_sessions": 100.0}
    diagnostic = next(row for row in signals if "ood" in row["kinds"])
    assert diagnostic["kinds"] == ["gray_zone", "negative_outcome", "novel_gap", "ood"]
    assert diagnostic["evidence"][0]["outcomes"] == [{
        "is_negative": True, "outcome": "review_p1", "summary": "Integration evidence is missing.",
    }]
    assert signals == digest(reversed(rows))
    rejected = next(row for row in signals if row["error_signature"] == "overlay cannot save")
    decisions = tmp_path / "decisions.jsonl"
    write_jsonl(decisions, [{"id": rejected["id"], "decision": "rejected", "reason": "Not a breach",
                            "date": "2026-01-01", "evidence_hash": rejected["evidence_hash"]}])
    assert _run("digest", "--scored", source, "--outcomes", outcomes, "--decisions", decisions, "--output", output) == 0
    active = next(row for row in read_jsonl(output) if "guard_breach" in row["kinds"])
    assert active["guard_breach_rate"]["breaches"] == 2


def test_digest_recovers_legacy_failure_identity_without_using_line_numbers_or_generic_pivots(tmp_path):
    scored, spans, output = (tmp_path / name for name in ("l3-scored.jsonl", "spans.jsonl", "signals.jsonl"))
    write_jsonl(scored, [_scored(span, f"omp:fixture-project:{session}", runtime="omp", error_signature=" ",
                                pivot_kinds=["settlement"], **fields)
                         for span, session, fields in (("a", "s1", {}), ("b", "s2", {}), ("c", "s3", {}), (
                             "child", "s1:worker", {"parent_session": "store/fixture-project/s1.jsonl"},
                         ))])
    write_jsonl(spans, [{"id": span, "text": text} for span, text in (
        ("a", "SPAN a\n[L3 USER] Edit the template instead.\n[L6 ASST] Understood."),
        ("b", "SPAN b\n[L8 USER] Edit the template instead.\n[L10 ASST] Understood."),
        ("child", "SPAN child\n[L12 USER] Edit the template instead.\n[L16 ASST] Understood."),
        ("c", "SPAN c\n[L11->15 TOOL_ERR Read] Overlay is read-only"),
    )])
    assert _run("digest", "--scored", scored, "--output", output) == 0
    assert len(read_jsonl(output)) == 4
    assert _run("digest", "--scored", scored, "--spans", spans, "--output", output) == 0
    signals = read_jsonl(output)
    assert sorted(signal["recurrence_count"] for signal in signals) == [1, 2]
    repeated = next(signal for signal in signals if "repeat_friction" in signal["kinds"])
    assert {row["span_id"] for row in repeated["evidence"]} == {"a", "b", "child"}


@pytest.mark.parametrize("decision", ["rejected", "done"])
def test_digest_suppresses_same_evidence_and_resurfaces_new_evidence(tmp_path, decision):
    source, output, ledger = (tmp_path / name for name in ("l3-scored.jsonl", "signals.jsonl", "decisions.jsonl"))
    outcomes = tmp_path / "outcomes.jsonl"
    original = _scored("a", " s1 ", span_evidence_hash="evidence-v1")
    unrelated = _scored("a", "s1", project="other-project", status="false_alarm_or_local_detail")
    refused = _scored("refused", "s2")
    refused["judgment"]["answers"]["coverage_grounding"] = {"type": "refusal", "value": None}
    write_jsonl(outcomes, [{"join_key": {"session_id": "s1", "project": "fixture-project"},
                           "outcome": "ci_failed", "summary": "The overlay failed integration."}])

    def digest(rows, *extra):
        write_jsonl(source, [*rows, unrelated, refused])
        assert _run("digest", "--scored", source, "--outcomes", outcomes, "--output", output, *extra) == 0
        return read_jsonl(output)

    signal, = digest([original])
    assert "negative_outcome" in signal["kinds"]
    record = {"id": signal["incident_id"], "decision": decision, "date": "2026-01-01",
              "reason": "Insufficient proof", "evidence_hash": signal["evidence_hash"]}
    write_jsonl(ledger, [record])
    assert digest([original], "--decisions", ledger) == []
    assert digest([original, {**original, "id": "copy"}], "--decisions", ledger) == []
    resurfaced = digest([{**original, "span_evidence_hash": "evidence-v2"}], "--decisions", ledger)
    assert len(resurfaced) == 1
    changed = resurfaced[0]
    assert changed["incident_id"] == signal["incident_id"]
    assert changed["evidence_hash"] != signal["evidence_hash"]
    assert changed["recurrence_count"] == 1
    write_jsonl(ledger, [{**record, "decision": "accepted", "date": "2026-01-02"}, record])
    assert digest([original], "--decisions", ledger) == [signal]


@pytest.mark.parametrize("mode", ["spans", "scored", "signals", "combined"])
def test_bridge_retro_resolves_real_citations_without_raw_history(tmp_path, mode):
    bundle = tmp_path / "retro" / "bundle.json"
    a = _scored("a", "s1", timestamp="2026-01-02T00:00:00Z", dur_min=4)
    b = _scored("b", "s2", timestamp="2026-01-03T00:00:00Z")
    scored, spans, signals = (tmp_path / name for name in ("l3-scored.jsonl", "spans.jsonl", "signals.jsonl"))
    write_jsonl(scored, [a, b])
    spans.write_text("\n" + "\n".join(json.dumps({
        **row, "text": "Failed to load an overlay.", "path": "not-a-source.jsonl", "l_start": 8, "l_end": 12,
    }) for row in ({**a, "id": "irrelevant"}, a, b)) + "\n", encoding="utf-8")
    assert _run("digest", "--scored", scored, "--output", signals) == 0
    flags = {"spans": spans, "scored": scored, "signals": signals}
    inputs = [part for name, path in flags.items() if name == mode or mode == "combined" for part in (f"--{name}", path)]
    assert _run("bridge-retro", *inputs, "--output", bundle) == 0
    built = read_json(bundle)
    records = {row["session_id"]: row for row in built["records"]}
    assert set(records) == {"s1", "s2"}
    assert built["coverage_manifest"]["time_window"] == {"from": "2026-01-02", "to": "2026-01-03"}
    assert built["coverage_manifest"]["sources"] == [{
        "agent": "fixture-agent", "path_probed": {"spans": "../spans.jsonl", "combined": "../spans.jsonl",
                                                  "scored": "../l3-scored.jsonl", "signals": "../signals.jsonl"}[mode],
        "status": "available", "record_count": 2, "note": "",
    }]
    expect_lines = {"spans": [2, 4], "combined": [3, 4], "scored": [1, 2], "signals": [1, 1]}[mode]
    assert [records[key]["locator"]["line"] for key in ("s1", "s2")] == expect_lines
    assert records["s1"]["dur_min"] == 4
    assert records["s2"]["dur_min"] is None
    citations = []
    for record in records.values():
        assert set(record["locator"]) == {"file", "line"}
        origin, loc = record["origin_fingerprint"], record["locator"]
        citations.append(f"bundle:{origin}#{loc['file']}?line={loc['line']}")
    findings = [{"id": "supported", "evidence": citations},
                {"id": "range", "evidence": [citations[0].split("?")[0] + "?l_start=8&l_end=12", citations[1]]}]
    (tmp_path / "find-habits.json").write_text(json.dumps({"findings": findings}), encoding="utf-8")
    run = subprocess.run([sys.executable, str(_AUDIT), "--bundle", str(bundle), "--run", str(tmp_path)],
                         capture_output=True, encoding="utf-8", check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    verdict, = read_json(tmp_path / "verify-citations.json")["verdicts"]
    assert (verdict["id"], verdict["verdict"]) == ("range", "refuted")
    assert "unresolvable" in verdict["rationale"]


@pytest.mark.parametrize("extra", [{"l_start": 3, "l_end": 5}, {"line": 3, "l_start": 3, "l_end": 5}])
def test_bridge_rejects_range_locators(tmp_path, capsys, extra):
    spans, bundle = (tmp_path / name for name in ("spans.jsonl", "bundle.json"))
    write_jsonl(spans, [{"id": "a", "locator": {"file": "source.jsonl", **extra}}])
    assert _run("bridge-retro", "--spans", spans, "--output", bundle) == 2
    assert "retro locator requires exactly" in capsys.readouterr().err
    assert not bundle.exists()


def test_mine_judge_retains_provider_usage_elapsed_and_local_cache_status(tmp_path, monkeypatch):
    source, scored, cache = (tmp_path / name for name in ("spans.jsonl", "l3-scored.jsonl", "decision-cache"))
    write_jsonl(source, [{"id": "s1@L8-12", "session_id": "s1", "text": "SPAN s1@L8-12\n[L8 TOOL_ERR] Overlay failed"}])
    requests = []

    def post(request, timeout):
        requests.append(request)
        return {"usage": {"input_tokens": 80, "output_tokens": 5, "cache_write_tokens": 10,
                          "input_tokens_details": {"cached_tokens": 20}},
                "answers": [{"choice": "target_gap"}, {"choice": "no_matching_rule"}, {"score": 2}]}

    monkeypatch.setattr(client, "_post", post)
    command = ("judge", "--stage", "l3-novelty", "--base-url", "http://127.0.0.1:1", "--model", "fixture",
               "--workers", "1", "--max-rps", "0", "--cache-dir", cache, "--cache-backend", "sqlite",
               "--input", source, "--output", scored)
    assert _run(*command, "--incident-evidence") == 0
    miss, = read_jsonl(scored)
    judgment = miss["judgment"]
    assert judgment["usage"] == {"input_tokens": 80, "output_tokens": 5, "cached_tokens": 20, "cache_write_tokens": 10}
    assert judgment["cached"] is False
    assert judgment["elapsed_ms"] >= 0
    assert "text" not in miss
    assert miss["error_signature"].startswith("sha256:") and len(miss["span_evidence_hash"]) == 64
    assert _run(*command) == 0
    hit, = read_jsonl(scored)
    assert hit["judgment"] == {**judgment, "cached": True}
    assert "error_signature" not in hit and "span_evidence_hash" not in hit
    assert len(requests) == 1
