"""One synthetic Antigravity session read by mining, usage, and Mirror profile must agree."""

from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hoa_cli.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "agy-session"
TRANSCRIPT = (
    FIXTURE
    / "brain"
    / "example-conversation-0001"
    / ".system_generated"
    / "logs"
    / "transcript_full.jsonl"
)
# 4 PLANNER_RESPONSE records: fresh input 160, cache 1,700 (additive), output 55.
# The last tool result is CANCELED: an interruption, not a tool error.
TOKENS = {"input_tokens": 1860, "output_tokens": 55, "total_tokens": 1915}
FACTS = {"user_turns": 2, "tool_calls": 4, "tool_errors": 2}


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


def test_mining_usage_and_profile_agree_on_one_antigravity_session(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "extract"
    _run(["history", "extract", "--agy-root", str(FIXTURE), "--out-dir", str(out_dir)])
    skeletons = [
        json.loads(line)
        for line in (out_dir / "skeletons.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(skeletons) == 1
    mined = {key: skeletons[0][key] for key in FACTS}
    assert skeletons[0]["unsupported"] == [
        "unsupported: antigravity lacks subagent link"
    ]
    spans = (out_dir / "spans.jsonl").read_text(encoding="utf-8")
    assert "transcript_full.jsonl" in skeletons[0]["path"]

    usage = json.loads(
        _run(
            [
                "mirror",
                "analyze",
                "--data-origin",
                "synthetic",
                "--agy-root",
                str(FIXTURE),
                "--format",
                "json",
            ]
        )
    )
    [source] = usage["sources"]
    assert source["sessions"] == 1
    assert source["files"] == 1
    assert {key: usage["summary"]["tokens"][key] for key in TOKENS} == TOKENS
    assert source["unsupported"] == ["unsupported: antigravity lacks subagent link"]

    profile = json.loads(
        _run(
            [
                "mirror",
                "profile",
                "--data-origin",
                "synthetic",
                "--session",
                str(TRANSCRIPT),
                "--json",
            ]
        )
    )
    [session] = profile["proof"]["session_observations"]
    profiled = {key: session["metrics"][key] for key in FACTS}
    assert {key: session["metrics"][key] for key in TOKENS} == TOKENS

    assert mined == source["session_facts"] == profiled == FACTS
    # Every event-derived reference carries a file:line locator.
    for ref in session["evidence_refs"][1:]:
        assert ref["ref"].rpartition(":")[2].isdigit()
    # Order pairing: the second call on line 2 owns the failed result on line 4.
    assert "[L2->4 TOOL_ERR run_command(command)]" in spans
