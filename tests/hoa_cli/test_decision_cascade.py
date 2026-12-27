import hashlib
import json
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Barrier, Thread
from urllib.error import HTTPError

import pytest

from hoa_cli.cli import main
from hoa_cli.decisions import ReplayDecisionJudge, client
from hoa_cli.decisions.cascade import run_cascade
from hoa_cli.decisions.packs import load_pack, pack_fixtures
from hoa_cli.io import read_jsonl, write_jsonl


@pytest.fixture
def runtime_pack():
    return load_pack("runtime-triage")


@pytest.fixture
def live_cascade(runtime_pack, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_API_KEY", "fixture-key")

    def run(rows, mode, *, base_url=None):
        path = tmp_path / "inputs.jsonl"
        write_jsonl(path, rows)
        assert (
            main(
                [
                    "decide",
                    "cascade",
                    runtime_pack["pack_id"],
                    "--mode",
                    mode,
                    "--seed",
                    "42",
                    "--input-jsonl",
                    str(path),
                    "--api",
                    "decisions",
                    "--max-rps",
                    "0",
                    "--tier1-base-url",
                    base_url or "https://fast.example.org",
                    "--tier1-model",
                    "fixture-fast",
                    "--tier2-base-url",
                    base_url or "https://slow.example.org",
                    "--tier2-model",
                    "fixture-slow",
                ]
            )
            == 0
        )
        return json.loads(capsys.readouterr().out)

    return run


def _record(pack, ident, *, positive=True):
    fixture = (
        pack["positive_fixtures"][0] if positive else pack["hard_negative_fixtures"][0]
    )
    row = deepcopy(fixture)
    row["id"] = ident
    row["tier1"] = deepcopy(row["tier2"])
    return row


def _make_uncertain(pack, prediction):
    answer = prediction["answers"][pack["routing_question"]]
    answer.update(probability=0.51, value=True)


def test_adaptive_routes_ood_uncertainty_and_audited_disagreement_to_abstain(
    runtime_pack,
):
    pack = runtime_pack
    clear = _record(pack, "clear")
    rare = _record(pack, "rare")
    rare["rare_class"] = True
    low = _record(pack, "low-confidence")
    _make_uncertain(pack, low["tier1"])
    _make_uncertain(pack, low["tier2"])
    ood = {**_record(pack, "ood"), "ood": True}
    predicted_ood = _record(pack, "predicted-ood")
    predicted_ood["tier1"]["ood"] = True
    conflict = _record(pack, "negative-conflict", positive=False)
    conflict["tier2"] = deepcopy(clear["tier2"])
    uncertain_audit = _record(pack, "uncertain-audit", positive=False)
    _make_uncertain(pack, uncertain_audit["tier2"])
    refused = _record(pack, "refused")
    refused["tier1"]["answers"][pack["routing_question"]] = {
        "type": "refusal",
        "value": None,
    }
    seen = []

    def second(questions, record):
        seen.append(record["id"])
        return record["tier2"]

    report = run_cascade(
        pack,
        [clear, rare, low, ood, predicted_ood, conflict, uncertain_audit, refused],
        seed=7,
        negative_sample_rate=1,
        tier2=ReplayDecisionJudge(second),
    )
    routes = {row["id"]: row["route"] for row in report["rows"]}
    assert routes == {
        "clear": "auto_admit",
        "rare": "auto_admit",
        "refused": "auto_admit",
        "low-confidence": "abstain",
        "ood": "abstain",
        "predicted-ood": "abstain",
        "negative-conflict": "abstain",
        "uncertain-audit": "abstain",
    }
    assert set(report["abstain_queue"]) == {
        "low-confidence",
        "ood",
        "predicted-ood",
        "negative-conflict",
        "uncertain-audit",
    }
    assert set(seen) == set(routes) - {"clear"}
    assert report["negative_audit"]["sampled_contradiction_rate"] == 1.0


@pytest.mark.parametrize(
    ("seed", "rate", "invalid"), [(5, 0, "rate"), (None, 0.05, "seed")]
)
def test_negative_sampling_refuses_zero_rate_and_missing_seed(
    runtime_pack, seed, rate, invalid
):
    with pytest.raises(ValueError, match=invalid):
        run_cascade(
            runtime_pack,
            pack_fixtures(runtime_pack),
            seed=seed,
            negative_sample_rate=rate,
        )


def test_negative_audit_seed_is_reproducible_and_stratified(runtime_pack):
    rows = [
        {**_record(runtime_pack, f"{kind}-{i}", positive=False), "stratum": kind}
        for kind in ("timeout", "setup")
        for i in range(5)
    ]
    evaluated = []

    def audit(questions, record):
        evaluated.append(record["id"])
        return record["tier2"]

    def selected(records, seed):
        return run_cascade(
            runtime_pack,
            records,
            seed=seed,
            negative_sample_rate=0.4,
            tier2=ReplayDecisionJudge(audit),
        )["negative_audit"]["selected_ids"]

    first = selected(rows, 42)
    assert set(evaluated) == set(first)
    assert first == selected(list(reversed(rows)), 42)
    assert sum(i.startswith("timeout-") for i in first) == 2
    assert sum(i.startswith("setup-") for i in first) == 2
    assert any(selected(rows, seed) != first for seed in range(43, 47))


def test_shadow_scores_both_tiers_on_matched_items_concurrently(runtime_pack):
    pack = runtime_pack
    positive = _record(pack, "match-positive")
    negative = _record(pack, "match-negative", positive=False)
    conflict = _record(pack, "conflict", positive=False)
    conflict["tier1"] = deepcopy(positive["tier1"])
    rows = [positive, negative, conflict]
    barriers = {row["id"]: Barrier(2, timeout=2) for row in rows}
    for row in rows:
        row["tier1"].update(
            usage={"input_tokens": 100, "output_tokens": 10}, elapsed_ms=10
        )
        row["tier2"].update(
            usage={"input_tokens": 200, "output_tokens": 20}, elapsed_ms=30
        )

    def score(tier):
        def evaluate(questions, record):
            barriers[record["id"]].wait()
            return record[tier]

        return ReplayDecisionJudge(evaluate)

    report = run_cascade(
        pack,
        rows,
        mode="shadow",
        seed=42,
        negative_sample_rate=1,
        tier1=score("tier1"),
        tier2=score("tier2"),
        prices={
            "tier1": {"input_usd_per_million": 1, "output_usd_per_million": 2},
            "tier2": {"input_usd_per_million": 5, "output_usd_per_million": 10},
        },
    )
    shadow = report["shadow"]
    metrics = shadow["metrics"]
    assert metrics["tier1_only"]["precision"] == 0.5
    assert metrics["tier2_only"]["precision"] == 1.0
    assert metrics["tier2_only"]["recall"] == metrics["tier1_only"]["recall"] == 1.0
    assert shadow["agreement_rate"] == pytest.approx(2 / 3)
    assert shadow["buckets"]["positive_negative"] == 1
    assert shadow["latency"]["adaptive_minus_full_dual_pass_ms"] == -10
    assert report["cost"]["full_dual_pass"]["usd"] == pytest.approx(0.00396)
    assert report["cost"]["adaptive"]["usd"] == pytest.approx(0.00156)
    assert report["cost"]["usd_saved_vs_full_dual_pass"] == pytest.approx(0.0024)
    assert report["cost"]["tokens_saved_vs_full_dual_pass"] == 440
    assert "conflict" in report["abstain_queue"]


@pytest.mark.parametrize(
    ("positive_first", "bucket"),
    [(True, "positive_negative"), (False, "negative_positive")],
)
def test_shadow_input_ood_vetoes_routes_without_masking_tier_disagreement(
    runtime_pack, positive_first, bucket
):
    row = _record(runtime_pack, "input-ood", positive=positive_first)
    row["ood"] = True
    row["tier2"] = _record(runtime_pack, "opposite", positive=not positive_first)[
        "tier2"
    ]
    report = run_cascade(
        runtime_pack, [row], mode="shadow", seed=42, negative_sample_rate=1
    )
    shadow = report["shadow"]
    assert shadow["buckets"][bucket] == 1
    assert shadow["buckets"]["abstain_abstain"] == 0
    assert shadow["agreement_rate"] == 0.0
    assert report["negative_audit"]["eligible_count"] == 0
    result = report["rows"][0]
    assert result["route"] == result["adaptive_route"] == "abstain"
    assert (
        result["reason"] == result["adaptive_reason"] == result["tier2_reason"] == "ood"
    )


def test_shadow_compares_real_abstentions_but_excludes_invalid_and_unobserved_pairs(
    runtime_pack,
):
    pack = runtime_pack
    rows = {
        name: _record(pack, name)
        for name in ("abstain", "ood", "missing", "invalid", "no-probs", "non-dict")
    }
    for name, row in rows.items():
        comparable = name in {"abstain", "ood"}
        row["tier1"]["elapsed_ms"] = 10 if comparable else 1000
        row["tier2"]["elapsed_ms"] = 30 if comparable else 1000
    routing = pack["routing_question"]
    _make_uncertain(pack, rows["abstain"]["tier1"])
    rows["abstain"]["tier2"]["answers"][routing] = {"type": "refusal", "value": None}
    rows["ood"]["tier1"]["ood"] = True
    for name in ("missing", "invalid"):
        del rows[name]["tier2"]

    def score(questions, record):
        if record["id"] == "non-dict":
            return "malformed"
        answer = deepcopy(record["tier1"])
        if record["id"] == "invalid":
            answer["answers"][routing]["value"] = "malformed"
        elif record["id"] == "no-probs":
            del answer["answers"][routing]["probability"]
        return answer

    report = run_cascade(
        pack,
        list(rows.values()),
        mode="shadow",
        seed=42,
        tier1=ReplayDecisionJudge(score),
    )
    shadow = report["shadow"]
    assert shadow["status"] == "comparable"
    assert shadow["matched_count"] == shadow["comparable_pair_count"] == 2
    assert shadow["unobserved_count"] == 2
    assert (
        shadow["invalid_count"] == 3
    )  # The invalid + missing pair belongs to both counts.
    assert shadow["scoring_error_count"] == 0
    assert shadow["agreement_rate"] == 0.5
    assert (
        shadow["buckets"]["abstain_abstain"]
        == shadow["buckets"]["abstain_positive"]
        == 1
    )
    assert shadow["metrics"]["tier2_only"]["labeled_count"] == 2
    assert shadow["metrics"]["tier2_only"]["recall"] == 0.5
    assert shadow["latency"]["matched_count"] == 2
    assert shadow["latency"]["full_serial_ms"] == 40
    assert report["cost"]["execution"]["calls"] == 12
    results = {row["id"]: row for row in report["rows"]}
    assert results["missing"]["tier2"]["source"] == "unobserved"
    assert results["non-dict"]["tier1"]["reason"] == "invalid_prediction"
    assert results["non-dict"]["tier1"]["source"] == "replay"
    assert results["no-probs"]["tier1"]["reason"] == "missing_probabilities"


def test_shadow_dual_http_failure_is_not_comparable(
    runtime_pack, live_cascade, monkeypatch
):
    def fail(request, *, timeout):
        raise HTTPError(request.full_url, 403, "Forbidden", {}, BytesIO(b"{}"))

    monkeypatch.setattr(client, "urlopen", fail)
    report = live_cascade([_record(runtime_pack, "both-fail")], "shadow")
    shadow = report["shadow"]
    assert shadow["status"] == "non_comparable"
    assert shadow["scoring_error_count"] == 1
    assert shadow["unobserved_count"] == shadow["invalid_count"] == 0
    assert (
        shadow["matched_count"]
        == shadow["comparable_pair_count"]
        == shadow["buckets"]["abstain_abstain"]
        == 0
    )
    assert shadow["agreement_rate"] is None
    assert shadow["metrics"]["tier1_only"]["labeled_count"] == 0
    assert (
        shadow["latency"]["matched_count"]
        == shadow["latency"]["observed_wall_count"]
        == 0
    )
    assert shadow["latency"]["observed_full_dual_pass_wall_ms"] is None
    assert report["cost"]["actual"]["calls"] == 2
    row = report["rows"][0]
    assert row["tier1"]["reason"] == row["tier2"]["reason"] == "scoring_error"


def test_live_cascade_preserves_wire_advisory_fields(
    runtime_pack, live_cascade, monkeypatch
):
    pack = runtime_pack
    fixtures = [
        {**_record(pack, name), "state": {"scenario": name}}
        for name in (
            "ood",
            "ood-refusal",
            "rare",
            "rare-conflict",
            "suggestion",
            "invalid",
            "omitted",
        )
    ]
    canonical = fixtures[0]["tier2"]
    suggestion = canonical["suggestion"]
    invalid_suggestion = {"action": "merge", "text": "Finalize the change."}
    positive = canonical["answers"]
    negative = pack["hard_negative_fixtures"][0]["tier2"]["answers"]

    def send(request, *, timeout):
        body = json.loads(request.data)
        name = json.loads(body["input"])["scenario"]
        fast = body["model"] == "fixture-fast"
        canonical_answers = (
            negative if name == "rare-conflict" and not fast else positive
        )
        answers = []
        for question in body["questions"]:
            key, kind = question["name"], question["type"]
            if fast and name == "ood-refusal" and key == pack["routing_question"]:
                answers.append({"name": key, "type": "refusal"})
                continue
            canonical_answer = canonical_answers[key]
            answer = {"name": key, "type": kind}
            if kind == "predicate":
                answer["probability"] = canonical_answer["probability"]
            else:
                value_key = "value" if kind == "choice" else "label"
                answer["choice" if kind == "choice" else "score"] = canonical_answer[
                    "value"
                ]
                answer["confidence"] = canonical_answer["confidence"]
                answer["probabilities"] = [
                    {value_key: label, "probability": probability}
                    for label, probability in canonical_answer["probabilities"].items()
                ]
            answers.append(answer)
        payload = {"answers": answers}
        if fast and name in {"ood", "ood-refusal"}:
            payload["ood"] = True
        if fast and name in {"rare", "rare-conflict"}:
            payload["metadata"] = {"rare_class": True}
        if fast and name == "suggestion":
            answers[0]["suggestion"] = suggestion
        if name == "invalid":
            payload["raw"] = {"suggestion": invalid_suggestion}
        return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(client, "urlopen", send)
    report = live_cascade(fixtures, "adaptive")
    rows = {row["id"]: row for row in report["rows"]}
    for name in ("ood", "ood-refusal"):
        assert rows[name]["route"] == "abstain"
        assert rows[name]["reason"] == "ood"
        assert rows[name]["tier1"]["advisory_capabilities"]["ood"] == "reported"
        assert rows[name]["tier2"]["label"] is True
    assert rows["rare"]["tier2_reason"] == "rare_class"
    assert rows["rare"]["tier2"]["label"] is True
    assert rows["rare"]["tier1"]["advisory_capabilities"]["rare_class"] == "reported"
    assert rows["rare-conflict"]["reason"] == "decisive_conflict"
    assert rows["suggestion"]["tier1"]["suggestion"] == suggestion
    assert (
        rows["suggestion"]["tier1"]["advisory_capabilities"]["suggestion"] == "reported"
    )
    assert rows["invalid"]["reason"] == "invalid_prediction"
    assert rows["invalid"]["tier1"]["suggestion"] is None
    assert rows["omitted"]["tier1"]["advisory_capabilities"] == dict.fromkeys(
        ("ood", "rare_class", "suggestion"), "not_reported"
    )


def test_http_ood_refusal_vetoes_positive_tier2(runtime_pack, live_cascade):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if request["model"] == "fixture-fast":
                status, payload = 400, {"ood": True, "error": {"code": "safety"}}
            else:
                status = 200
                payload = {
                    "answers": [
                        {"name": "investigate_now", "probability": 0.99},
                        {
                            "name": "evidence_kind",
                            "choice": "blocked_progress",
                            "probabilities": [
                                {"value": option, "probability": probability}
                                for option, probability in (
                                    ("blocked_progress", 1),
                                    ("contradicted_completion", 0),
                                    ("recovered_or_historical", 0),
                                )
                            ],
                        },
                        {
                            "name": "impact",
                            "score": 2,
                            "probabilities": [
                                {"label": label, "probability": probability}
                                for label, probability in (
                                    ("none", 0),
                                    ("contained", 0),
                                    ("widespread", 1),
                                )
                            ],
                        },
                    ]
                }
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            report = live_cascade(
                [_record(runtime_pack, "http-ood-refusal")],
                "adaptive",
                base_url=f"http://127.0.0.1:{server.server_port}",
            )
        finally:
            server.shutdown()
            thread.join()

    row = report["rows"][0]
    assert row["tier2"]["label"] is True
    assert row["adaptive_route"] == "abstain"
    assert row["adaptive_reason"] == "ood"


@pytest.mark.parametrize("mode", ["adaptive", "shadow"])
def test_missing_prices_never_become_zero_in_cost_attribution(
    runtime_pack, capsys, mode
):
    assert (
        main(
            [
                "decide",
                "cascade",
                runtime_pack["pack_id"],
                "--mode",
                mode,
                "--seed",
                "0",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    costs = report["cost"]
    assert costs["actual"]["usd"] is None
    assert costs["full_dual_pass"]["usd"] is None
    assert costs["execution"]["unknown_cost_calls"] > 0


def test_cache_input_is_priced_as_a_subset_not_an_additional_input(runtime_pack):
    row = _record(runtime_pack, "cached")
    row["tier1"]["usage"] = {
        "input_tokens": 100,
        "output_tokens": 10,
        "cached_tokens": 60,
        "cache_write_tokens": 20,
    }
    price = {
        "input_usd_per_million": 4,
        "output_usd_per_million": 8,
        "cached_input_usd_per_million": 1,
        "cache_write_usd_per_million": 5,
    }
    report = run_cascade(runtime_pack, [row], seed=0, prices={"tier1": price})
    assert report["cost"]["execution"]["usd"] == pytest.approx(0.00032)
    assert report["cost"]["execution"]["tokens"] == 110
    del price["cached_input_usd_per_million"]
    report = run_cascade(runtime_pack, [row], seed=0, prices={"tier1": price})
    assert report["cost"]["execution"]["usd"] is None


def test_cascade_rejects_validly_shaped_but_uncalibrated_pack(runtime_pack):
    runtime_pack["calibration"]["expected_ece_max"] = 0.00001
    with pytest.raises(ValueError, match="calibration"):
        run_cascade(runtime_pack, pack_fixtures(runtime_pack), seed=0)


def test_explicit_offline_replay_can_score_a_private_pack():
    pack = load_pack("personal-preferences")
    records = pack_fixtures(pack)
    seen = []

    def score(questions, record):
        seen.append(record["id"])
        return record["tier1"]

    report = run_cascade(
        pack, records, mode="shadow", seed=0, tier1=ReplayDecisionJudge(score)
    )
    assert seen == [record["id"] for record in records]
    assert report["cost"]["actual"]["calls"] == 0


def test_live_cascade_preflights_cloud_shadow_before_either_tier(
    runtime_pack, tmp_path, capsys, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("private batch started an HTTP request")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_API_KEY", "fixture-key")
    monkeypatch.setattr(client, "urlopen", forbidden)
    rows = [_record(runtime_pack, "public"), _record(runtime_pack, "private")]
    rows[1]["privacy_scope"] = "local_only"
    path = tmp_path / "inputs.jsonl"
    write_jsonl(path, rows)
    assert (
        main(
            [
                "decide",
                "cascade",
                runtime_pack["pack_id"],
                "--mode",
                "shadow",
                "--seed",
                "42",
                "--input-jsonl",
                str(path),
                "--tier1-base-url",
                "http://localhost:9000",
                "--tier1-model",
                "fixture-fast",
                "--tier2-base-url",
                "https://decisions.example.org",
                "--tier2-model",
                "fixture-slow",
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err


def test_outcome_export_normalizes_real_sources_and_incremental_snapshots(
    tmp_path, capsys
):
    ledger, review, decisions = (
        tmp_path / filename
        for filename in ("delivery.tsv", "review.json", "decisions.jsonl")
    )
    output = tmp_path / "outcomes.jsonl"
    snapshot = tmp_path / "snapshot.json"
    next_snapshot = tmp_path / "next-snapshot.json"
    private_text = "raw private evidence"
    report_text = f"This review includes {private_text}."
    ledger.write_text(
        "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\trounds_simplify\trounds_review\tfindings\t"
        "next_action\tnote\n"
        f"2026-01-01T00:00:00+00:00\texample-repo\t0001\tblocked\t{'b' * 40}\t{'a' * 40}\t-\tfail\t-\t-\t-\t-\t"
        f"{private_text}\n",
        encoding="utf-8",
    )
    review.write_text(
        json.dumps(
            {
                "privacy_scope": "cloud_safe",
                "pr": 7,
                "code_review": {
                    "status": "completed",
                    "has_any_findings": True,
                    "has_blocking_findings": True,
                    "commit_sha": "a" * 40,
                    "report": report_text,
                    "provider": "fixture-provider",
                    "model": "fixture-model",
                    "report_sha256": hashlib.sha256(report_text.encode()).hexdigest(),
                },
            }
        ),
        encoding="utf-8",
    )
    feedback = {
        "id": "example-finding",
        "decision": "rolled_back",
        "date": "2026-01-01",
        "reason": private_text,
        "evidence_hash": "a" * 64,
    }
    write_jsonl(decisions, [feedback])
    command = [
        "decide",
        "export-outcomes",
        "--ledger",
        str(ledger),
        "--review",
        str(review),
        "--decisions",
        str(decisions),
        "--output",
        str(output),
    ]
    assert main([*command, "--snapshot", str(snapshot)]) == 0
    capsys.readouterr()
    data = json.loads(snapshot.read_text(encoding="utf-8"))
    assert (
        len(read_jsonl(output))
        == len(data["records"])
        == len(data["evidence_ids"])
        == 3
    )
    assert data["coverage_manifest"]["sources"]
    assert any(
        row["source"] == "machine-review"
        and row["evidence"]["has_any_findings"]
        and row["evidence"]["has_blocking_findings"]
        for row in data["records"]
    )
    assert data["recommendations"] and all(
        row["weakens_gate"] is False for row in data["recommendations"]
    )
    snapshot_lines = snapshot.read_text(encoding="utf-8").splitlines()
    for row in data["records"]:
        assert row["locator"]["file"] == snapshot.name
        assert json.loads(snapshot_lines[row["locator"]["line"] - 1].rstrip(",")) == row
    assert private_text not in output.read_text(encoding="utf-8")
    assert private_text not in snapshot.read_text(encoding="utf-8")

    write_jsonl(
        decisions, [feedback, {**feedback, "decision": "done", "date": "2026-01-02"}]
    )
    assert (
        main([*command, "--snapshot", str(next_snapshot), "--since", str(snapshot)])
        == 0
    )
    capsys.readouterr()
    incremental = json.loads(next_snapshot.read_text(encoding="utf-8"))
    assert len(incremental["records"]) == 1
    assert len(read_jsonl(output)) == len(incremental["evidence_ids"]) == 4

    assert main([*command, "--privacy-scope", "cloud_safe"]) == 0
    cloud_rows = read_jsonl(output)
    assert len(cloud_rows) == 1
    assert cloud_rows[0]["privacy_scope"] == "cloud_safe"


def test_outcome_export_refuses_to_overwrite_source_feedback(tmp_path):
    source = tmp_path / "decisions.jsonl"
    write_jsonl(
        source,
        [{"id": "example-finding", "decision": "deferred", "date": "2026-01-01"}],
    )
    original = source.read_bytes()
    assert (
        main(
            [
                "decide",
                "export-outcomes",
                "--decisions",
                str(source),
                "--output",
                str(source),
            ]
        )
        == 2
    )
    assert source.read_bytes() == original


def test_cloud_cursor_cannot_export_a_reclassified_or_duplicate_outcome(
    tmp_path, capsys
):
    source, output, prior, later = (
        tmp_path / name
        for name in ("decisions.jsonl", "outcomes.jsonl", "prior.json", "later.json")
    )
    event = {
        "id": "example-finding",
        "decision": "deferred",
        "privacy_scope": "cloud_safe",
    }
    write_jsonl(source, [event])
    command = [
        "decide",
        "export-outcomes",
        "--decisions",
        str(source),
        "--output",
        str(output),
    ]
    cloud = [*command, "--privacy-scope", "cloud_safe"]
    assert main([*cloud, "--snapshot", str(prior)]) == 0
    origin = read_jsonl(output)[0]["origin_fingerprint"]
    with_duplicate = [event, {**event, "privacy_scope": "local_only"}]
    write_jsonl(source, with_duplicate)
    assert main([*cloud, "--snapshot", str(later), "--since", str(prior)]) == 0
    assert read_jsonl(output) == []
    assert json.loads(later.read_text(encoding="utf-8"))["evidence_ids"] == []

    assert main([*command, "--snapshot", str(later)]) == 0
    rows = read_jsonl(output)
    assert [row["origin_fingerprint"] for row in rows] == [origin]
    assert rows[0]["privacy_scope"] == "local_only"
    assert main([*cloud, "--snapshot", str(prior), "--since", str(later)]) == 2
    assert "requires a cloud_safe snapshot" in capsys.readouterr().err
    assert main([*command, "--snapshot", str(later), "--since", str(later)]) == 2
    assert "must not alias" in capsys.readouterr().err


def test_cloud_cursor_rejects_local_only_marker_on_cloud_safe_prior(tmp_path, capsys):
    source, output, prior, later = (
        tmp_path / name
        for name in ("decisions.jsonl", "outcomes.jsonl", "prior.json", "later.json")
    )
    write_jsonl(
        source,
        [
            {
                "id": "example-finding",
                "decision": "deferred",
                "privacy_scope": "cloud_safe",
            }
        ],
    )
    prior.write_text(
        json.dumps(
            {
                "privacy_scope": "cloud_safe",
                "local_only": "true",
                "evidence_ids": ["a" * 64],
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "decide",
                "export-outcomes",
                "--decisions",
                str(source),
                "--output",
                str(output),
                "--privacy-scope",
                "cloud_safe",
                "--since",
                str(prior),
                "--snapshot",
                str(later),
            ]
        )
        == 2
    )
    assert "requires a cloud_safe snapshot" in capsys.readouterr().err
    assert not output.exists()
    assert not later.exists()


def test_private_review_receipt_with_comments_overrides_duplicate_in_cloud_export(
    tmp_path,
):
    source, output, prior, later = (
        tmp_path / name
        for name in ("reviews.json", "outcomes.jsonl", "prior.json", "later.json")
    )
    receipts = [
        {
            "repo": "fixture/project",
            "pr": 7,
            "privacy_scope": "cloud_safe",
            "code_review": {"status": "pending"},
        },
        {
            "repo": "fixture/project",
            "pr": 7,
            "privacy_scope": "local_only",
            "code_review": {"status": "pending"},
            "comments": [],
        },
    ]
    command = [
        "decide",
        "export-outcomes",
        "--review",
        str(source),
        "--output",
        str(output),
    ]
    cloud = [*command, "--privacy-scope", "cloud_safe"]
    source.write_text(json.dumps(receipts[:1]), encoding="utf-8")
    assert main([*cloud, "--snapshot", str(prior)]) == 0
    (public_row,) = read_jsonl(output)

    source.write_text(json.dumps(receipts), encoding="utf-8")
    assert main(command) == 0
    (local_row,) = read_jsonl(output)
    assert local_row["origin_fingerprint"] == public_row["origin_fingerprint"]
    assert local_row["privacy_scope"] == "local_only"

    assert main([*cloud, "--snapshot", str(later), "--since", str(prior)]) == 0
    assert read_jsonl(output) == []
    incremental = json.loads(later.read_text(encoding="utf-8"))
    assert incremental["records"] == incremental["evidence_ids"] == []


def test_outcome_export_reads_machine_review_marker_and_pr_check_receipt(tmp_path):
    marker, merge, output = (
        tmp_path / name for name in ("review.txt", "merge.json", "outcomes.jsonl")
    )
    marker.write_text(
        '[review] <!-- machine-review-state:v1 {"code_review":{"status":"completed",'
        '"has_any_findings":false,"has_blocking_findings":false}} -->',
        encoding="utf-8",
    )
    merge.write_text(
        json.dumps(
            {
                "pr": "12",
                "verdict": "BLOCKED",
                "gates": {"pass": False, "rc": 1},
                "comments": [],
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "decide",
                "export-outcomes",
                "--review",
                str(marker),
                "--review",
                str(merge),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    rows = {row["source"]: row for row in read_jsonl(output)}
    assert rows["machine-review"]["evidence"] == {
        "status": "completed",
        "has_any_findings": False,
        "has_blocking_findings": False,
    }
    assert rows["pr-merge-check"]["evidence"]["pr"] == 12
    assert rows["pr-merge-check"]["recommendation"]["weakens_gate"] is False


@pytest.mark.parametrize(
    ("shape", "restricted_by"),
    [
        ("object", None),
        ("array", None),
        ("comments", None),
        ("object", "receipt"),
        ("array", "marker"),
        ("comments", "container"),
    ],
)
def test_outcome_export_reads_github_comment_receipts(tmp_path, shape, restricted_by):
    source, output = (tmp_path / name for name in ("receipt.json", "outcomes.jsonl"))
    report = "Reviewed the fixture diff; no findings."
    marker = {
        "privacy_scope": "local_only" if restricted_by == "marker" else "cloud_safe",
        "code_review": {
            "status": "completed",
            "has_any_findings": False,
            "has_blocking_findings": False,
            "commit_sha": "a" * 40,
            "report": report,
            "report_sha256": hashlib.sha256(report.encode()).hexdigest(),
            "provider": "fixture-provider",
            "model": "fixture-model",
        },
    }
    receipt = {
        "id": 12345,
        "url": "https://api.example.org/repos/fixture/project/issues/comments/12345",
        "html_url": "https://example.org/fixture/project/pull/7#issuecomment-12345",
        "repo": "fixture/project",
        "pr": 7,
        "created_at": "2026-01-01T09:00:00Z",
        "body": f"Review complete.\n\n<!-- machine-review-state:v1 {json.dumps(marker)} -->\n",
        "privacy_scope": "cloud_safe",
        "local_only": restricted_by == "receipt",
    }
    if shape != "object":
        receipt["updated_at"] = "2026-01-02T09:00:00Z"
    else:
        receipt["comments"] = []
    data = receipt
    if shape == "array":
        data = [receipt]
    elif shape == "comments":
        data = {"local_only": restricted_by == "container", "comments": [receipt]}
    source.write_text(json.dumps(data), encoding="utf-8")

    command = [
        "decide",
        "export-outcomes",
        "--review",
        str(source),
        "--output",
        str(output),
    ]
    assert main(command) == 0
    (row,) = read_jsonl(output)
    assert row["source"] == "machine-review"
    assert row["evidence"] == {
        "status": "completed",
        "has_any_findings": False,
        "has_blocking_findings": False,
    }
    day = "01" if shape == "object" else "02"
    assert row["timestamp"] == f"2026-01-{day}T09:00:00+00:00"
    assert row["privacy_scope"] == ("local_only" if restricted_by else "cloud_safe")
    exported = output.read_text(encoding="utf-8")
    assert report not in exported and receipt["url"] not in exported

    assert main([*command, "--privacy-scope", "cloud_safe"]) == 0
    assert read_jsonl(output) == ([] if restricted_by else [row])


def test_outcome_export_recommends_review_only_for_blocking_findings(tmp_path):
    def export(name, **flags):
        marker = tmp_path / f"{name}.txt"
        marker.write_text(
            '[review] <!-- machine-review-state:v1 '
            + json.dumps(
                {
                    "code_review": {
                        "status": "completed",
                        "has_any_findings": True,
                        **flags,
                    }
                }
            )
            + " -->",
            encoding="utf-8",
        )
        output = tmp_path / f"{name}.jsonl"
        assert (
            main(
                [
                    "decide",
                    "export-outcomes",
                    "--review",
                    str(marker),
                    "--output",
                    str(output),
                ]
            )
            == 0
        )
        return read_jsonl(output)[0]

    advisory = export("p2", has_blocking_findings=False)
    assert advisory["evidence"]["has_blocking_findings"] is False
    assert "recommendation" not in advisory

    blocking = export("p1", has_blocking_findings=True)
    assert blocking["evidence"]["has_blocking_findings"] is True
    assert blocking["recommendation"] == {
        "action": "review_evidence",
        "evidence_id": blocking["id"],
        "reversible": True,
        "weakens_gate": False,
    }

    legacy = export("legacy")
    assert legacy["recommendation"]["action"] == "review_evidence"

    contradiction = export(
        "contradiction", has_any_findings=False, has_blocking_findings=True
    )
    assert contradiction["recommendation"]["action"] == "review_evidence"


@pytest.mark.parametrize(
    "envelope", [{"local_only": "true"}, {"metadata": '{"local_only": "true"}'}, {}]
)
def test_outcome_container_privacy_is_inherited_without_leaking_across_siblings(
    tmp_path, envelope
):
    source, output = (
        tmp_path / filename for filename in ("feedback.json", "outcomes.jsonl")
    )
    source.write_text(
        json.dumps(
            {
                "privacy_scope": "cloud_safe",
                **envelope,
                "decisions": [
                    {
                        "id": "public",
                        "decision": "accepted",
                        "privacy_scope": "cloud_safe",
                    },
                    {
                        "id": "private",
                        "decision": "deferred",
                        "privacy_scope": "local_only",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    command = [
        "decide",
        "export-outcomes",
        "--decisions",
        str(source),
        "--output",
        str(output),
    ]
    assert main([*command, "--privacy-scope", "cloud_safe"]) == 0
    assert [row["evidence"]["decision"] for row in read_jsonl(output)] == (
        [] if envelope else ["accepted"]
    )
    assert main(command) == 0
    by_decision = {
        row["evidence"]["decision"]: row["privacy_scope"] for row in read_jsonl(output)
    }
    assert by_decision == {
        "accepted": "local_only" if envelope else "cloud_safe",
        "deferred": "local_only",
    }


@pytest.mark.parametrize(
    "hashes", [{}, {"commit_sha": "a" * 40}, {"report_sha256": "b" * 64}]
)
def test_partial_review_receipts_deduplicate_by_repo_and_pr(tmp_path, hashes):
    first, second, output = (
        tmp_path / name for name in ("first.json", "second.json", "outcomes.jsonl")
    )
    review = {"status": "pending", **hashes}
    first.write_text(
        json.dumps(
            [
                {"repo": "fixture/one", "pr": 7, "code_review": review},
                {"repo": "fixture/one", "pr": 8, "code_review": review},
                {"repo": "fixture/two", "pr": 7, "code_review": review},
                {"pr": 1, "code_review": review},
                {"pr": 2, "code_review": review},
            ]
        ),
        encoding="utf-8",
    )
    second.write_text(
        json.dumps({"code_review": {**review, "repo": "fixture/one", "pr": "7"}}),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "decide",
                "export-outcomes",
                "--review",
                str(first),
                "--review",
                str(second),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    rows = read_jsonl(output)
    assert len(rows) == len({row["subject_id"] for row in rows}) == 5


def test_partial_review_receipts_inherit_container_identity(tmp_path):
    source, output = (tmp_path / name for name in ("review.json", "outcomes.jsonl"))
    command = [
        "decide",
        "export-outcomes",
        "--review",
        str(source),
        "--output",
        str(output),
    ]
    review = {"status": "pending"}
    receipt = {"code_review": review}
    identities = [("fixture/one", 7), ("fixture/one", 8), ("fixture/two", 7)]
    source.write_text(
        json.dumps([{"repo": repo, "pr": pr, **receipt} for repo, pr in identities]),
        encoding="utf-8",
    )
    assert main(command) == 0
    expected = {row["origin_fingerprint"] for row in read_jsonl(output)}
    assert len(expected) == 3

    containers = [
        {"repo": repo, "pr": pr, key: [receipt]}
        for (repo, pr), key in zip(
            identities, ("reviews", "records", "reviews"), strict=True
        )
    ]
    containers.append(
        {
            "repo": "fixture/other",
            "pr": 9,
            "records": [
                {"repo": "fixture/one", "pr": 7, **receipt},
                {"code_review": {**review, "repo": "fixture/one", "pr": 7}},
            ],
        }
    )
    source.write_text(json.dumps(containers), encoding="utf-8")
    assert main(command) == 0
    assert {row["origin_fingerprint"] for row in read_jsonl(output)} == expected


def test_review_markers_without_pr_identity_use_hash_only_source_path(tmp_path):
    first, second, output = (
        tmp_path / name
        for name in ("private-first.txt", "private-second.txt", "outcomes.jsonl")
    )
    payload = '<!-- machine-review-state:v1 {"code_review":{"status":"pending"}} -->'
    for path in (first, second):
        path.write_text(payload, encoding="utf-8")
    assert (
        main(
            [
                "decide",
                "export-outcomes",
                "--review",
                str(first),
                "--review",
                str(second),
                "--review",
                str(first),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert len(read_jsonl(output)) == 2
    sanitized = output.read_text(encoding="utf-8")
    assert all(
        path.name not in sanitized and str(path.resolve()) not in sanitized
        for path in (first, second)
    )
