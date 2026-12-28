"""Synthetic OMP and Pi sessions read by mining, usage, and Mirror profile must agree."""

from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from hoa_cli.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "omp-pi-session"
FACT_KEYS = ("user_turns", "tool_calls", "tool_errors")
# Per format: main (inactive branch included), fork (copied prefix excluded), OMP subagent.
EXPECTED = {
    "omp": {
        "main": {"user_turns": 1, "tool_calls": 3, "tool_errors": 2},
        "fork": {"user_turns": 1, "tool_calls": 1, "tool_errors": 0},
        "main/worker": {"user_turns": 1, "tool_calls": 1, "tool_errors": 0},
    },
    "pi": {
        "main": {"user_turns": 2, "tool_calls": 3, "tool_errors": 2},
        "fork": {"user_turns": 1, "tool_calls": 1, "tool_errors": 0},
    },
}
# main: 3 assistant turns x 170 + side usage 34; fork: 1 turn of its own; OMP worker: 1 turn.
TOKENS = {"omp": 544 + 170 + 170, "pi": 544 + 170}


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


@pytest.mark.parametrize("fmt", ["omp", "pi"])
def test_mining_usage_and_profile_agree_on_omp_and_pi_sessions(
    tmp_path: Path, fmt: str
) -> None:
    root = FIXTURE / fmt
    expected = EXPECTED[fmt]

    _run(["history", "extract", f"--{fmt}-root", str(root), "--out-dir", str(tmp_path)])
    skeletons = [
        json.loads(line)
        for line in (tmp_path / "skeletons.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    names = {f"{fmt}:{fmt}-{name.rpartition('/')[2]}": name for name in expected}
    mined = {names[sk["id"]]: sk for sk in skeletons}
    assert {
        name: {k: sk[k] for k in FACT_KEYS} for name, sk in mined.items()
    } == expected
    assert {name: sk["is_subagent"] for name, sk in mined.items()} == {
        name: "/" in name for name in expected
    }

    usage = json.loads(
        _run(
            [
                "mirror",
                "analyze",
                "--data-origin",
                "synthetic",
                f"--{fmt}-root",
                str(root),
                "--format",
                "json",
            ]
        )
    )
    [source] = usage["sources"]
    assert source["sessions"] == len(expected)
    assert source["session_facts"] == {
        key: sum(facts[key] for facts in expected.values()) for key in FACT_KEYS
    }
    assert usage["summary"]["tokens"]["total_tokens"] == TOKENS[fmt]
    assert (
        usage["summary"]["tokens"]["reasoning_tokens"] == 5
    )  # inside output, not added

    for name, facts in expected.items():
        profile = json.loads(
            _run(
                [
                    "mirror",
                    "profile",
                    "--data-origin",
                    "synthetic",
                    "--session",
                    str(root / "project" / f"{name}.jsonl"),
                    "--json",
                ]
            )
        )
        [session] = profile["proof"]["session_observations"]
        # One identity in all three consumers: the mined key is the profile's key.
        assert session["session_id"] == mined[name]["id"]
        assert {k: session["metrics"][k] for k in FACT_KEYS} == facts
        # The same failed command on two branches of one tree is not a retry.
        assert profile["proof"]["signals"] == []


def test_stdout_capture_is_reported_unsupported(tmp_path: Path) -> None:
    capture = tmp_path / "omp" / "project" / "run.jsonl"
    capture.parent.mkdir(parents=True)
    capture.write_text(
        json.dumps(
            {
                "type": "message_end",
                "message": {"role": "assistant", "usage": {"input": 9, "output": 1}},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    usage = json.loads(
        _run(
            [
                "mirror",
                "analyze",
                "--data-origin",
                "synthetic",
                "--omp-root",
                str(tmp_path / "omp"),
                "--format",
                "json",
            ]
        )
    )
    [source] = usage["sources"]
    assert source["turns_total"] == 0
    assert source["unsupported"] == [
        "unsupported: omp stdout capture is not a session log"
    ]


def _entry(
    entry_id: str, parent: str | None, message: dict | None = None, **row
) -> dict:
    record = {"type": "message", "id": entry_id, "parentId": parent}
    record["timestamp"] = f"2026-12-01T11:00:{len(entry_id):02d}Z"
    if message is not None:
        record["message"] = message
    record.update(row)
    return record


def _call(call_id: str) -> dict:
    return {
        "role": "assistant",
        "provider": "example",
        "model": "example-model",
        "content": [
            {
                "type": "toolCall",
                "id": call_id,
                "name": "bash",
                "arguments": {"command": "pytest"},
            }
        ],
        "usage": {"input": 1, "output": 1},
        "stopReason": "toolUse",
    }


def _failed(call_id: str) -> dict:
    return {
        "role": "toolResult",
        "toolCallId": call_id,
        "toolName": "bash",
        "content": [],
        "isError": True,
    }


def _signals(path: Path) -> list[dict]:
    profile = json.loads(
        _run(
            [
                "mirror",
                "profile",
                "--data-origin",
                "synthetic",
                "--session",
                str(path),
                "--json",
            ]
        )
    )
    return profile["proof"]["signals"]


def test_retry_across_a_usage_journal_entry_is_one_signal_and_a_fork_does_not_repeat_it(
    tmp_path: Path,
) -> None:
    project = tmp_path / "omp" / "project"
    project.mkdir(parents=True)
    rows = [
        {"type": "session", "version": 3, "id": "main-id"},
        _entry("a1", None, _call("c1")),
        _entry("r1", "a1", _failed("c1")),
        {
            "type": "model_usage",
            "id": "u1",
            "parentId": "r1",
            "timestamp": "2026-12-01T11:01:00Z",
            "usage": {"input": 3, "output": 1},
        },
        _entry("a2", "r1", _call("c2")),
        _entry("r2x", "a2", _failed("c2")),
    ]
    main = project / "main.jsonl"
    main.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    fork = project / "fork.jsonl"
    fork.write_text(
        "".join(
            json.dumps(row) + "\n"
            for row in [
                {
                    "type": "session",
                    "version": 3,
                    "id": "fork-id",
                    "parentSession": "main.jsonl",
                },
                *rows[1:],
            ]
        ),
        encoding="utf-8",
    )
    [signal] = _signals(main)
    assert signal["kind"] == "waste"
    assert _signals(fork) == []
