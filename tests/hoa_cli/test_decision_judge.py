import argparse
import json
import os
from pathlib import Path

import pytest

from hoa_cli.config import Endpoint, EndpointNotConfigured
from hoa_cli.decisions import (
    DecisionJudge,
    EndpointCliSpec,
    HttpDecisionJudge,
    ReplayDecisionJudge,
    client,
)
from hoa_cli.decisions.commands import DECIDE_ENDPOINT, LIVE_ENDPOINT
from hoa_cli.rubrics.hillclimb_commands import HILLCLIMB_ENDPOINT
from hoa_cli.rubrics.mining_commands import MINE_ENDPOINT


QUESTIONS = [{"name": "ready", "type": "predicate", "instructions": "Ready?"}]


def _endpoint(base_url="https://judge.example.test/v1"):
    return Endpoint(
        base_url, "fixture-model", "decisions", "low", "test-key", 2, max_rps=None
    )


@pytest.fixture(params=["http", "replay"])
def judge(request, monkeypatch) -> DecisionJudge:
    def probability(state):
        if state == "invalid":
            raise ValueError("invalid input")
        return {"ready": 0.9, "waiting": 0.1}[state]

    if request.param == "replay":

        def replay(questions, state):
            if isinstance(state, dict):
                state = state["state"]
            return {
                "answers": {
                    "ready": {"type": "predicate", "probability": probability(state)}
                }
            }

        return ReplayDecisionJudge(replay)

    def post(request, timeout):
        body = json.loads(request.data)
        return {
            "answers": [
                {"type": "predicate", "probability": probability(body["input"])}
            ]
        }

    monkeypatch.setattr(client, "_post", post)
    return HttpDecisionJudge.for_pack(_endpoint())


def test_judges_share_one_batch_and_record_contract(judge):
    judge.enforce_privacy({"questions": QUESTIONS}, [{"state": "ready"}])
    one = judge.evaluate_one(QUESTIONS, "ready")
    assert one["answers"]["ready"]["probability"] == 0.9
    record = judge.evaluate_record(QUESTIONS, {"id": "pack-1", "state": "waiting"})
    assert record["answers"]["ready"]["probability"] == 0.1
    batch = judge.evaluate_batch(QUESTIONS, iter(("waiting", "invalid", "ready")))
    assert [row["ok"] for row in batch] == [True, False, True]
    assert [row["answers"]["ready"]["probability"] for row in batch if row["ok"]] == [
        0.1,
        0.9,
    ]
    assert batch[1]["error"] == "invalid input"


@pytest.mark.parametrize(
    ("rubric", "records"),
    [
        ({"privacy_scope": "local_only"}, [{"state": "ready"}]),
        ({"questions": [{"local_only": True}]}, [{"state": "ready"}]),
        ({"questions": QUESTIONS}, [{"state": '{"privacy_scope":"local_only"}'}]),
    ],
)
def test_only_local_judges_accept_private_inputs(monkeypatch, rubric, records):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with pytest.raises(ValueError, match="local_only data require a direct loopback"):
        HttpDecisionJudge(_endpoint()).enforce_privacy(rubric, iter(records))
    HttpDecisionJudge(_endpoint("http://127.0.0.1:9000/v1")).enforce_privacy(
        rubric, iter(records)
    )
    ReplayDecisionJudge.from_field("prediction").enforce_privacy(rubric, iter(records))


def test_endpoint_flags_register_types_and_validate_cache_pair():
    spec = EndpointCliSpec("rubric-judge", include_cache="backend")
    parser = argparse.ArgumentParser()
    spec.add_arguments(parser)
    args = parser.parse_args(
        [
            "--provider",
            "openai",
            "--base-url",
            "http://localhost:9000/v1",
            "--model",
            "fixture",
            "--api",
            "decisions",
            "--effort",
            "low",
            "--workers",
            "2",
            "--max-rps",
            "1.5",
            "--cache-dir",
            "predictions.db",
            "--cache-backend",
            "sqlite",
        ]
    )
    assert (args.provider, args.base_url, args.model, args.api, args.effort) == (
        "openai",
        "http://localhost:9000/v1",
        "fixture",
        "decisions",
        "low",
    )
    assert (args.workers, args.max_rps) == (2, 1.5)
    assert spec.cache_options(args) == {
        "cache_dir": Path("predictions.db"),
        "cache_backend": "sqlite",
    }

    with pytest.raises(ValueError, match="--cache-backend requires --cache-dir"):
        spec.cache_options(parser.parse_args(["--cache-backend", "sqlite"]))


@pytest.fixture
def isolated_endpoint_config(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in tuple(os.environ):
        if name.startswith("HOA_"):
            monkeypatch.delenv(name)


def test_suppressed_tier_defaults_preserve_inherited_flags(isolated_endpoint_config):
    parser = argparse.ArgumentParser()
    DECIDE_ENDPOINT.add_arguments(parser)
    live = parser.add_subparsers(required=True).add_parser("cascade")
    live.add_argument("--live", action="store_true")
    LIVE_ENDPOINT.add_arguments(live)
    LIVE_ENDPOINT.add_arguments(live, tier="tier1")
    LIVE_ENDPOINT.add_arguments(live, tier="tier2")

    args = parser.parse_args(
        [
            "--base-url",
            "http://localhost:9000/v1",
            "--model",
            "inherited",
            "--max-rps",
            "0",
            "cascade",
            "--tier1-model",
            "first",
        ]
    )
    assert not hasattr(args, "tier2_model")
    first = LIVE_ENDPOINT.resolve_live(args, tier="tier1")
    second = LIVE_ENDPOINT.resolve_live(args, tier="tier2")
    assert (first.base_url, first.model, first.max_rps) == (
        "http://localhost:9000/v1",
        "first",
        None,
    )
    assert (second.base_url, second.model, second.max_rps) == (
        "http://localhost:9000/v1",
        "inherited",
        None,
    )


def test_skill_specs_resolve_their_own_endpoint_scope(
    isolated_endpoint_config, monkeypatch
):
    monkeypatch.setenv("HOA_DECISION_BASE_URL", "http://localhost:9000/v1")
    monkeypatch.setenv("HOA_DECISION_MODEL", "shared-model")
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_BASE_URL", "http://localhost:9001/v1")
    monkeypatch.setenv("HOA_RUBRIC_JUDGE_MODEL", "judge-model")
    args = argparse.Namespace()

    for spec in (DECIDE_ENDPOINT, HILLCLIMB_ENDPOINT):
        endpoint = spec.resolve(args)
        assert (endpoint.base_url, endpoint.model) == (
            "http://localhost:9001/v1",
            "judge-model",
        )

    monkeypatch.setenv("HOA_RUBRIC_TUNE_MODEL", "tuned-model")
    assert HILLCLIMB_ENDPOINT.resolve(args).model == "tuned-model"

    with pytest.raises(EndpointNotConfigured, match="HOA_MINE_BASE_URL"):
        MINE_ENDPOINT.resolve(args)
    monkeypatch.setenv("HOA_MINE_BASE_URL", "http://localhost:9002/v1")
    monkeypatch.setenv("HOA_MINE_MODEL", "mine-model")
    endpoint = MINE_ENDPOINT.resolve(args)
    assert (endpoint.base_url, endpoint.model) == (
        "http://localhost:9002/v1",
        "mine-model",
    )
