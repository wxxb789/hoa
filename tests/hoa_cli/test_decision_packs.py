import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock

import pytest

from hoa_cli.cli import main
from hoa_cli.decisions import client
from hoa_cli.decisions.packs import assess_prediction, load_pack, pack_fixtures


PACK_IDS = {
    "personal-preferences",
    "runtime-triage",
    "gdd-delivery",
    "skill-evolution",
    "research-evidence",
    "multimodal-ui-triage",
}


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_API_KEY", "fixture-key")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1,[::1]")


def _no_http(*args, **kwargs):
    pytest.fail("offline or denied input attempted an HTTP request")


@pytest.fixture
def http_calls(monkeypatch):
    open_url = Mock(side_effect=_no_http)
    monkeypatch.setattr(client, "urlopen", open_url)
    return open_url


def _write_pack(tmp_path, pack):
    path = tmp_path / "pack.json"
    path.write_text(json.dumps(pack), encoding="utf-8")
    return str(path)


def test_all_bundled_packs_validate_and_score_offline(
    monkeypatch, capsys, isolated_config
):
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


@pytest.mark.parametrize(
    ("field", "replacement", "error"),
    [
        ("authority_mode", "final_authority", "authority_mode"),
        ("authority_mode", "conditional_authority", "authority_mode"),
        ("abstention", None, "abstention"),
        (
            "abstention",
            {"min_confidence": 0.5, "min_margin": 0.1, "abstain_on_refusal": True},
            "min_confidence",
        ),
        (
            "abstention",
            {"min_confidence": 0.8, "min_margin": 0.1, "abstain_on_refusal": False},
            "abstain_on_refusal",
        ),
        ("calibration", {"expected_ece_max": 0.1}, "calibration"),
        ("calibration", {"expected_ece_max": 0.1, "temperature": 0.01}, "temperature"),
        (
            "calibration",
            {"expected_ece_max": 0.1, "threshold_overrides": {"min_margin": 0.1}},
            "threshold_overrides",
        ),
        ("hard_negative_fixtures", [], "hard_negative_fixtures"),
    ],
)
def test_pack_rejects_unbounded_authority_or_unevaluated_contract(
    tmp_path, capsys, field, replacement, error
):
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
    path.write_text(
        '{"authority_mode":"final_authority",' + json.dumps(pack)[1:], encoding="utf-8"
    )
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
    fixture = next(
        row for row in pack["hard_negative_fixtures"] if row.get("expected_abstain")
    )
    fixture["tier2"].pop("ood")
    assert main(["decide", "pack", "eval", _write_pack(tmp_path, pack)]) == 1
    result = json.loads(capsys.readouterr().out)["packs"][0]
    assert [row["id"] for row in result["fixtures"] if not row["passed"]] == [
        fixture["id"]
    ]


@pytest.mark.parametrize(
    ("fixtures", "probability"),
    [
        ("hard_negative_fixtures", 0.99),
        ("positive_fixtures", 0.01),
    ],
)
def test_wrong_tier1_automatic_decision_fails_admission(
    tmp_path, capsys, fixtures, probability
):
    pack = load_pack("runtime-triage")
    fixture = pack[fixtures][0]
    fixture["tier1"]["answers"][pack["routing_question"]].update(
        probability=probability, value=probability > 0.5
    )
    path = _write_pack(tmp_path, pack)

    assert main(["decide", "pack", "eval", path]) == 1
    result = json.loads(capsys.readouterr().out)["packs"][0]
    scored = next(row for row in result["fixtures"] if row["id"] == fixture["id"])
    assert result["calibration"]["passed"] and scored["tier2_passed"]
    assert not scored["tier1"]["passed"] and not scored["adaptive"]["passed"]
    assert main(["decide", "cascade", path, "--seed", "0"]) == 2
    assert "calibration" in capsys.readouterr().err


def test_pack_eval_rejects_tier1_auto_rejection_when_fixture_requires_abstention(
    tmp_path, capsys
):
    pack = load_pack("runtime-triage")
    fixture = next(
        row for row in pack["hard_negative_fixtures"] if row.get("expected_abstain")
    )
    fixture["tier1"].pop("ood")
    assert main(["decide", "pack", "eval", _write_pack(tmp_path, pack)]) == 1
    result = json.loads(capsys.readouterr().out)["packs"][0]
    scored = next(row for row in result["fixtures"] if row["id"] == fixture["id"])
    assert scored["tier2_passed"]
    assert scored["tier1"]["label"] is False and not scored["tier1"]["passed"]
    assert scored["adaptive"]["label"] is False and not scored["adaptive"]["passed"]
    assert scored["adaptive"]["negative_audit"]["label"] is None


