"""One synthetic Claude Code session with subagents read by mining, usage, and Mirror profile."""

from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hoa_cli.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "claude-session"
SESSION = "example-session-0001"
FACT_KEYS = ("user_turns", "tool_calls", "tool_errors")
# Main: 1 typed prompt + 1 queued command; task notifications, compaction summaries, local
# commands, and interrupt markers are not user turns. The <synthetic> model is not a model.
EXPECTED = {
    SESSION: ({"user_turns": 2, "tool_calls": 3, "tool_errors": 1}, None),
    f"{SESSION}:agent:plain1": (
        {"user_turns": 1, "tool_calls": 1, "tool_errors": 0},
        SESSION,
    ),
    f"{SESSION}:agent:deep2": (
        {"user_turns": 1, "tool_calls": 1, "tool_errors": 1},
        f"{SESSION}:agent:plain1",
    ),
    f"{SESSION}:agent:flow1": (
        {"user_turns": 1, "tool_calls": 0, "tool_errors": 0},
        SESSION,
    ),
}
FILES = {
    SESSION: f"{SESSION}.jsonl",
    f"{SESSION}:agent:plain1": f"{SESSION}/subagents/agent-plain1.jsonl",
    f"{SESSION}:agent:deep2": f"{SESSION}/subagents/agent-deep2.jsonl",
    f"{SESSION}:agent:flow1": f"{SESSION}/subagents/workflows/wf_example0001/agent-flow1.jsonl",
}
# Last record per message.id: main 3 x 430 (the streamed msg_1 copy is dropped, the
# <synthetic> error turn has zero usage), subagents 3 x 430.
TOTAL_TOKENS = 6 * 430


def _run(argv: list[str]) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOA_")}
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.dict(os.environ, env, clear=True),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        status = main(argv)
    assert status == 0, err.getvalue()
    return out.getvalue()


def test_mining_usage_and_profile_agree_on_a_session_and_its_subagents(
    tmp_path: Path,
) -> None:
    _run(
        [
            "history",
            "extract",
            "--claude-root",
            str(FIXTURE),
            "--out-dir",
            str(tmp_path),
        ]
    )
    mined = {
        (sk := json.loads(line))["id"].removeprefix("claude:project:"): sk
        for line in (tmp_path / "skeletons.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    }
    assert {sid: {k: sk[k] for k in FACT_KEYS} for sid, sk in mined.items()} == {
        sid: facts for sid, (facts, _) in EXPECTED.items()
    }
    assert {sid: sk["parent_session"] for sid, sk in mined.items()} == {
        sid: parent and f"claude:project:{parent}"
        for sid, (_, parent) in EXPECTED.items()
    }
    assert {model for sk in mined.values() for model in sk["models"]} == {
        "example-model"
    }

    usage = json.loads(
        _run(
            [
                "mirror",
                "analyze",
                "--data-origin",
                "synthetic",
                "--claude-root",
                str(FIXTURE),
                "--format",
                "json",
            ]
        )
    )
    [source] = usage["sources"]
    assert source["sessions"] == len(EXPECTED)
    assert source["session_facts"] == {
        key: sum(facts[key] for facts, _ in EXPECTED.values()) for key in FACT_KEYS
    }
    assert usage["summary"]["tokens"]["total_tokens"] == TOTAL_TOKENS

    for sid, (facts, _) in EXPECTED.items():
        profile = json.loads(
            _run(
                [
                    "mirror",
                    "profile",
                    "--data-origin",
                    "synthetic",
                    "--session",
                    str(FIXTURE / "project" / FILES[sid]),
                    "--json",
                ]
            )
        )
        [session] = profile["proof"]["session_observations"]
        assert session["session_id"] == sid
        assert {k: session["metrics"][k] for k in FACT_KEYS} == facts


def test_an_api_error_stub_does_not_make_session_spend_unknown(tmp_path: Path) -> None:
    rows = [
        {
            "type": "assistant",
            "sessionId": "s1",
            "message": {
                "id": "m1",
                "model": "example-model",
                "provider": "acme",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        },
        {
            "type": "assistant",
            "sessionId": "s1",
            "isApiErrorMessage": True,
            "message": {
                "id": "m2",
                "model": "<synthetic>",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        },
    ]
    session = tmp_path / "project" / "s1.jsonl"
    session.parent.mkdir()
    session.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    rates = tmp_path / "rates.json"
    rates.write_text(
        json.dumps(
            {
                "schema_version": "hoa.mirror.rates.v1",
                "source": "fixture",
                "effective_date": "2026-12-01",
                "currency": "USD",
                "unit": "per_million_tokens",
                "models": {"acme/example-model": {"input": 1.0, "output": 1.0}},
            }
        ),
        encoding="utf-8",
    )
    report = json.loads(
        _run(
            [
                "mirror",
                "analyze",
                "--data-origin",
                "synthetic",
                "--claude-root",
                str(tmp_path),
                "--rates-file",
                str(rates),
                "--format",
                "json",
            ]
        )
    )
    assert report["summary"]["cost"]["total_usd"] is not None
