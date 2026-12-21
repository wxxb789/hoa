import json

import pytest

from hoa_cli.cli import main
from hoa_cli.decisions import client, commands
from hoa_cli.decisions.packs import assess_prediction, load_pack, pack_fixtures


PACK_IDS = {
    "personal-preferences", "runtime-triage", "gdd-delivery", "skill-evolution", "research-evidence", "multimodal-ui-triage",
}


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_API_KEY", "fixture-key")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1,[::1]")


def _no_http(*args, **kwargs):
    pytest.fail("offline or denied input attempted an HTTP request")


def _write_pack(tmp_path, pack):
    path = tmp_path / "pack.json"
    path.write_text(json.dumps(pack), encoding="utf-8")
    return str(path)


def test_all_bundled_packs_validate_and_score_offline(monkeypatch, capsys, isolated_config):
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_BASE_URL", "https://decisions.example.org")
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_MODEL", "fixture-model")
    monkeypatch.setattr(client, "urlopen", _no_http)
    assert main(["decide", "pack", "validate"]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert set(validated["packs"]) == PACK_IDS

    assert main(["decide", "pack", "eval", "--max-rps", "0"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"]
    assert {pack["pack_id"] for pack in report["packs"]} == PACK_IDS
    for result in report["packs"]:
        pack = load_pack(result["pack_id"])
        assert result["fixtures_passed"] == len(pack_fixtures(pack))
        assert result["authority_mode"] == "advisory_only"
        assert result["provenance"] == "synthetic_replay"
        assert result["calibration"]["ece"] <= pack["calibration"]["expected_ece_max"]


@pytest.mark.parametrize(("field", "replacement", "error"), [
    ("authority_mode", "final_authority", "authority_mode"),
    ("authority_mode", "conditional_authority", "authority_mode"),
    ("abstention", None, "abstention"),
    ("abstention", {"min_confidence": 0.5, "min_margin": 0.1, "abstain_on_refusal": True}, "min_confidence"),
    ("abstention", {"min_confidence": 0.8, "min_margin": 0.1, "abstain_on_refusal": False}, "abstain_on_refusal"),
    ("calibration", {"expected_ece_max": 0.1}, "calibration"),
    ("calibration", {"expected_ece_max": 0.1, "temperature": 0.01}, "temperature"),
    ("calibration", {"expected_ece_max": 0.1, "threshold_overrides": {"min_margin": 0.1}}, "threshold_overrides"),
    ("hard_negative_fixtures", [], "hard_negative_fixtures"),
])
def test_pack_rejects_unbounded_authority_or_unevaluated_contract(tmp_path, capsys, field, replacement, error):
    pack = load_pack("runtime-triage")
    if replacement is None:
        del pack[field]
    else:
        pack[field] = replacement
    assert main(["decide", "pack", "validate", _write_pack(tmp_path, pack)]) == 2
    assert error in capsys.readouterr().err


def test_duplicate_authority_cannot_hide_final_authority(tmp_path, capsys):
    pack = load_pack("runtime-triage")
    path = tmp_path / "ambiguous.json"
    path.write_text('{"authority_mode":"final_authority",' + json.dumps(pack)[1:], encoding="utf-8")
    assert main(["decide", "pack", "validate", str(path)]) == 2
    assert "duplicate JSON key: authority_mode" in capsys.readouterr().err


def test_pack_eval_does_not_pass_failed_calibration(tmp_path, capsys):
    pack = load_pack("runtime-triage")
    pack["calibration"]["expected_ece_max"] = 0.00001
    assert main(["decide", "pack", "eval", _write_pack(tmp_path, pack)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["passed"]
    calibration = report["packs"][0]["calibration"]
    assert calibration["ece"] > calibration["expected_ece_max"]


def test_calibrated_margin_can_withhold_a_confident_routing_predicate():
    pack = load_pack("runtime-triage")
    fixture = pack["positive_fixtures"][0]
    prediction = fixture["tier2"]
    prediction["answers"][pack["routing_question"]]["probability"] = 0.84
    assert assess_prediction(pack, fixture, prediction)["label"] is True
    pack["calibration"]["threshold_overrides"] = {"min_margin": 0.75}
    assessment = assess_prediction(pack, fixture, prediction)
    assert assessment["label"] is None
    assert assessment["reason"] == "low_margin"
    assert assessment["answers"] == {}
    assert assessment["suggestion"] is None


def test_temperature_softens_confidence_instead_of_scaling_away_uncertainty():
    pack = load_pack("runtime-triage")
    fixture = pack["positive_fixtures"][0]
    pack["calibration"]["temperature"] = 3
    assessment = assess_prediction(pack, fixture, fixture["tier2"])
    assert assessment["label"] is None
    assert assessment["reason"] == "low_confidence"
    assert assessment["answers"] == {}


def test_pack_eval_does_not_credit_ood_annotation_as_model_abstention(tmp_path, capsys):
    pack = load_pack("runtime-triage")
    fixture = next(row for row in pack["hard_negative_fixtures"] if row.get("expected_abstain"))
    fixture["tier2"].pop("ood")
    assert main(["decide", "pack", "eval", _write_pack(tmp_path, pack)]) == 1
    result = json.loads(capsys.readouterr().out)["packs"][0]
    assert [row["id"] for row in result["fixtures"] if not row["passed"]] == [fixture["id"]]


@pytest.mark.parametrize("suggestion", [
    {"action": "merge", "text": "Finalize the change."},
    {"action": "trace_stalled_queue", "text": "x" * 181},
])
def test_pack_rejects_unbounded_replay_suggestions(tmp_path, capsys, suggestion):
    pack = load_pack("runtime-triage")
    pack["positive_fixtures"][0]["tier2"]["suggestion"] = suggestion
    assert main(["decide", "pack", "validate", _write_pack(tmp_path, pack)]) == 2
    assert "suggestion" in capsys.readouterr().err


def test_private_pack_rejects_unlisted_loopback_alias(capsys, monkeypatch, isolated_config):
    monkeypatch.setattr(client, "urlopen", _no_http)
    assert main([
        "decide", "pack", "eval", "personal-preferences", "--base-url", "http://127.0.0.2:9000",
        "--model", "fixture-model",
    ]) == 2
    assert "local_only" in capsys.readouterr().err


def test_private_pack_cannot_use_an_http_proxy(capsys, monkeypatch, isolated_config):
    monkeypatch.setattr(client, "urlopen", _no_http)
    monkeypatch.setenv("http_proxy", "http://proxy.example.org")
    monkeypatch.setenv("no_proxy", "")
    assert main([
        "decide", "pack", "eval", "personal-preferences", "--base-url", "http://localhost:9000",
        "--model", "fixture-model",
    ]) == 2
    assert "local_only" in capsys.readouterr().err


@pytest.mark.parametrize("scope", ["pack", "record", "nested-state"])
def test_live_pack_preflights_every_scope_before_any_http(tmp_path, capsys, monkeypatch, isolated_config, scope):
    monkeypatch.setattr(client, "urlopen", _no_http)
    pack = load_pack("runtime-triage")
    assert pack["privacy_scope"] == "cloud_safe"
    if scope == "pack":
        pack["privacy_scope"] = "local_only"
    elif scope == "record":
        pack["hard_negative_fixtures"][-1]["privacy_scope"] = "local_only"
    else:
        state = pack["hard_negative_fixtures"][-1]["state"]
        pack["hard_negative_fixtures"][-1]["state"] = {"evidence": [state, {"privacy_scope": "local_only"}]}
    assert main([
        "decide", "pack", "eval", "research-evidence", _write_pack(tmp_path, pack),
        "--base-url", "https://decisions.example.org", "--model", "fixture-model",
    ]) == 2
    assert "local_only" in capsys.readouterr().err


def test_legacy_decide_rejects_private_state_even_with_if_configured(monkeypatch, capsys, isolated_config):
    monkeypatch.setattr(client, "urlopen", _no_http)
    assert main([
        "decide", "--preset", "ci-triage", "--base-url", "https://decisions.example.org", "--model", "fixture-model",
        "--if-configured", "--state", '{"privacy_scope":"local_only", "excerpt":"private"}',
    ]) == 2
    assert "local_only" in capsys.readouterr().err


@pytest.mark.parametrize(("row", "error"), [
    ({"text": json.dumps({"privacy_scope": "LOCAL_ONLY"})}, "local_only"),
    ({"text": json.dumps({"local_only": "true"})}, "local_only"),
    ('{"privacy_scope":"local_only","privacy_scope":"cloud_safe","text":"private"}', "duplicate JSON key"),
])
def test_legacy_batch_rejects_ambiguous_scope(tmp_path, capsys, monkeypatch, isolated_config, row, error):
    monkeypatch.setattr(client, "urlopen", _no_http)
    records = tmp_path / "inputs.jsonl"
    output = tmp_path / "decisions.jsonl"
    records.write_text((row if isinstance(row, str) else json.dumps(row)) + "\n", encoding="utf-8")
    assert main([
        "decide", "--preset", "ci-triage", "--base-url", "https://decisions.example.org", "--model", "fixture-model",
        "--if-configured", "--input-jsonl", str(records), "--output-jsonl", str(output),
    ]) == 2
    assert error in capsys.readouterr().err
    assert not output.exists()


def test_pack_live_eval_requires_native_probabilities(monkeypatch, capsys, isolated_config):
    monkeypatch.setattr(client, "urlopen", _no_http)
    assert main([
        "decide", "pack", "eval", "runtime-triage", "--base-url", "http://localhost:9000",
        "--api", "chat-completions", "--model", "fixture-model",
    ]) == 2
    assert "native decision probabilities" in capsys.readouterr().err


@pytest.mark.parametrize(("api", "host"), [
    ("decisions", "127.0.0.1"), ("gemini-decisions", "localhost"), ("systemone", "[::1]"),
])
def test_multimodal_endpoint_receives_only_descriptor_state(api, host, monkeypatch, capsys, isolated_config):
    fixtures = iter(pack_fixtures(load_pack("multimodal-ui-triage")))

    def score(base_url, model, questions, state, **options):
        fixture = next(fixtures)
        assert state == fixture["state"]
        if api == "decisions":
            assert options["input_json"] == state
        else:
            assert "input_json" not in options
        return fixture["tier2"]

    monkeypatch.setattr(commands, "evaluate_one", score)
    assert main([
        "decide", "pack", "eval", "multimodal-ui-triage", "--base-url", f"http://{host}:9000",
        "--model", "fixture-model", "--api", api, "--max-rps", "0",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["packs"][0]["provenance"] == "endpoint"
    assert next(fixtures, None) is None
