"""Offline mining CLI contracts and the mine-to-retro evidence handoff."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hoa_cli.cli import main
from hoa_cli.decisions import client
from hoa_cli.io import read_json, read_jsonl, write_jsonl
from hoa_cli.rubrics import bridge

_AUDIT = Path(__file__).resolve().parents[2] / "skills/skill-authoring/hoa-retro/scripts/audit.py"


def _run(*args):
    return main(["mine", *map(str, args)])


def _scored(span, session, *, status="target_gap", taxonomy="config_ownership_drift", **fields):
    return {
        "id": span, "session_id": session, "runtime": "fixture-agent", "project": "fixture-project",
        "error_signature": "Overlay cannot load", **fields, "l1_taxonomy": taxonomy,
        "judgment": {"ok": True, "answers": {"novelty_status": {"type": "choice", "value": status}}},
    }


@pytest.mark.parametrize("flag", ["scored", "spans", "decisions", "outcomes"])
def test_digest_rejects_hardlinked_inputs(tmp_path, capsys, flag):
    scored, output = (tmp_path / name for name in ("scored.jsonl", "signals.jsonl"))
    write_jsonl(scored, [_scored("a", "s1")])
    source = scored if flag == "scored" else tmp_path / f"{flag}.jsonl"
    if source != scored:
        source.touch()
    before = source.read_bytes()
    output.hardlink_to(source)
    optional = () if flag == "scored" else (f"--{flag}", source)

    assert _run("digest", "--scored", scored, *optional, "--output", output) == 2
    assert "--output must not overwrite an input" in capsys.readouterr().err
    assert source.samefile(output)
    assert source.read_bytes() == before


def test_digest_keeps_previous_output_if_atomic_replace_fails(tmp_path, monkeypatch, capsys):
    scored, output = (tmp_path / name for name in ("scored.jsonl", "signals.jsonl"))
    write_jsonl(scored, [_scored("a", "s1")])
    write_jsonl(output, [{"id": "prior"}])
    before = output.read_bytes()

    def fail_replace(source, target):
        raise OSError("fixture replacement failure")

    with monkeypatch.context() as patch:
        patch.setattr("hoa_cli.io.os.replace", fail_replace)
        assert _run("digest", "--scored", scored, "--output", output) == 2
    assert "fixture replacement failure" in capsys.readouterr().err
    assert output.read_bytes() == before


def test_digest_collapses_replayed_origins_and_groups_incidents_without_endpoint(tmp_path, monkeypatch):
    def offline(*args):
        pytest.fail("offline commands must not use the decision endpoint")

    monkeypatch.setattr(client, "post_json", offline)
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


def test_digest_excludes_failed_and_refused_judgments_from_rates_and_signals(tmp_path):
    scored, outcomes, signals = (tmp_path / name for name in ("scored.jsonl", "outcomes.jsonl", "signals.jsonl"))
    breach = _scored("breach", "s1", status="already_covered", rule_id="fixture:overlay")
    routine = _scored("clean", "s2", status="false_alarm_or_local_detail")
    failed = _scored("failed", "s3", taxonomy="novel_systemic_lesson",
                     external_outcomes=[{"is_negative": True, "summary": "Failed check"}])
    failed["judgment"] = {"ok": False, "error": "request_failed"}
    refused = _scored("refused", "s4", taxonomy="novel_systemic_lesson")
    refused["judgment"]["answers"]["coverage_grounding"] = {"type": "refusal", "value": None}
    later_failure = {**failed, "id": "later", "session_id": "s1", "l_end": 100}
    write_jsonl(scored, [breach, routine, failed, refused, later_failure])
    write_jsonl(outcomes, [{"join_key": {"session_id": "s1"}, "outcome": "ci_failed", "summary": "Check failed"}])

    assert _run("digest", "--scored", scored, "--outcomes", outcomes, "--output", signals) == 0
    signal, = read_jsonl(signals)
    assert signal["guard_breach_rate"] == {"breaches": 1, "scored_sessions": 2, "per_100_scored_sessions": 50.0}
    assert signal["kinds"] == ["guard_breach", "negative_outcome"]
    assert [item["span_id"] for item in signal["evidence"]] == ["breach"]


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
    assert {row["span_id"] for row in repeated["evidence"]} == {"a", "b"}


@pytest.mark.parametrize(("runtime", "projects", "child_parent", "nested_parent"), [
    ("agy", ("fixture-project",) * 3, "root", "agy:fixture-project:child"),
    ("agy", ("repos-demo", "store-01", "store-02"), "root", "agy:store-01:child"),
    ("agy", ("repos-demo", "store-01", "store-02"), "agy:repos-demo:root", "child"),
    ("omp", ("fixture-project",) * 3, "store\\fixture-project\\root.jsonl", "store/fixture-project/child.jsonl"),
    ("codex", ("fixture-project",) * 3, "root", "child"),
])
def test_digest_and_bridge_canonicalize_multilevel_session_origins(tmp_path, runtime, projects, child_parent, nested_parent):
    scored, signals, spans, bundle = (tmp_path / name for name in ("scored.jsonl", "signals.jsonl", "spans.jsonl", "retro.json"))
    root_project, child_project, nested_project = projects
    shared = {"runtime": runtime, "target": "fixture-target"}
    root = _scored("root-span", f"{runtime}:{root_project}:root", project=root_project, span_evidence_hash="root-evidence",
                   origin_fingerprint="root-origin", **shared)
    child = _scored("child-span", f"{runtime}:{child_project}:child", project=child_project, parent_session=child_parent,
                    span_evidence_hash="child-evidence", **shared)
    nested = _scored("nested-span", f"{runtime}:{nested_project}:nested", project=nested_project,
                     parent_session=nested_parent, span_evidence_hash="nested-evidence", **shared)
    write_jsonl(spans, [{**row, "text": row["id"]} for row in (nested, child, root)])
    for rows, extra in (([nested, child, root], ()), ([nested, root], ("--spans", spans))):
        write_jsonl(scored, rows)
        assert _run("digest", "--scored", scored, *extra, "--output", signals) == 0
        signal, = read_jsonl(signals)
        origin, = signal["origin_fingerprints"]
        assert origin == "root-origin"
        assert signal["recurrence_count"] == 1
        assert {item["span_id"]: item["origin_fingerprint"] for item in signal["evidence"]} == {
            row["id"]: origin for row in rows
        }
    for extra in ((), ("--signals", signals)):
        assert _run("bridge-retro", "--spans", spans, *extra, "--output", bundle) == 0
        record, = read_json(bundle)["records"]
        assert record["origin_fingerprint"] == origin
        assert record["text_or_summary"] == "nested-span"


def test_digest_requires_qualified_ambiguous_agy_parent(tmp_path, capsys):
    scored, output = (tmp_path / name for name in ("scored.jsonl", "signals.jsonl"))
    shared = {"runtime": "agy", "target": "fixture-target"}
    roots = [_scored(project, f"agy:{project}:root", project=project, origin_fingerprint=project,
                     span_evidence_hash=project, **shared) for project in ("repos-demo", "store-01")]
    child = _scored("child", "agy:store-01:child", project="store-01", parent_session="root",
                    span_evidence_hash="child-evidence", **shared)
    write_jsonl(scored, [child, *roots])
    assert _run("digest", "--scored", scored, "--output", output) == 2
    assert "ambiguous parent_session 'root' for agy:store-01:child" in capsys.readouterr().err

    qualified = {**child, "parent_session": "agy:repos-demo:root"}
    write_jsonl(scored, [qualified, *roots])
    assert _run("digest", "--scored", scored, "--output", output) == 0
    signal, = read_jsonl(output)
    assert {row["span_id"]: row["origin_fingerprint"] for row in signal["evidence"]} == {
        "child": "repos-demo", "repos-demo": "repos-demo", "store-01": "store-01",
    }

    write_jsonl(scored, [qualified, roots[1]])
    assert _run("digest", "--scored", scored, "--output", output) == 0
    signal, = read_jsonl(output)
    assert signal["recurrence_count"] == 2


def test_digest_ignores_line_number_edits_for_feedback_and_outcomes_for_incident_identity(tmp_path):
    scored, output, ledger = (tmp_path / name for name in ("scored.jsonl", "signals.jsonl", "decisions.jsonl"))

    def digest(text, *flags):
        write_jsonl(scored, [_scored("a", "s1", text=text, error_signature="")])
        assert _run("digest", "--scored", scored, "--output", output, *flags) == 0
        return read_jsonl(output)

    original, = digest("SPAN before\n[L4 USER] Fix the overlay.\n[L5->8 ASST] Fixed it.")
    write_jsonl(ledger, [{"id": original["id"], "decision": "done", "date": "2026-01-01", "reason": "Fixed",
                          "evidence_hash": original["evidence_hash"]}])
    renumbered = "SPAN after\n[L81 USER] Fix the overlay.\n[L82-L85 ASST] Fixed it."
    assert digest(renumbered, "--decisions", ledger) == []
    changed, = digest(renumbered + "\n[EXTERNAL_OUTCOME]\n[L99 TOOL_ERR] CI failed.\n[/EXTERNAL_OUTCOME]",
                      "--decisions", ledger)
    assert changed["incident_id"] == original["incident_id"]
    assert changed["evidence_hash"] != original["evidence_hash"]


def test_digest_ignores_clean_fold_line_shifts_but_retains_call_count(tmp_path):
    scored, output = (tmp_path / name for name in ("scored.jsonl", "signals.jsonl"))

    def digest(start, end, calls):
        text = f"SPAN s1@L{start}-{end}\n[L{start}-L{end}: {calls} clean tool calls]"
        write_jsonl(scored, [_scored("a", "s1", text=text, error_signature="")])
        assert _run("digest", "--scored", scored, "--output", output) == 0
        signal, = read_jsonl(output)
        return signal["incident_id"], signal["evidence_hash"]

    original = digest(3, 8, 4)
    assert digest(23, 28, 4) == original
    assert digest(23, 28, 5)[1] != original[1]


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


@pytest.mark.parametrize("enrichment", ["spans", "scored", "both"])
def test_bridge_only_enriches_unsuppressed_evidence(tmp_path, enrichment):
    scored, spans, signals, ledger, bundle = (
        tmp_path / name for name in ("scored.jsonl", "spans.jsonl", "signals.jsonl", "decisions.jsonl", "retro.json")
    )
    a = _scored("a", "s1", span_evidence_hash="before")
    b = _scored("b", "s1", error_signature="Overlay cannot save")
    c = _scored("c", "s2", error_signature="Overlay cannot validate")
    # A same-ID span from another session must not be accepted as enrichment.
    foreign = {**b, "session_id": "unrelated"}
    rows = [a, foreign, b, c]
    write_jsonl(spans, [{**row, "text": row["error_signature"]} for row in rows])
    write_jsonl(scored, [a, b, c])
    assert _run("digest", "--scored", scored, "--output", signals) == 0
    decisions = {row["error_signature"]: {"id": row["id"], "decision": "rejected", "date": "2026-01-01",
                                          "reason": "Reviewed", "evidence_hash": row["evidence_hash"]}
                 for row in read_jsonl(signals)}
    flags = [part for name, path in (("spans", spans), ("scored", scored)) if enrichment in (name, "both")
             for part in (f"--{name}", path)]

    def build():
        assert _run("digest", "--scored", scored, "--decisions", ledger, "--output", signals) == 0
        assert _run("bridge-retro", "--signals", signals, *flags, "--output", bundle) == 0
        return read_json(bundle)["records"]

    write_jsonl(ledger, [decisions[row["error_signature"].casefold()] for row in (a, c)])
    kept, = build()
    source, line = ("scored.jsonl", 2) if enrichment == "scored" else ("spans.jsonl", 3)
    assert kept["locator"] == {"file": source, "line": line}
    assert kept["session_id"] == "s1"

    write_jsonl(ledger, decisions.values())
    assert build() == []
    assert read_jsonl(signals) == []
    write_jsonl(scored, [{**a, "span_evidence_hash": "after"}, b, c])
    resurfaced, = build()
    assert resurfaced["locator"] == {"file": source, "line": 1}
    signal, = read_jsonl(signals)
    previous = decisions[a["error_signature"].casefold()]
    assert signal["id"] == previous["id"] and signal["evidence_hash"] != previous["evidence_hash"]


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


@pytest.mark.parametrize("extra_bytes", [0, 1])
def test_bridge_source_line_limit_is_measured_in_utf8_bytes(tmp_path, capsys, extra_bytes):
    spans, bundle = (tmp_path / name for name in ("spans.jsonl", "bundle.json"))
    prefix, suffix = b'{"id":"a","text":"Evidence","padding":"', b'"}\r\n'
    # audit.py reads in universal-newline mode, so CRLF counts as one byte toward the line limit.
    padding = bridge.MAX_LINE_BYTES + extra_bytes - len(prefix) - len(suffix) + 1
    spans.write_bytes(prefix + "é".encode() * (padding // 2) + b"x" * (padding % 2) + suffix)

    assert _run("bridge-retro", "--spans", spans, "--output", bundle) == (2 if extra_bytes else 0)
    if extra_bytes:
        assert "source line exceeds maximum size" in capsys.readouterr().err
        assert not bundle.exists()
    else:
        record, = read_json(bundle)["records"]
        assert record["locator"] == {"file": "spans.jsonl", "line": 1}


def test_bridge_rejects_oversized_source_before_publishing(tmp_path, capsys):
    spans, bundle = (tmp_path / name for name in ("spans.jsonl", "bundle.json"))
    with spans.open("wb") as source:
        source.truncate(bridge.MAX_FILE_BYTES + 1)
    bundle.write_bytes(b"previous bundle")

    assert _run("bridge-retro", "--spans", spans, "--output", bundle) == 2
    assert f"{spans}: source exceeds maximum file size" in capsys.readouterr().err
    assert bundle.read_bytes() == b"previous bundle"


@pytest.mark.parametrize("invalid", [b"not json\n", b"[]\n", b"\xff\n"])
def test_bridge_rejects_unparseable_source_before_publishing(tmp_path, invalid):
    spans, bundle = (tmp_path / name for name in ("spans.jsonl", "bundle.json"))
    spans.write_bytes(b'{"id":"a","text":"Evidence"}\n' + invalid)
    assert _run("bridge-retro", "--spans", spans, "--output", bundle) == 2
    assert not bundle.exists()


def test_bridge_bundle_size_limit_is_inclusive_and_preserves_existing_output(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle.json"
    value = {"coverage_manifest": {}, "records": [{"text_or_summary": "é"}]}
    expected = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    monkeypatch.setattr(bridge, "MAX_FILE_BYTES", len(expected))
    bridge.write_retrieval_bundle(bundle, value)
    assert bundle.read_bytes() == expected

    monkeypatch.setattr(bridge, "MAX_FILE_BYTES", len(expected) - 1)
    with pytest.raises(ValueError, match="bundle exceeds maximum file size"):
        bridge.write_retrieval_bundle(bundle, value)
    assert bundle.read_bytes() == expected


def test_mine_judge_retains_provider_usage_elapsed_and_local_cache_status(tmp_path, monkeypatch):
    source, scored, cache = (tmp_path / name for name in ("spans.jsonl", "l3-scored.jsonl", "decision-cache"))
    write_jsonl(source, [{"id": "s1@L8-12", "session_id": "s1", "text": "SPAN s1@L8-12\n[L8 TOOL_ERR] Overlay failed"}])
    requests = []

    def post(request, timeout):
        requests.append(request)
        return {"usage": {"input_tokens": 80, "output_tokens": 5, "cache_write_tokens": 10,
                          "input_tokens_details": {"cached_tokens": 20}},
                "answers": [{"choice": "target_gap"}, {"choice": "no_matching_rule"}, {"score": 2}]}

    monkeypatch.setattr(client, "post_json", post)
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


def test_mine_judge_writes_value_answers_that_offline_commands_read(tmp_path, monkeypatch, capsys):
    source, scored, signals = (tmp_path / name for name in ("spans.jsonl", "l3-scored.jsonl", "signals.jsonl"))
    write_jsonl(source, [{"id": "s1@L8-12", "session_id": "s1", "text": "SPAN s1@L8-12\n[L8 TOOL_ERR] Overlay failed"}])

    def post(request, timeout):
        return {"answers": [{"choice": "target_gap"}, {"choice": "no_matching_rule"}, {"score": 2}]}

    monkeypatch.setattr(client, "post_json", post)
    assert _run("judge", "--stage", "l3-novelty", "--base-url", "http://127.0.0.1:1", "--model", "fixture",
                "--workers", "1", "--max-rps", "0", "--input", source, "--output", scored) == 0
    answers = read_jsonl(scored)[0]["judgment"]["answers"]
    assert {name: answer["value"] for name, answer in answers.items()} == {
        "novelty_status": "target_gap", "coverage_grounding": "no_matching_rule", "actionability": 2.0}
    assert not any(key in answer for answer in answers.values() for key in ("choice", "score"))
    capsys.readouterr()
    assert _run("digest", "--scored", scored, "--output", signals) == 0
    assert [row["kinds"] for row in read_jsonl(signals)] == [["novel_gap"]]


@pytest.mark.parametrize("command", ["digest", "select-survivors", "residuals", "disagreements", "contrast",
                                     "filter-spans", "bridge-retro"])
def test_offline_mine_commands_reject_legacy_answer_keys_with_path_and_line(tmp_path, capsys, command):
    current = _scored("a", "s1")
    current["judgment"]["answers"].update(
        coverage_grounding={"type": "choice", "value": "no_matching_rule"},
        actionability={"type": "score", "value": 2},
    )
    legacy = _scored("b", "s2")
    legacy["judgment"]["answers"]["novelty_status"] = {"type": "choice", "choice": "target_gap"}
    scored, spans, output = tmp_path / "scored.jsonl", tmp_path / "spans.jsonl", tmp_path / "out.json"
    write_jsonl(scored, [current, legacy])
    write_jsonl(spans, [{"id": row["id"], "session_id": row["session_id"], "text": "SPAN"} for row in (current, legacy)])
    stage = ("--stage", "l3-novelty")
    flags = {
        "digest": ("--scored", scored),
        "select-survivors": (*stage, "--scored", scored, "--spans", spans),
        "residuals": (*stage, "--scored", scored, "--spans", spans),
        "disagreements": ("--left", scored, "--right", scored, "--choice", "novelty_status",
                          "--routine-label", "false_alarm_or_local_detail"),
        "contrast": ("--focal", scored, "--control", scored, "--field", "novelty_status"),
        "filter-spans": (*stage, "--l0", scored, "--spans", spans),
        "bridge-retro": ("--scored", scored),
    }[command]
    assert _run(command, *flags, "--output", output) == 2
    err = capsys.readouterr().err
    assert f"{scored}:2: answer 'novelty_status' has no 'value'; found legacy key 'choice'" in err
    assert not output.exists()