def test_pack_eval_checks_adaptive_veto_even_when_both_tier_checks_pass(
    tmp_path, capsys
):
    pack = load_pack("runtime-triage")
    fixture = pack["positive_fixtures"][0]
    fixture["tier1"]["ood"] = True
    assert main(["decide", "pack", "eval", _write_pack(tmp_path, pack)]) == 1
    result = json.loads(capsys.readouterr().out)["packs"][0]
    scored = next(row for row in result["fixtures"] if row["id"] == fixture["id"])
    assert scored["tier1"]["passed"] and scored["tier2_passed"]
    assert scored["adaptive"] == {"label": None, "reason": "ood", "passed": False}


@pytest.mark.parametrize(
    "suggestion",
    [
        {"action": "merge", "text": "Finalize the change."},
        {"action": "trace_stalled_queue", "text": "x" * 181},
    ],
)
def test_pack_rejects_unbounded_replay_suggestions(tmp_path, capsys, suggestion):
    pack = load_pack("runtime-triage")
    pack["positive_fixtures"][0]["tier2"]["suggestion"] = suggestion
    assert main(["decide", "pack", "validate", _write_pack(tmp_path, pack)]) == 2
    assert "suggestion" in capsys.readouterr().err


def test_private_pack_rejects_unlisted_loopback_alias(
    capsys, monkeypatch, isolated_config
):
    monkeypatch.setattr(client, "urlopen", _no_http)
    assert (
        main(
            [
                "decide",
                "pack",
                "eval",
                "personal-preferences",
                "--base-url",
                "http://127.0.0.2:9000",
                "--model",
                "fixture-model",
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err


def test_private_pack_cannot_use_an_http_proxy(capsys, monkeypatch, isolated_config):
    monkeypatch.setattr(client, "urlopen", _no_http)
    monkeypatch.setenv("http_proxy", "http://proxy.example.org")
    monkeypatch.setenv("no_proxy", "")
    assert (
        main(
            [
                "decide",
                "pack",
                "eval",
                "personal-preferences",
                "--base-url",
                "http://localhost:9000",
                "--model",
                "fixture-model",
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err


def test_local_only_request_never_follows_a_loopback_redirect(capsys, isolated_config):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(("POST", self.path))
            # Drain the body first: replying before it is read makes Windows reset the socket.
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(303)
            self.send_header("Location", "/redirected")
            self.end_headers()

        def do_GET(self):
            calls.append(("GET", self.path))
            self.send_error(500)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            assert (
                main(
                    [
                        "decide",
                        "--preset",
                        "ci-triage",
                        "--base-url",
                        f"http://127.0.0.1:{server.server_port}",
                        "--model",
                        "fixture-model",
                        "--state",
                        '{"local_only":true}',
                    ]
                )
                == 1
            )
        finally:
            server.shutdown()
            thread.join()
    assert "status 303" in capsys.readouterr().err
    assert calls == [("POST", "/v1/decisions")]


@pytest.mark.parametrize(
    "scope", ["pack", "record", "nested-state", "question", "nested-option"]
)
def test_live_pack_preflights_every_scope_before_any_http(
    tmp_path, capsys, http_calls, isolated_config, scope
):
    pack = load_pack("runtime-triage")
    assert pack["privacy_scope"] == "cloud_safe"
    if scope == "pack":
        pack["privacy_scope"] = "local_only"
    elif scope == "record":
        pack["hard_negative_fixtures"][-1]["privacy_scope"] = "local_only"
    elif scope == "nested-state":
        state = pack["hard_negative_fixtures"][-1]["state"]
        pack["hard_negative_fixtures"][-1]["state"] = {
            "evidence": [state, {"privacy_scope": "local_only"}]
        }
    elif scope == "question":
        pack["questions"][0]["privacy_scope"] = "local_only"
    else:
        choice = next(
            question for question in pack["questions"] if question["type"] == "choice"
        )
        choice["choices"][-1]["metadata"] = {"privacy_scope": "local_only"}
    assert (
        main(
            [
                "decide",
                "pack",
                "eval",
                "research-evidence",
                _write_pack(tmp_path, pack),
                "--base-url",
                "https://decisions.example.org",
                "--model",
                "fixture-model",
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err
    assert http_calls.call_count == 0


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("location", ["question", "option"])
def test_legacy_custom_rubric_rejects_private_questions_before_probe(
    tmp_path,
    capsys,
    http_calls,
    isolated_config,
    batch,
    location,
):
    pack = load_pack("runtime-triage")
    questions = pack["questions"]
    choice = next(question for question in questions if question["type"] == "choice")
    target = choice if location == "question" else choice["choices"][-1]
    target["local_only"] = True
    rubrics = tmp_path / "rubrics.json"
    rubrics.write_text(
        json.dumps(
            {
                "presets": {
                    "custom": {"privacy_scope": "cloud_safe", "questions": questions}
                }
            }
        ),
        encoding="utf-8",
    )
    source, output = tmp_path / "input.jsonl", tmp_path / "output.jsonl"
    source.write_text('{"text":"safe state"}\n', encoding="utf-8")
    state = (
        ["--input-jsonl", str(source), "--output-jsonl", str(output)]
        if batch
        else ["--state", "safe state"]
    )
    assert (
        main(
            [
                "decide",
                "--if-configured",
                "--rubrics-file",
                str(rubrics),
                "--preset",
                "custom",
                "--base-url",
                "https://decisions.example.org",
                "--model",
                "fixture-model",
                *state,
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err
    assert http_calls.call_count == 0
    assert not output.exists()


@pytest.mark.parametrize("source", ["inline", "file", "nested"])
def test_legacy_denies_bom_prefixed_local_only_json(
    tmp_path, capsys, http_calls, isolated_config, source
):
    raw = '\ufeff{"privacy_scope":"local_only", "excerpt":"private"}'
    if source == "file":
        path = tmp_path / "state.json"
        path.write_text(raw, encoding="utf-8")
        state = ["--state-file", str(path)]
    elif source == "nested":
        state = ["--state", json.dumps({"nested": [raw]})]
    else:
        state = ["--state", raw]
    assert (
        main(
            [
                "decide",
                "--preset",
                "ci-triage",
                "--base-url",
                "https://decisions.example.org",
                "--model",
                "fixture-model",
                *state,
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err
    assert http_calls.call_count == 0


@pytest.mark.parametrize(
    "flags", [["--check"], ["--dry-run"], ["--check", "--dry-run"]]
)
@pytest.mark.parametrize("command", ["pack eval", "cascade", "export-outcomes"])
def test_configuration_flags_rejected_before_subcommand_dispatch(
    tmp_path,
    capsys,
    http_calls,
    isolated_config,
    flags,
    command,
):
    source, output, snapshot = (
        tmp_path / filename
        for filename in ("decisions.jsonl", "output.jsonl", "snapshot.json")
    )
    source.write_text('{"id":"fixture","decision":"done"}\n', encoding="utf-8")
    live = [
        "--base-url",
        "https://decisions.example.org",
        "--model",
        "fixture-model",
        "--live",
    ]
    subcommand = {
        "pack eval": ["pack", "eval", "runtime-triage", *live],
        "cascade": ["cascade", "runtime-triage", "--seed", "0", *live],
        "export-outcomes": [
            command,
            "--decisions",
            str(source),
            "--output",
            str(output),
            "--snapshot",
            str(snapshot),
        ],
    }[command]
    assert main(["decide", *flags, *subcommand]) == 2
    assert "cannot be combined" in capsys.readouterr().err
    assert http_calls.call_count == 0
    assert not output.exists() and not snapshot.exists()


@pytest.mark.parametrize("field", ["pack_id", "owner_surface"])
def test_pack_validation_rejects_duplicate_identity(tmp_path, capsys, field):
    original = load_pack("runtime-triage")
    duplicate = load_pack("research-evidence")
    duplicate[field] = original[field]
    assert (
        main(
            [
                "decide",
                "pack",
                "validate",
                "runtime-triage",
                _write_pack(tmp_path, duplicate),
            ]
        )
        == 2
    )
    assert f"duplicate {field}" in capsys.readouterr().err


def test_legacy_batch_preflights_the_actual_truncated_payload(
    tmp_path, capsys, http_calls, isolated_config
):
    source, output = tmp_path / "source.jsonl", tmp_path / "output.jsonl"
    private = '{"local_only":true}'
    source.write_text(
        json.dumps({"text": private + " trailing text"}) + "\n", encoding="utf-8"
    )
    assert (
        main(
            [
                "decide",
                "--preset",
                "ci-triage",
                "--input-jsonl",
                str(source),
                "--output-jsonl",
                str(output),
                "--max-chars",
                str(len(private)),
                "--base-url",
                "https://decisions.example.org",
                "--model",
                "fixture-model",
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err
    assert http_calls.call_count == 0
    assert not output.exists()


def test_legacy_decide_rejects_private_state_even_with_if_configured(
    monkeypatch, capsys, isolated_config
):
    monkeypatch.setattr(client, "urlopen", _no_http)
    assert (
        main(
            [
                "decide",
                "--preset",
                "ci-triage",
                "--base-url",
                "https://decisions.example.org",
                "--model",
                "fixture-model",
                "--if-configured",
                "--state",
                '{"privacy_scope":"local_only", "excerpt":"private"}',
            ]
        )
        == 2
    )
    assert "local_only" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("row", "error"),
    [
        ({"text": json.dumps({"privacy_scope": "LOCAL_ONLY"})}, "local_only"),
        ({"text": json.dumps({"local_only": "true"})}, "local_only"),
        (
            '{"privacy_scope":"local_only","privacy_scope":"cloud_safe","text":"private"}',
            "duplicate JSON key",
        ),
    ],
)
def test_legacy_batch_rejects_ambiguous_scope(
    tmp_path, capsys, monkeypatch, isolated_config, row, error
):
    monkeypatch.setattr(client, "urlopen", _no_http)
    records = tmp_path / "inputs.jsonl"
    output = tmp_path / "decisions.jsonl"
    records.write_text(
        (row if isinstance(row, str) else json.dumps(row)) + "\n", encoding="utf-8"
    )
    assert (
        main(
            [
                "decide",
                "--preset",
                "ci-triage",
                "--base-url",
                "https://decisions.example.org",
                "--model",
                "fixture-model",
                "--if-configured",
                "--input-jsonl",
                str(records),
                "--output-jsonl",
                str(output),
            ]
        )
        == 2
    )
    assert error in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize(
    ("key", "values"),
    [
        ("privacy_scope", ('"local_only"', '"cloud_safe"')),
        ("local_only", ("true", "false")),
    ],
)
def test_legacy_decide_rejects_duplicate_custom_rubric_privacy_keys(
    tmp_path, capsys, http_calls, isolated_config, batch, key, values
):
    rubrics = tmp_path / "rubrics.json"
    rubrics.write_text(
        '{"presets":{"custom":{'
        f'"{key}":{values[0]},"{key}":{values[1]},'
        '"questions":[{"name":"flag","type":"predicate","instructions":"Is flag true?"}]}}}',
        encoding="utf-8",
    )
    output = tmp_path / "decisions.jsonl"
    if batch:
        records = tmp_path / "inputs.jsonl"
        records.write_text('{"id":"item","text":"private"}\n', encoding="utf-8")
        inputs = ["--input-jsonl", str(records), "--output-jsonl", str(output)]
    else:
        inputs = ["--state", '{"text":"private"}']
    assert (
        main(
            [
                "decide",
                "--rubrics-file",
                str(rubrics),
                "--preset",
                "custom",
                "--base-url",
                "https://decisions.example.org",
                "--api",
                "decisions",
                "--model",
                "fixture-model",
                *inputs,
            ]
        )
        == 2
    )
    assert f"duplicate JSON key: {key}" in capsys.readouterr().err
    assert http_calls.call_count == 0
    assert not output.exists()


def test_pack_live_eval_requires_native_probabilities(
    monkeypatch, capsys, isolated_config
):
    monkeypatch.setattr(client, "urlopen", _no_http)
    assert (
        main(
            [
                "decide",
                "pack",
                "eval",
                "runtime-triage",
                "--base-url",
                "http://localhost:9000",
                "--api",
                "chat-completions",
                "--model",
                "fixture-model",
            ]
        )
        == 2
    )
    assert "native decision probabilities" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("api", "host"),
    [
        ("decisions", "127.0.0.1"),
        ("gemini-decisions", "localhost"),
        ("systemone", "[::1]"),
    ],
)
def test_multimodal_endpoint_receives_only_descriptor_state(
    api, host, monkeypatch, capsys, isolated_config
):
    fixtures = iter(pack_fixtures(load_pack("multimodal-ui-triage")))

    def score(base_url, model, questions, state, **options):
        fixture = next(fixtures)
        assert state == fixture["state"]
        if api == "decisions":
            assert options["input_json"] == state
        else:
            assert options["input_json"] is None
        return fixture["tier2"]

    monkeypatch.setattr(client, "evaluate_one", score)
    assert (
        main(
            [
                "decide",
                "pack",
                "eval",
                "multimodal-ui-triage",
                "--base-url",
                f"http://{host}:9000",
                "--model",
                "fixture-model",
                "--api",
                api,
                "--max-rps",
                "0",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["packs"][0]["provenance"] == "endpoint"
    assert next(fixtures, None) is None
