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
    mined = {
        sk["id"].removeprefix(f"{fmt}:project:").replace(":", "/"): sk
        for sk in skeletons
    }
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
