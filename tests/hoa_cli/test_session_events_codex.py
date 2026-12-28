"""A synthetic Codex home read by mining, usage, and Mirror profile must agree."""

from __future__ import annotations

import io
import json
import os
import shutil
from collections.abc import Callable
from compression import zstd
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from hoa_cli.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "codex-session"
DAY = FIXTURE / "sessions" / "2026" / "12" / "01"
FACT_KEYS = ("user_turns", "tool_calls", "tool_errors")
# thread-old is a zstd pre-pagination rollout; thread-child is a subagent of thread-main whose
# rollout repeats thread-main's session_meta; state_5.sqlite holds tokens_used for thread-main.
THREADS: dict[str, dict] = {
    "thread-main": {
        "file": "rollout-2026-12-01T10-00-00-thread-main.jsonl",
        "facts": {"user_turns": 1, "tool_calls": 3, "tool_errors": 1},
        "parent": None,
        "tokens": 180,
    },
    "thread-child": {
        "file": "rollout-2026-12-01T10-05-00-thread-child.jsonl",
        "facts": {"user_turns": 0, "tool_calls": 1, "tool_errors": 0},
        "parent": "thread-main",
        "tokens": 36,
    },
    "thread-old": {
        "file": "rollout-2026-12-01T09-00-00-thread-old.jsonl.zst",
        "facts": {"user_turns": 1, "tool_calls": 1, "tool_errors": 1},
        "parent": None,
        "tokens": 84,
    },
}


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


def _usage(*flags: str) -> dict:
    report = json.loads(
        _run(
            [
                "mirror",
                "analyze",
                "--data-origin",
                "synthetic",
                *flags,
                "--format",
                "json",
            ]
        )
    )
    [source] = report["sources"]
    return {
        "source": source,
        "tokens": report["summary"]["tokens"],
        "tasks": report["tasks"],
    }


def test_mining_usage_and_profile_agree_on_a_codex_home(tmp_path: Path) -> None:
    _run(
        [
            "history",
            "extract",
            "--codex-root",
            str(FIXTURE),
            "--include-codex-subagents",
            "--out-dir",
            str(tmp_path),
        ]
    )
    lines = (tmp_path / "skeletons.jsonl").read_text(encoding="utf-8").splitlines()
    mined = {sk["id"].removeprefix("codex:"): sk for sk in map(json.loads, lines)}
    assert {tid: {k: sk[k] for k in FACT_KEYS} for tid, sk in mined.items()} == {
        tid: thread["facts"] for tid, thread in THREADS.items()
    }
    assert {tid: sk["parent_session"] for tid, sk in mined.items()} == {
        tid: thread["parent"] and f"codex:{thread['parent']}"
        for tid, thread in THREADS.items()
    }

    usage = _usage("--codex-root", str(FIXTURE))
    source = usage["source"]
    assert (source["sessions"], source["errors"]) == (len(THREADS), [])
    assert source["session_facts"] == {
        key: sum(thread["facts"][key] for thread in THREADS.values())
        for key in FACT_KEYS
    }
    # The thread store repeats thread-main's rollout usage; it is never added on top.
    assert usage["tokens"]["total_tokens"] == sum(t["tokens"] for t in THREADS.values())
    sessions = {sid for task in usage["tasks"] for sid in task["sessions"]}
    assert sessions == {f"codex:{tid}" for tid in THREADS}

    for tid, thread in THREADS.items():
        profile = json.loads(
            _run(
                [
                    "mirror",
                    "profile",
                    "--data-origin",
                    "synthetic",
                    "--session",
                    str(DAY / thread["file"]),
                    "--json",
                ]
            )
        )
        [session] = profile["proof"]["session_observations"]
        assert session["session_id"] == f"codex:{tid}"
        # The transcript's coverage lands on the same key as its usage.
        assert session["complete"] is True
        metrics = session["metrics"]
        assert {k: metrics[k] for k in FACT_KEYS} == thread["facts"]
        assert metrics["total_tokens"] == thread["tokens"]


def test_exec_stdout_capture_is_reported_unsupported(tmp_path: Path) -> None:
    capture = tmp_path / "codex" / "exec.jsonl"
    capture.parent.mkdir(parents=True)
    rows = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "turn.completed", "usage": {"input_tokens": 9, "output_tokens": 1}},
    ]
    capture.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    source = _usage("--codex-root", str(capture.parent))["source"]
    assert source["turns_total"] == 0
    assert source["unsupported"] == [
        "unsupported: codex exec stdout capture is not a session log"
    ]


def _mine(root: Path, out: Path) -> dict[str, dict]:
    _run(
        ["history", "extract", "--codex-root", str(root), "--include-codex-subagents"]
        + ["--out-dir", str(out)]
    )
    lines = (out / "skeletons.jsonl").read_text(encoding="utf-8").splitlines()
    return {sk["id"].removeprefix("codex:"): sk for sk in map(json.loads, lines)}


def _compress_main(day: Path, *, keep_plain: bool) -> None:
    plain = day / THREADS["thread-main"]["file"]
    plain.with_name(plain.name + ".zst").write_bytes(zstd.compress(plain.read_bytes()))
    if not keep_plain:
        plain.unlink()


def _legacy_mcp_error(day: Path) -> None:
    rows = [
        {"type": "session_meta", "payload": {"id": "thread-mcp", "cwd": "/work/demo"}},
        *(
            {"type": "response_item", "payload": payload}
            for payload in (
                {"type": "function_call", "call_id": "m1", "name": "mcp__docs__search"},
                {
                    "type": "function_call_output",
                    "call_id": "m1",
                    "output": json.dumps({"content": [], "isError": True}),
                },
            )
        ),
    ]
    (day / "rollout-2026-12-01T11-00-00-thread-mcp.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )


# Each case edits a copy of the fixture home; the expected facts are per mined thread.
EDITS: dict[str, tuple[Callable[[Path], object], dict[str, int]]] = {
    # Codex compresses in place: mid-way both files exist and the rollout counts once.
    "mid-compression": (lambda day: _compress_main(day, keep_plain=True), {}),
    # The thread store still names the .jsonl after compression.
    "index-names-old-path": (lambda day: _compress_main(day, keep_plain=False), {}),
    # A truncated .zst is skipped, not fatal.
    "corrupt-zstd": (
        lambda day: (
            day / "rollout-2026-12-01T12-00-00-thread-bad.jsonl.zst"
        ).write_bytes(b"\x28\xb5\x2f\xfd-truncated"),
        {},
    ),
    # A pre-pagination MCP output is a JSON string that reports isError.
    "legacy-mcp-error": (_legacy_mcp_error, {"thread-mcp": 1}),
}


@pytest.mark.parametrize("case", sorted(EDITS))
def test_rollout_edge_cases_keep_consumers_in_agreement(
    tmp_path: Path, case: str
) -> None:
    home = tmp_path / "home"
    shutil.copytree(FIXTURE, home)
    edit, extra_errors = EDITS[case]
    edit(home / DAY.relative_to(FIXTURE))
    expected = {
        tid: t["facts"]["tool_errors"] for tid, t in THREADS.items()
    } | extra_errors

    mined = _mine(home, tmp_path / "out")
    assert {tid: sk["tool_errors"] for tid, sk in mined.items()} == expected
    source = _usage("--codex-root", str(home))["source"]
    assert source["session_facts"]["tool_errors"] == sum(expected.values())
    assert source["sessions"] == len(expected)
