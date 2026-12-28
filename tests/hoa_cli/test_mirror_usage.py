"""Usage parsers, token normalization, snapshot dedup, coverage, and GDD attribution."""

from __future__ import annotations

import io
import json
import os
import sqlite3
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from hoa_cli.cli import main

RATES = {
    "schema_version": "hoa.mirror.rates.v1",
    "source": "fixture-rates",
    "effective_date": "2026-12-21",
    "currency": "USD",
    "unit": "per_million_tokens",
    "models": {
        "acme/fixture-model": {
            "input": 1.0,
            "output": 2.0,
            "cache_read": 0.1,
            "cache_write": 0.5,
        },
    },
}


def _run(argv: list[str], *, expected: int = 0) -> tuple[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOA_")}
    env["XDG_CONFIG_HOME"] = os.environ.get("XDG_CONFIG_HOME", "")
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.dict(os.environ, env, clear=True),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        status = main(argv)
    assert status == expected, err.getvalue()
    return out.getvalue(), err.getvalue()


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def _agy_transcript(root: Path, conversation: str) -> Path:
    return (
        root
        / "brain"
        / conversation
        / ".system_generated"
        / "logs"
        / "transcript_full.jsonl"
    )


def _write_rates(tmp: Path) -> Path:
    path = tmp / "rates.json"
    path.write_text(json.dumps(RATES), encoding="utf-8")
    return path


def _analyze(tmp: Path, *flags: str) -> dict:
    out, _ = _run(
        [
            "mirror",
            "analyze",
            "--data-origin",
            "synthetic",
            *flags,
            "--rates-file",
            str(_write_rates(tmp)),
            "--format",
            "json",
        ]
    )
    return json.loads(out)


def test_omp_pi_usage_normalization_and_subagent_worker_attribution(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    root.mkdir()
    _write_jsonl(
        root / "omp" / "project" / "parent.jsonl",
        [
            {
                "type": "session",
                "id": "omp-parent",
                "task_id": "task-1",
                "role": "parent",
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "latency_ms": 12.5,
                    "usage": {
                        "input": 100,
                        "output": 50,
                        "cacheRead": 30,
                        "cacheWrite": 10,
                        "reasoning": 5,
                        "totalTokens": 190,
                    },
                },
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input": 10, "output": 5},
                },
            },
        ],
    )
    _write_jsonl(
        root / "omp" / "project" / "parent" / "subagent.jsonl",
        [
            {
                "type": "session",
                "id": "omp-worker",
                "parentSession": "omp-parent",
                "role": "worker",
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input": 20, "output": 10, "cacheRead": 5},
                },
            },
        ],
    )
    _write_jsonl(
        root / "pi" / "project" / "pi-session.jsonl",
        [
            {"type": "session", "id": "pi-1", "task_id": "task-pi"},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {
                        "input": 40,
                        "output": 15,
                        "cacheRead": 10,
                        "cacheWrite": 5,
                    },
                },
            },
        ],
    )
    report = _analyze(tmp_path, "--logs-root", str(root))
    assert report["data_origin"] == "synthetic"
    assert report["token_schema"]["total_tokens"].startswith(
        "input_tokens + output_tokens"
    )
    summary = report["summary"]
    # OMP parent: input 100+30+10=140, output 50, total 190; second turn 10/5; worker 25/10; Pi 55/15.
    assert summary["tokens"] == {
        "input_tokens": 140 + 10 + 25 + 55,
        "output_tokens": 50 + 5 + 10 + 15,
        "cache_read_tokens": 30 + 5 + 10,
        "cache_write_tokens": 10 + 5,
        "reasoning_tokens": 5,
        "total_tokens": 190 + 15 + 35 + 70,
    }
    assert summary["coverage"] == {"turns_pct": 100.0, "sessions_pct": 100.0}
    assert summary["turns_total"] == 4
    assert summary["turns_with_usage"] == 4
    assert summary["latency_ms"]["records_with_latency"] == 1
    assert summary["latency_ms"]["total_ms"] == pytest.approx(12.5)
    task = next(t for t in report["tasks"] if t["task_id"] == "task-1")
    assert task["roles"]["parent"]["tokens"]["total_tokens"] == 205
    assert task["roles"]["worker"]["tokens"]["total_tokens"] == 35
    assert task["tokens"]["total_tokens"] == 240
    assert task["cost"]["priced"]["records"] == 3
    pi_task = next(t for t in report["tasks"] if t["task_id"] == "task-pi")
    assert pi_task["roles"]["parent"]["tokens"] == {
        "input_tokens": 55,
        "output_tokens": 15,
        "cache_read_tokens": 10,
        "cache_write_tokens": 5,
        "reasoning_tokens": None,
        "total_tokens": 70,
    }


def test_claude_cache_subsets_not_double_counted_and_result_fallback(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    _write_jsonl(
        root / "claude" / "project" / "c1.jsonl",
        [
            {
                "type": "assistant",
                "session_id": "claude-1",
                "task_id": "task-claude",
                "message": {
                    "role": "assistant",
                    "model": "fixture-model",
                    "provider": "acme",
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 30,
                        "cache_read_input_tokens": 20,
                        "cache_creation_input_tokens": 5,
                        "reasoning_tokens": 4,
                    },
                    "latency_ms": 7.5,
                },
            },
            {
                "type": "result",
                "subtype": "success",
                "session_id": "claude-1",
                "total_cost_usd": 99.0,
                "usage": {
                    "input_tokens": 999,
                    "output_tokens": 999,
                    "cache_read_input_tokens": 999,
                    "cache_creation_input_tokens": 999,
                },
            },
        ],
    )
    report = _analyze(tmp_path, "--logs-root", str(root))
    assert report["summary"]["tokens"] == {
        "input_tokens": 35,
        "output_tokens": 30,
        "cache_read_tokens": 20,
        "cache_write_tokens": 5,
        "reasoning_tokens": 4,
        "total_tokens": 65,
    }
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(
        (10 * 1.0 + 20 * 0.1 + 5 * 0.5 + 30 * 2.0) / 1e6
    )
    assert report["sources"][0]["snapshot_modes"] == {
        "delta": 1,
        "cumulative_deduped": 0,
    }

    # A session with only a result aggregate uses it once as cumulative_deduped.
    only_result = tmp_path / "result_only"
    _write_jsonl(
        only_result / "claude" / "project" / "r1.jsonl",
        [
            {
                "type": "system",
                "subtype": "init",
                "session_id": "claude-r",
                "model": "fixture-model",
                "provider": "acme",
            },
            {
                "type": "result",
                "subtype": "success",
                "session_id": "claude-r",
                "usage": {
                    "input_tokens": 4,
                    "cache_read_input_tokens": 6,
                    "cache_creation_input_tokens": 10,
                    "output_tokens": 2,
                },
            },
        ],
    )
    result_report = _analyze(tmp_path, "--logs-root", str(only_result))
    assert result_report["summary"]["tokens"] == {
        "input_tokens": 20,
        "output_tokens": 2,
        "cache_read_tokens": 6,
        "cache_write_tokens": 10,
        "reasoning_tokens": None,
        "total_tokens": 22,
    }
    assert result_report["sources"][0]["snapshot_modes"] == {
        "delta": 0,
        "cumulative_deduped": 1,
    }


def test_codex_cumulative_snapshot_keeps_later_deltas_and_sqlite(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    root.mkdir()
    # Cumulative snapshots must not be summed: only the final snapshot counts.
    _write_jsonl(
        root / "codex" / "rollout-cumulative.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {
                    "id": "cum-1",
                    "task_id": "task-cum",
                    "model": "fixture-model",
                    "model_provider": "acme",
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 20,
                            "output_tokens": 30,
                            "reasoning_output_tokens": 10,
                            "total_tokens": 130,
                        }
                    },
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 150,
                            "cached_input_tokens": 30,
                            "output_tokens": 40,
                            "reasoning_output_tokens": 15,
                            "total_tokens": 190,
                        }
                    },
                },
            },
        ],
    )
    # A running checkpoint covers earlier activity, not the later deltas.
    _write_jsonl(
        root / "codex" / "rollout-delta.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {
                    "id": "delta-1",
                    "task_id": "task-delta",
                    "model": "fixture-model",
                    "model_provider": "acme",
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {"input_tokens": 90, "output_tokens": 90}
                    },
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 10,
                            "cached_input_tokens": 2,
                            "output_tokens": 5,
                            "reasoning_output_tokens": 1,
                        }
                    },
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 20,
                            "cached_input_tokens": 4,
                            "output_tokens": 6,
                        }
                    },
                },
            },
        ],
    )
    # Codex CLI JSON stream delta with inclusive OpenAI token buckets.
    _write_jsonl(
        root / "codex" / "stream.jsonl",
        [
            {
                "type": "turn.completed",
                "model": "fixture-model",
                "model_provider": "acme",
                "task_id": "task-stream",
                "usage": {
                    "input_tokens": 1000,
                    "cached_input_tokens": 400,
                    "cache_write_input_tokens": 100,
                    "output_tokens": 200,
                    "reasoning_output_tokens": 80,
                },
            }
        ],
    )
    # SQLite state: thread with tokens_used only, and one duplicated rollout thread that must be skipped.
    codex_dir = root / "codex"
    with closing(sqlite3.connect(codex_dir / "state_5.sqlite")) as db:
        db.execute(
            "CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT, "
            "model TEXT, model_provider TEXT, tokens_used INTEGER)"
        )
        db.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("sql-1", "/work/demo", "", "cli", "default", "fixture-model", "acme", 500),
        )
        db.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "cum-1",
                "/work/demo",
                str(codex_dir / "rollout-cumulative.jsonl"),
                "cli",
                "default",
                "fixture-model",
                "acme",
                999,
            ),
        )
        db.commit()
    report = _analyze(tmp_path, "--logs-root", str(root))
    # Cumulative final snapshot: input 150, output 40, cache_read 30, reasoning 15, total 190 (not 320).
    cum_task = next(t for t in report["tasks"] if t["task_id"] == "task-cum")
    assert cum_task["tokens"] == {
        "input_tokens": 150,
        "output_tokens": 40,
        "cache_read_tokens": 30,
        "cache_write_tokens": None,
        "reasoning_tokens": 15,
        "total_tokens": 190,
    }
    assert cum_task["coverage"]["turns_total"] == 1
    # The checkpoint's 90/90 plus later deltas 10/5 and 20/6.
    delta_task = next(t for t in report["tasks"] if t["task_id"] == "task-delta")
    assert delta_task["tokens"] == {
        "input_tokens": 120,
        "output_tokens": 101,
        "cache_read_tokens": 6,
        "cache_write_tokens": None,
        "reasoning_tokens": 1,
        "total_tokens": 221,
    }
    assert delta_task["coverage"]["turns_total"] == 3
    # OpenAI inclusive stream: total = input + output = 1200 (not 1780).
    stream_task = next(t for t in report["tasks"] if t["task_id"] == "task-stream")
    assert stream_task["tokens"] == {
        "input_tokens": 1000,
        "output_tokens": 200,
        "cache_read_tokens": 400,
        "cache_write_tokens": 100,
        "reasoning_tokens": 80,
        "total_tokens": 1200,
    }
    # SQLite total-only record is kept (input/output null), duplicated rollout thread skipped.
    tasks_by_id = {t["task_id"]: t for t in report["tasks"]}
    assert "task-cum" in tasks_by_id
    sqlite_tasks = [t for t in report["tasks"] if "sql-1" in t["sessions"]]
    assert len(sqlite_tasks) == 1
    assert sqlite_tasks[0]["tokens"]["input_tokens"] is None
    assert sqlite_tasks[0]["tokens"]["total_tokens"] == 500
    assert sqlite_tasks[0]["coverage"]["turns_with_usage"] == 1
    assert sqlite_tasks[0]["cost"]["provenance"] == "unknown"
    assert sqlite_tasks[0]["cost"]["total_usd"] is None


def test_codex_duplicate_legacy_snapshots_do_not_repeat_the_last_delta(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    delta = {
        "input_tokens": 100,
        "cached_input_tokens": 25,
        "output_tokens": 20,
        "reasoning_output_tokens": 8,
        "total_tokens": 120,
    }
    rows = [{"type": "session_meta", "payload": {"id": "legacy-thread"}}]
    for multiplier in (1, 1, 2, 2):
        rows.append(
            {
                "timestamp": f"2026-01-01T00:00:{len(rows):02}Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": delta,
                        "total_token_usage": {
                            key: n * multiplier for key, n in delta.items()
                        },
                    },
                },
            }
        )
    _write_jsonl(root / "rollout-legacy.jsonl", rows)

    report = _analyze(tmp_path, "--codex-root", str(root))
    assert report["summary"]["turns_total"] == 2
    assert report["summary"]["tokens"]["total_tokens"] == 240
    assert report["summary"]["tokens"]["cache_read_tokens"] == 50
    assert report["summary"]["tokens"]["reasoning_tokens"] == 16


@pytest.mark.parametrize("delta_before_checkpoint", [False, True])
@pytest.mark.parametrize("count_at", ["info", "payload", "row"])
def test_codex_checkpoint_registers_turn_count_without_replaying_its_delta(
    tmp_path: Path, delta_before_checkpoint: bool, count_at: str
) -> None:
    root = tmp_path / "codex"

    def update(
        turn_count: int, input_tokens: int, *, cumulative: int | None = None
    ) -> dict:
        info = {
            "last_token_usage": {"input_tokens": input_tokens, "output_tokens": 10},
        }
        if cumulative is not None:
            info["total_token_usage"] = {
                "input_tokens": cumulative,
                "output_tokens": 20,
            }
        payload = {"type": "token_count", "info": info}
        row = {"type": "event_msg", "payload": payload}
        {"info": info, "payload": payload, "row": row}[count_at]["turn_count"] = (
            turn_count
        )
        return row

    rows = [
        {"type": "session_meta", "payload": {"id": "legacy-thread"}},
        update(1, 100),
    ]
    if delta_before_checkpoint:
        rows.append(update(2, 50))
    rows.extend([update(2, 50, cumulative=150), update(2, 50), update(3, 20)])
    _write_jsonl(root / "rollout-legacy.jsonl", rows)

    summary = _analyze(tmp_path, "--codex-root", str(root))["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 3
    assert summary["tokens"]["input_tokens"] == 170
    assert summary["tokens"]["total_tokens"] == 200


@pytest.mark.parametrize("separate_roots", [False, True])
@pytest.mark.parametrize("failed_turn", [False, True])
def test_codex_response_records_and_exec_stream_are_one_thread(
    tmp_path: Path, separate_roots: bool, failed_turn: bool
) -> None:
    root = tmp_path / "codex"
    exec_root = tmp_path / "codex-exec" if separate_roots else root
    usage = {"input_tokens": 130, "cached_input_tokens": 40, "output_tokens": 20}
    response = {
        "type": "token_usage_record",
        "payload": {
            "thread_id": "shared-thread",
            "session_id": "process-session",
            "turn_id": "turn-1",
            "root_turn_id": "turn-1",
            "response_id": "response-1",
            "model": "fixture-model",
            "usage": usage,
            "turn_token_usage": usage,
            "thread_token_usage": usage,
        },
    }
    _write_jsonl(
        root / "rollout-shared.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {"id": "shared-thread", "model_provider": "acme"},
            },
            response,
            response,
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": usage,
                        "total_token_usage": {"input_tokens": 240, "output_tokens": 50},
                    },
                },
            },
        ],
    )
    _write_jsonl(
        exec_root / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": "shared-thread"},
            {"type": "turn.started"},
            {"type": "turn.completed", "usage": usage, "task_id": "shared-task"},
        ]
        + ([{"type": "turn.started"}, {"type": "turn.failed"}] if failed_turn else []),
    )
    _write_jsonl(
        exec_root / "other-exec.jsonl",
        [
            {"type": "thread.started", "thread_id": "other-thread"},
            {"type": "turn.completed", "usage": usage},
        ],
    )

    flags = ["--codex-root", str(root)]
    if separate_roots:
        flags.extend(["--codex-root", str(exec_root)])
    report = _analyze(tmp_path, *flags)
    assert report["summary"]["turns_total"] == (3 if failed_turn else 2)
    assert report["summary"]["tokens"]["total_tokens"] == 300
    shared = next(task for task in report["tasks"] if task["task_id"] == "shared-task")
    assert shared["sessions"] == ["shared-thread"]
    assert shared["tokens"]["total_tokens"] == 150
    assert shared["cost"]["priced"]["records"] == 1
    assert shared["coverage"]["pct"] == (50.0 if failed_turn else 100.0)
    if failed_turn:
        assert shared["cost"]["total_usd"] is None


@pytest.mark.parametrize(
    ("first_input", "first_output", "expected_total", "complete"),
    [
        (100, 20, 180, True),
        (120, 20, 200, True),
        (90, 20, 180, False),
        (120, 10, 190, False),
    ],
)
def test_codex_mixed_rollout_is_not_added_to_identified_stream_usage(
    tmp_path: Path,
    first_input: int,
    first_output: int,
    expected_total: int,
    complete: bool,
) -> None:
    root = tmp_path / "codex"
    second = {"input_tokens": 50, "output_tokens": 10}
    _write_jsonl(
        root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"input_tokens": 100, "output_tokens": 20}
                    },
                },
            },
            {
                "type": "token_usage_record",
                "payload": {"response_id": "r2", "usage": second},
            },
        ],
    )
    _write_jsonl(
        root / "exec.jsonl",
        [
            {
                "type": "thread.started",
                "thread_id": "shared-thread",
                "model_provider": "acme",
                "model": "fixture-model",
            },
            {
                "type": "turn.completed",
                "response_id": "r1",
                "usage": {"input_tokens": first_input, "output_tokens": first_output},
            },
            {"type": "turn.completed", "response_id": "r2", "usage": second},
        ],
    )

    report = _analyze(tmp_path, "--codex-root", str(root))
    summary = report["summary"]
    assert summary["tokens"]["total_tokens"] == expected_total
    assert summary["turns_total"] == summary["turns_with_usage"] == 2
    assert summary["coverage"]["turns_pct"] == (100.0 if complete else None)
    assert summary["cost"]["complete"] is complete
    assert (
        any("ambiguous" in error for error in report["sources"][0]["errors"])
        is not complete
    )


@pytest.mark.parametrize(
    ("conflict", "override"),
    [
        (None, None),
        ("cache_read_tokens", 0),
        ("cache_write_tokens", 1),
        ("reasoning_tokens", 5),
    ],
)
def test_codex_dual_views_merge_subsets_of_the_same_response(
    tmp_path: Path, conflict: str | None, override: int | None
) -> None:
    rollout_root, exec_root = tmp_path / "rollout", tmp_path / "exec"
    second = {"input_tokens": 50, "output_tokens": 10}
    subsets = {"cache_read_tokens": 40, "cache_write_tokens": 0, "reasoning_tokens": 4}
    _write_jsonl(
        rollout_root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {
                "type": "token_usage_record",
                "payload": {"response_id": "r2", "usage": {**second, **subsets}},
            },
        ],
    )
    exec_second = {**second, "cache_read_tokens": None}
    if conflict is not None:
        exec_second[conflict] = override
    _write_jsonl(
        exec_root / "exec.jsonl",
        [
            {
                "type": "thread.started",
                "thread_id": "shared-thread",
                "model_provider": "acme",
                "model": "fixture-model",
            },
            {
                "type": "response.completed",
                "response_id": "r1",
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
            {"type": "response.completed", "response_id": "r2", "usage": exec_second},
        ],
    )

    report = _analyze(
        tmp_path, "--codex-root", str(rollout_root), "--codex-root", str(exec_root)
    )
    summary = report["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 2
    assert summary["tokens"]["total_tokens"] == 180
    if conflict is None:
        for field, count in subsets.items():
            assert summary["tokens"][field] == count
        assert summary["coverage"]["turns_pct"] == 100.0
        assert summary["cost"]["total_usd"] == pytest.approx(0.000174)
    else:
        assert summary["coverage"]["turns_pct"] is None
        assert summary["cost"]["complete"] is False
        assert summary["cost"]["total_usd"] is None
        assert any(
            f"response 'r2' has conflicting {conflict}" in error
            for source in report["sources"]
            for error in source["errors"]
        )


@pytest.mark.parametrize(
    ("rollout_usage", "stream_usage", "conflicts"),
    [
        (
            {"input_tokens": 100, "output_tokens": 20},
            {"input_tokens": 90, "output_tokens": 30},
            ("input_tokens", "output_tokens"),
        ),
        (
            {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            {"input_tokens": 100, "output_tokens": 20, "total_tokens": 130},
            ("total_tokens",),
        ),
    ],
)
def test_codex_dual_views_report_conflicting_response_token_counts(
    tmp_path: Path, rollout_usage: dict, stream_usage: dict, conflicts: tuple[str, ...]
) -> None:
    root = tmp_path / "codex"
    _write_jsonl(
        root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {
                "type": "token_usage_record",
                "payload": {"response_id": "r1", "usage": rollout_usage},
            },
        ],
    )
    _write_jsonl(
        root / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": "shared-thread"},
            {
                "type": "response.completed",
                "response_id": "r1",
                "provider": "acme",
                "model": "fixture-model",
                "usage": stream_usage,
            },
        ],
    )

    report = _analyze(tmp_path, "--codex-root", str(root))
    summary = report["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert summary["tokens"]["total_tokens"] == 120
    assert summary["coverage"]["turns_pct"] is None
    assert summary["cost"]["total_usd"] is None
    errors = report["sources"][0]["errors"]
    for field in conflicts:
        assert any(
            f"response 'r1' has conflicting {field}" in error for error in errors
        )


@pytest.mark.parametrize("summary_cache_read", [40, 45])
def test_codex_turn_summary_uses_reconciled_response_fields(
    tmp_path: Path, summary_cache_read: int
) -> None:
    rollout_root, exec_root = tmp_path / "rollout", tmp_path / "exec"
    usage = {"input_tokens": 100, "output_tokens": 20}
    _write_jsonl(
        rollout_root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {
                "type": "token_usage_record",
                "payload": {
                    "response_id": "r1",
                    "usage": {**usage, "cache_read_tokens": 40},
                },
            },
        ],
    )
    _write_jsonl(
        exec_root / "exec.jsonl",
        [
            {
                "type": "thread.started",
                "thread_id": "shared-thread",
                "provider": "acme",
                "model": "fixture-model",
            },
            {"type": "turn.started"},
            {"type": "response.completed", "response_id": "r1", "usage": usage},
            {
                "type": "turn.completed",
                "usage": {**usage, "cache_read_tokens": summary_cache_read},
            },
            {"type": "turn.started"},
            {
                "type": "response.completed",
                "response_id": "r2",
                "usage": {**usage, "cache_read_tokens": 20},
            },
            {"type": "turn.completed"},
        ],
    )

    report = _analyze(
        tmp_path, "--codex-root", str(rollout_root), "--codex-root", str(exec_root)
    )
    summary = report["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 2
    assert summary["tokens"]["total_tokens"] == 240
    assert summary["tokens"]["cache_read_tokens"] == 60
    errors = {source["root"]: source["errors"] for source in report["sources"]}
    assert not errors[rollout_root.name]
    if summary_cache_read == 40:
        assert not errors[exec_root.name]
        assert summary["coverage"]["turns_pct"] == 100.0
        assert summary["cost"]["complete"] is True
    else:
        assert any(
            "unexplained delta of 5 tokens over observed responses (cache_read_tokens)"
            in error
            for error in errors[exec_root.name]
        )
        assert summary["coverage"]["turns_pct"] is None
        assert summary["cost"]["complete"] is False


@pytest.mark.parametrize(
    ("input_count", "output_count", "reported_total"),
    [(100, 20, None), (100, 20, 130), (0, 0, 5000)],
    ids=["complementary", "conflicting-total", "context-estimate"],
)
def test_codex_turn_summary_uses_complementary_response_counts(
    tmp_path: Path, input_count: int, output_count: int, reported_total: int | None
) -> None:
    rollout_root, exec_root = tmp_path / "rollout", tmp_path / "exec"
    rollout_usage = {"input_tokens": input_count}
    if reported_total is not None:
        rollout_usage["total_tokens"] = reported_total
    _write_jsonl(
        rollout_root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {
                "type": "token_usage_record",
                "payload": {"response_id": "r1", "usage": rollout_usage},
            },
        ],
    )
    _write_jsonl(
        exec_root / "exec.jsonl",
        [
            {
                "type": "thread.started",
                "thread_id": "shared-thread",
                "provider": "acme",
                "model": "fixture-model",
            },
            {"type": "turn.started"},
            {
                "type": "response.completed",
                "response_id": "r1",
                "usage": {"output_tokens": output_count},
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": input_count,
                    "output_tokens": output_count,
                    "total_tokens": input_count + output_count,
                },
            },
        ],
    )

    report = _analyze(
        tmp_path, "--codex-root", str(rollout_root), "--codex-root", str(exec_root)
    )
    summary = report["summary"]
    measured = input_count + output_count > 0
    assert summary["turns_total"] == 1
    assert summary["turns_with_usage"] == int(measured)
    assert summary["tokens"]["input_tokens"] == (input_count if measured else None)
    assert summary["tokens"]["output_tokens"] == (output_count if measured else None)
    assert summary["tokens"]["total_tokens"] == (120 if measured else None)
    errors = [error for source in report["sources"] for error in source["errors"]]
    if reported_total is None:
        assert not errors
        assert summary["coverage"]["turns_pct"] == 100.0
        assert summary["cost"]["complete"] is True
    else:
        assert any(
            "response 'r1' has conflicting total_tokens" in error for error in errors
        )
        assert summary["cost"]["complete"] is False


@pytest.mark.parametrize("rollout_complete", [False, True], ids=["partial", "complete"])
@pytest.mark.parametrize(
    "checkpoint_extra", [None, 0, 25], ids=["no-checkpoint", "matching", "gap"]
)
def test_codex_reconciles_anonymous_turn_and_keyed_response(
    tmp_path: Path, rollout_complete: bool, checkpoint_extra: int | None
) -> None:
    rollout_root, exec_root = tmp_path / "rollout", tmp_path / "exec"
    rollout_usage = {"input_tokens": 100}
    if rollout_complete:
        rollout_usage["output_tokens"] = 20
    payload = {"response_id": "r1", "usage": rollout_usage}
    if checkpoint_extra is not None:
        payload["thread_token_usage"] = {
            "input_tokens": 103 + checkpoint_extra,
            "output_tokens": 22,
        }
    _write_jsonl(
        rollout_root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {"type": "token_usage_record", "payload": payload},
        ],
    )
    _write_jsonl(
        exec_root / "exec.jsonl",
        [
            {
                "type": "thread.started",
                "thread_id": "shared-thread",
                "provider": "acme",
                "model": "fixture-model",
            },
            {"type": "turn.started"},
            {
                "type": "turn.completed",
                "usage": {"input_tokens": 3, "output_tokens": 2},
            },
            {"type": "turn.started"},
            {
                "type": "response.completed",
                "response_id": "r1",
                "usage": {"output_tokens": 20},
            },
            {
                "type": "turn.completed",
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        ],
    )

    report = _analyze(
        tmp_path, "--codex-root", str(rollout_root), "--codex-root", str(exec_root)
    )
    summary = report["summary"]
    assert summary["tokens"]["input_tokens"] == 103
    assert summary["tokens"]["output_tokens"] == 22
    assert summary["tokens"]["total_tokens"] == 125
    assert summary["turns_total"] == summary["turns_with_usage"] == 2
    errors = [error for source in report["sources"] for error in source["errors"]]
    if checkpoint_extra:
        assert len(errors) == 1
        assert summary["coverage"]["turns_pct"] is None
        assert not summary["cost"]["complete"]
        assert any(
            warning["code"] == "incomplete_source" for warning in report["warnings"]
        )
    else:
        assert not errors
        assert summary["coverage"]["turns_pct"] == 100.0


def test_codex_overlapping_anonymous_views_count_usage_once(tmp_path: Path) -> None:
    root = tmp_path / "codex"
    usage = {"input_tokens": 100, "output_tokens": 20}
    _write_jsonl(
        root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {"type": "token_usage_record", "payload": {"usage": usage}},
        ],
    )
    _write_jsonl(
        root / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": "shared-thread"},
            {"type": "turn.completed", "usage": usage},
        ],
    )
    report = _analyze(tmp_path, "--codex-root", str(root))
    summary = report["summary"]
    assert summary["tokens"]["total_tokens"] == 120
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert all(not source["errors"] for source in report["sources"])


def test_codex_partial_responses_do_not_double_count_anonymous_usage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    _write_jsonl(
        root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"input_tokens": 100, "output_tokens": 20}
                    },
                },
            },
            {
                "type": "token_usage_record",
                "payload": {"response_id": "r1", "usage": {"input_tokens": 100}},
            },
        ],
    )
    _write_jsonl(
        root / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": "shared-thread"},
            {
                "type": "response.completed",
                "response_id": "r1",
                "usage": {"output_tokens": 20},
            },
        ],
    )

    summary = _analyze(tmp_path, "--codex-root", str(root))["summary"]
    assert summary["turns_total"] == 2
    assert summary["turns_with_usage"] == 1
    assert summary["tokens"]["input_tokens"] == 100
    assert summary["tokens"]["output_tokens"] == 20
    assert summary["tokens"]["total_tokens"] == 120


@pytest.mark.parametrize(
    ("turn_usage", "field", "delta"),
    [
        ({"input_tokens": 100, "output_tokens": 20}, None, 0),
        ({"input_tokens": 150, "output_tokens": 30}, "total_tokens", 60),
        ({"total_tokens": 180}, "total_tokens", 60),
        ({"input_tokens": 150}, "input_tokens", 50),
        ({"output_tokens": 30}, "output_tokens", 10),
        ({"cached_input_tokens": 15}, "cache_read_tokens", 5),
        ({"cache_write_input_tokens": 4}, "cache_write_tokens", 3),
        ({"reasoning_output_tokens": 7}, "reasoning_tokens", 5),
    ],
)
def test_codex_anonymous_turn_summary_reports_unexplained_response_usage(
    tmp_path: Path, turn_usage: dict, field: str | None, delta: int
) -> None:
    root = tmp_path / "codex"
    _write_jsonl(
        root / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": "shared-thread"},
            {"type": "turn.started"},
            {
                "type": "response.completed",
                "response_id": "r1",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cache_read_tokens": 10,
                    "cache_write_tokens": 1,
                    "reasoning_tokens": 2,
                },
                "provider": "acme",
                "model": "fixture-model",
            },
            {"type": "turn.completed", "usage": turn_usage},
        ],
    )

    report = _analyze(tmp_path, "--codex-root", str(root))
    summary = report["summary"]
    assert summary["tokens"] == {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_tokens": 10,
        "cache_write_tokens": 1,
        "reasoning_tokens": 2,
        "total_tokens": 120,
    }
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert summary["coverage"]["turns_pct"] == (None if delta else 100.0)
    assert summary["cost"]["complete"] is (not delta)
    errors = report["sources"][0]["errors"]
    if delta:
        assert any(
            f"unexplained delta of {delta} tokens over observed responses ({field})"
            in error
            for error in errors
        )
    else:
        assert not errors


@pytest.mark.parametrize("separate_roots", [False, True])
@pytest.mark.parametrize("replay", [False, True])
def test_codex_rollout_fragments_merge_by_response_id(
    tmp_path: Path, separate_roots: bool, replay: bool
) -> None:
    root = tmp_path / "codex"
    other = tmp_path / "codex-other" if separate_roots else root
    header = {
        "type": "session_meta",
        "payload": {
            "id": "shared-thread",
            "model_provider": "acme",
            "model": "fixture-model",
        },
    }

    def response(response_id: str, usage: dict, checkpoint: dict) -> dict:
        return {
            "type": "token_usage_record",
            "payload": {
                "response_id": response_id,
                "usage": usage,
                "thread_token_usage": checkpoint,
            },
        }

    first_usage = {"input_tokens": 100, "output_tokens": 20}
    first = response("response-1", first_usage, first_usage)
    second = response(
        "response-2",
        {"input_tokens": 200, "output_tokens": 30},
        {"input_tokens": 300, "output_tokens": 50},
    )
    _write_jsonl(root / "rollout-1.jsonl", [header, first])
    _write_jsonl(
        other / "rollout-2.jsonl", [header, *([first] if replay else []), second]
    )

    flags = ["--codex-root", str(root)]
    if separate_roots:
        flags.extend(["--codex-root", str(other)])
    summary = _analyze(tmp_path, *flags)["summary"]
    assert summary["tokens"]["total_tokens"] == 350
    assert summary["turns_total"] == summary["turns_with_usage"] == 2
    assert summary["coverage"]["turns_pct"] == 100.0
    assert summary["cost"]["total_usd"] == pytest.approx(400 / 1e6)


def test_codex_unidentified_rollout_fragments_invalidate_complete_coverage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    for index, input_tokens in enumerate((100, 200), start=1):
        _write_jsonl(
            root / f"rollout-{index}.jsonl",
            [
                {"type": "session_meta", "payload": {"id": "shared-thread"}},
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "last_token_usage": {
                                "input_tokens": input_tokens,
                                "output_tokens": 20,
                            }
                        },
                    },
                },
            ],
        )

    report = _analyze(tmp_path, "--codex-root", str(root))
    assert any("ambiguous" in error for error in report["sources"][0]["errors"])
    assert report["summary"]["coverage"]["turns_pct"] is None
    assert report["summary"]["cost"]["complete"] is False


@pytest.mark.parametrize("replay", [False, True])
def test_codex_rollout_metadata_requires_the_same_response_id(
    tmp_path: Path, replay: bool
) -> None:
    root = tmp_path / "codex"
    header = {"type": "session_meta", "payload": {"id": "shared-thread"}}
    first = {
        "type": "token_usage_record",
        "payload": {
            "response_id": "r1",
            "usage": {"input_tokens": 300, "output_tokens": 20},
        },
    }
    metadata = {"model_provider": "acme", "model": "fixture-model"}
    second = {
        "type": "token_usage_record",
        "payload": {
            "response_id": "r2",
            "usage": {"input_tokens": 200, "output_tokens": 30},
            **metadata,
        },
    }
    duplicate = {
        "type": "token_usage_record",
        "payload": {"response_id": "r1", "usage": None, **metadata},
    }
    _write_jsonl(root / "rollout-1.jsonl", [header, first])
    _write_jsonl(
        root / "rollout-2.jsonl", [header, second, *([duplicate] if replay else [])]
    )

    summary = _analyze(tmp_path, "--codex-root", str(root))["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 2
    if replay:
        assert summary["cost"]["total_usd"] == pytest.approx(600 / 1e6)
    else:
        unknown = summary["models"]["unknown"]
        assert unknown["tokens"]["total_tokens"] == 320
        assert unknown["cost"]["provenance"] == "unknown"
        assert unknown["cost"]["unknown"]["reasons"] == {"missing model": 1}
        assert summary["providers"]["unknown"]["records"] == 1
        assert summary["cost"]["total_usd"] is None
        assert summary["cost"]["total_known_usd"] == pytest.approx(260 / 1e6)


@pytest.mark.parametrize("across_files", [False, True])
@pytest.mark.parametrize("replay", [False, True])
@pytest.mark.parametrize(
    "event_type", ["token_usage_record", "turn.completed", "response.completed"]
)
def test_codex_explicit_response_without_usage_counts_until_replayed(
    tmp_path: Path, across_files: bool, replay: bool, event_type: str
) -> None:
    root = tmp_path / "codex"
    if event_type == "token_usage_record":
        prefix = [{"type": "session_meta", "payload": {"id": "shared-thread"}}]
    else:
        prefix = [{"type": "thread.started", "thread_id": "shared-thread"}]
        if event_type == "response.completed":
            prefix.append({"type": "turn.started"})

    def response(response_id: str, **fields: object) -> dict:
        payload = {"response_id": response_id, **fields}
        if event_type == "token_usage_record":
            return {"type": event_type, "payload": payload}
        return {"type": event_type, **payload}

    missing_usage = {} if event_type == "turn.completed" else {"usage": None}
    missing = response("r2", latency_ms=420, **missing_usage)
    first = response(
        "r1",
        usage={"input_tokens": 100, "output_tokens": 20},
        thread_token_usage={"input_tokens": 150, "output_tokens": 30},
    )
    duplicate = response("r2", usage={"input_tokens": 50, "output_tokens": 10})
    observed = [first, *([duplicate] if replay else [])]
    if across_files:
        if event_type == "response.completed":
            observed.append(
                {"type": "turn.completed", "usage": first["thread_token_usage"]}
            )
        _write_jsonl(root / "fragment-1.jsonl", [*prefix, missing])
        _write_jsonl(root / "fragment-2.jsonl", [*prefix, *observed])
    else:
        _write_jsonl(root / "fragment.jsonl", [*prefix, missing, *observed])

    report = _analyze(tmp_path, "--codex-root", str(root))
    summary = report["summary"]
    assert summary["turns_total"] == 2
    assert summary["turns_with_usage"] == (2 if replay else 1)
    has_discrepancy = across_files and event_type == "response.completed" and not replay
    assert summary["coverage"]["turns_pct"] == (
        None if has_discrepancy else 100.0 if replay else 50.0
    )
    assert summary["tokens"]["total_tokens"] == (180 if replay else 120)
    assert summary["latency_ms"]["total_ms"] == 420


@pytest.mark.parametrize("anonymous_delta", [False, True])
def test_codex_anonymous_token_record_cannot_replace_an_identified_response(
    tmp_path: Path, anonymous_delta: bool
) -> None:
    root = tmp_path / "codex"
    usage = {"input_tokens": 100, "output_tokens": 20}
    anonymous = {"thread_token_usage": {"input_tokens": 200, "output_tokens": 40}}
    if anonymous_delta:
        anonymous["usage"] = usage
    _write_jsonl(
        root / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "shared-thread"}},
            {
                "type": "token_usage_record",
                "payload": {"response_id": "r1", "usage": usage},
            },
            {"type": "token_usage_record", "payload": anonymous},
        ],
    )

    report = _analyze(tmp_path, "--codex-root", str(root))
    assert report["summary"]["tokens"]["total_tokens"] == (
        240 if anonymous_delta else 120
    )
    assert report["summary"]["coverage"]["turns_pct"] == (
        100.0 if anonymous_delta else None
    )


@pytest.mark.parametrize("log", ["empty", "header", "failure", "response"])
def test_codex_sqlite_fills_absent_usage_without_erasing_failed_turns(
    tmp_path: Path, log: str
) -> None:
    root = tmp_path / "codex"
    rollout = root / "rollout-empty.jsonl"
    rows = []
    if log in ("header", "response"):
        rows.append({"type": "session_meta", "payload": {"id": "sqlite-thread"}})
        if log == "response":
            rows.append(
                {
                    "type": "token_usage_record",
                    "payload": {"response_id": "r1", "usage": None},
                }
            )
    elif log == "failure":
        rows.extend(
            [
                {"type": "thread.started", "thread_id": "sqlite-thread"},
                {"type": "turn.failed"},
            ]
        )
    _write_jsonl(rollout, rows)
    with closing(sqlite3.connect(root / "state_5.sqlite")) as db:
        db.execute(
            "CREATE TABLE threads (id TEXT, rollout_path TEXT, tokens_used INTEGER)"
        )
        db.execute(
            "INSERT INTO threads VALUES (?, ?, ?)", ("sqlite-thread", rollout.name, 73)
        )
        db.commit()

    report = _analyze(tmp_path, "--codex-root", str(root))
    assert len(report["tasks"]) == 1
    task = report["tasks"][0]
    assert task["sessions"] == ["sqlite-thread"]
    assert task["tokens"]["total_tokens"] == (None if log == "response" else 73)
    assert task["tokens"]["input_tokens"] is None
    assert task["coverage"]["turns_with_usage"] == (0 if log == "response" else 1)
    assert task["coverage"]["turns_total"] == (2 if log == "failure" else 1)
    assert task["coverage"]["pct"] == {"failure": 50.0, "response": 0.0}.get(log, 100.0)
    assert task["cost"]["total_usd"] is None


def test_codex_reads_wal_mode_database_without_creating_sidecars(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    root.mkdir()
    database = root / "state_5.sqlite"
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("CREATE TABLE threads (id TEXT, tokens_used INTEGER)")
        db.execute("INSERT INTO threads VALUES ('checkpointed', 64)")
        db.commit()
    before = database.read_bytes()
    assert set(root.iterdir()) == {database}
    observed: set[Path] = set()
    connect = sqlite3.connect

    class ObservedConnection(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            cursor = super().execute(*args, **kwargs)
            observed.update(root.iterdir())
            return cursor

    with patch(
        "sqlite3.connect",
        side_effect=lambda *a, **k: connect(*a, **k, factory=ObservedConnection),
    ):
        report = _analyze(tmp_path, "--codex-root", str(root))

    assert report["summary"]["tokens"]["total_tokens"] == 64
    assert observed == {database}
    assert set(root.iterdir()) == {database}
    assert database.read_bytes() == before


def test_missing_usage_stays_null_and_reports_partial_coverage(tmp_path: Path) -> None:
    root = tmp_path / "missing"
    _write_jsonl(
        root / "omp" / "project" / "s1.jsonl",
        [
            {"type": "session", "id": "miss-1", "task_id": "task-missing"},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                },
            },
        ],
    )
    report = _analyze(tmp_path, "--logs-root", str(root))
    assert report["summary"]["tokens"] == {
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
    }
    assert report["summary"]["coverage"]["turns_pct"] == 0.0
    assert report["summary"]["cost"]["unknown"]["records"] == 1
    assert report["summary"]["cost"]["unknown"]["usd"] is None
    assert report["summary"]["cost"]["total_usd"] is None
    assert report["summary"]["cost"]["complete"] is False
    assert any(w["code"] == "missing_usage" for w in report["warnings"])

    partial = tmp_path / "partial"
    _write_jsonl(
        partial / "omp" / "project" / "s1.jsonl",
        [
            {"type": "session", "id": "partial-1", "task_id": "task-partial"},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input": 100, "output": 50},
                },
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input": 20},
                },
            },
        ],
    )
    partial_report = _analyze(tmp_path, "--logs-root", str(partial))
    assert partial_report["summary"]["turns_total"] == 2
    assert partial_report["summary"]["turns_with_usage"] == 1
    assert partial_report["summary"]["coverage"]["turns_pct"] == 50.0
    assert partial_report["summary"]["tokens"]["total_tokens"] == 150
    assert partial_report["summary"]["cost"]["total_usd"] is None
    assert partial_report["summary"]["cost"]["complete"] is False
    distribution = partial_report["distributions"]["task_total_tokens"]
    assert distribution["n"] == 0
    assert distribution["excluded_unknown"] == 1


def test_codex_partial_usage_does_not_invent_missing_input(tmp_path: Path) -> None:
    root = tmp_path / "codex"
    _write_jsonl(
        root / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": "partial"},
            {
                "type": "turn.completed",
                "model": "fixture-model",
                "model_provider": "acme",
                "usage": {
                    "cached_input_tokens": 30,
                    "output_tokens": 20,
                    "total_tokens": 90,
                },
            },
        ],
    )
    report = _analyze(tmp_path, "--codex-root", str(root))
    assert report["summary"]["tokens"] == {
        "input_tokens": None,
        "output_tokens": 20,
        "cache_read_tokens": 30,
        "cache_write_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
    }
    assert report["summary"]["turns_with_usage"] == 0
    assert report["summary"]["cost"]["total_usd"] is None


@pytest.mark.parametrize("source", ["omp", "pi"])
def test_nested_subagents_forks_and_new_session_headers(
    tmp_path: Path, source: str
) -> None:
    root = tmp_path / "cohort"
    project = root / source / "project"
    parent = project / "parent.session.jsonl"

    def assistant(entry_id: str) -> dict:
        return {
            "type": "message",
            "id": entry_id,
            "timestamp": "2026-12-01T10:00:00Z",
            "message": {"role": "assistant", "usage": {"input": 7, "output": 3}},
        }

    _write_jsonl(
        parent,
        [
            {"type": "session", "id": "parent-id", "task_id": "parent-task"},
            assistant("a1"),
        ],
    )
    # A fork copies the parent's entries with their ids; its header names the parent.
    # It is not a subagent, and the copied entry is counted once.
    _write_jsonl(
        project / "fork.jsonl",
        [
            {
                "type": "session",
                "id": "fork-id",
                "task_id": "fork-task",
                "parentSession": str(parent) if source == "omp" else parent.name,
            },
            assistant("a1"),
            assistant("a2"),
        ],
    )
    # A subagent lives in `<parent>/` beside the parent's file.
    _write_jsonl(
        project / "parent.session" / "nested.jsonl",
        [{"type": "session", "id": "nested-worker"}, assistant("w1")],
    )
    _write_jsonl(
        project / "multi.jsonl",
        [
            {"type": "session", "id": "first-session", "task_id": "first-task"},
            assistant("m1"),
            {"type": "session", "id": "second-session", "task_id": "second-task"},
            assistant("m1"),
        ],
    )

    report = _analyze(tmp_path, "--logs-root", str(root))
    tasks = {task["task_id"]: task for task in report["tasks"]}
    assert set(tasks) == {"parent-task", "fork-task", "first-task", "second-task"}
    assert tasks["parent-task"]["roles"]["worker"]["tokens"]["total_tokens"] == 10
    assert tasks["parent-task"]["tokens"]["total_tokens"] == 20
    assert tasks["fork-task"]["tokens"]["total_tokens"] == 10
    assert tasks["first-task"]["sessions"] == ["first-session"]
    assert tasks["second-task"]["sessions"] == ["second-session"]
    assert report["summary"]["turns_total"] == 5
    assert report["summary"]["coverage"]["sessions_pct"] == 100.0


@pytest.mark.parametrize(
    "assistant_usage", [None, {"input_tokens": 0, "output_tokens": 0}]
)
def test_claude_positive_result_falls_back_for_missing_or_zero_assistant_usage(
    tmp_path: Path,
    assistant_usage: dict | None,
) -> None:
    root = tmp_path / "claude"
    _write_jsonl(
        root / "project" / "parent.jsonl",
        [
            {
                "type": "assistant",
                "sessionId": "parent",
                "task_id": "claude-task",
                "message": {
                    "id": "m1",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": assistant_usage,
                },
            },
            {
                "type": "result",
                "session_id": "parent",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        ],
    )

    report = _analyze(tmp_path, "--claude-root", str(root))
    task = report["tasks"][0]
    assert task["task_id"] == "claude-task"
    assert task["tokens"]["total_tokens"] == 15
    assert task["coverage"]["turns_with_usage"] == task["coverage"]["turns_total"] == 1
    assert task["cost"]["priced"]["records"] == 1


@pytest.mark.parametrize("assistant_input", [0, 10])
@pytest.mark.parametrize("separate_roots", [False, True])
def test_claude_result_does_not_duplicate_assistant_usage_in_later_file(
    tmp_path: Path, assistant_input: int, separate_roots: bool
) -> None:
    root = tmp_path / "claude"
    assistant_root = tmp_path / "claude-extra" if separate_roots else root
    _write_jsonl(
        root / "a-result.jsonl",
        [
            {
                "type": "result",
                "session_id": "shared",
                "usage": {"input_tokens": 40, "output_tokens": 5},
            },
        ],
    )
    _write_jsonl(
        assistant_root / "z-assistant.jsonl",
        [
            {
                "type": "assistant",
                "sessionId": "shared",
                "task_id": "claude-task",
                "message": {
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input_tokens": assistant_input, "output_tokens": 0},
                },
            },
        ],
    )

    flags = ["--claude-root", str(root)]
    if separate_roots:
        flags.extend(["--claude-root", str(assistant_root)])
    report = _analyze(tmp_path, *flags)
    (task,) = report["tasks"]
    assert task["task_id"] == "claude-task"
    assert task["coverage"]["turns_total"] == task["coverage"]["turns_with_usage"] == 1
    assert task["tokens"]["total_tokens"] == (10 if assistant_input else 45)
    assert task["cost"]["total_usd"] == pytest.approx(
        (10 if assistant_input else 50) / 1e6
    )


def test_claude_deduplicates_assistant_messages_and_overlapping_roots(
    tmp_path: Path,
) -> None:
    root = tmp_path / "claude"
    child = root / "project"
    other = tmp_path / "claude-other"
    assistant = {
        "type": "assistant",
        "sessionId": "shared",
        "message": {
            "id": "message-1",
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
    }
    unidentified = {
        **assistant,
        "message": {"usage": {"input_tokens": 20, "output_tokens": 10}},
    }
    _write_jsonl(child / "session.jsonl", [assistant, unidentified])
    _write_jsonl(
        other / "export.jsonl", [assistant, {**assistant, "sessionId": "distinct"}]
    )

    report = _analyze(
        tmp_path,
        "--claude-root",
        str(root),
        "--claude-root",
        str(child),
        "--claude-root",
        str(other),
    )
    assert sum(source["files"] for source in report["sources"]) == 2
    assert {
        task["task_id"]: task["tokens"]["total_tokens"] for task in report["tasks"]
    } == {
        "claude:shared": 45,
        "claude:distinct": 15,
    }
    assert report["summary"]["turns_total"] == 3


def test_claude_agent_log_is_a_worker_not_the_parent_session(tmp_path: Path) -> None:
    root = tmp_path / "claude"
    project = root / "project"
    _write_jsonl(
        project / "parent.jsonl",
        [
            {
                "type": "assistant",
                "sessionId": "parent",
                "task_id": "shared-task",
                "message": {
                    "id": "message-1",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            }
        ],
    )
    _write_jsonl(
        project / "parent" / "subagents" / "agent-worker.jsonl",
        [
            {
                "type": "assistant",
                "sessionId": "parent",
                "agentId": "worker",
                "isSidechain": True,
                "message": {
                    "id": "message-1",
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                },
            }
        ],
    )
    _write_jsonl(
        project / "parent" / "subagents" / "agent-legacy.jsonl",
        [
            {
                "type": "assistant",
                "message": {"usage": {"input_tokens": 3, "output_tokens": 2}},
            }
        ],
    )

    _write_jsonl(
        project / "parent" / "subagents" / "worker-export.jsonl",
        [
            {
                "type": "assistant",
                "sessionId": "parent",
                "agentId": "worker",
                "message": {
                    "id": "message-1",
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                },
            }
        ],
    )
    report = _analyze(tmp_path, "--claude-root", str(root))
    (task,) = report["tasks"]
    assert task["task_id"] == "shared-task"
    assert len(task["sessions"]) == 3
    assert task["roles"]["parent"]["tokens"]["total_tokens"] == 15
    assert task["roles"]["worker"]["tokens"]["total_tokens"] == 15


def test_gdd_ledger_and_run_state_attribution_roles_retries_review_rework(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    root.mkdir()
    header = [
        "ts",
        "repo",
        "goal",
        "stage",
        "base_sha",
        "head_sha",
        "pr",
        "gates",
        "rounds_simplify",
        "rounds_review",
        "findings",
        "next_action",
        "note",
    ]
    rows = [
        [
            "2026-12-21T01:00:00+00:00",
            "acme-demo",
            "0002",
            "implement",
            "aaa",
            "bbb",
            "-",
            "-",
            "0",
            "0",
            "0",
            "verify",
            "run=run-impl",
        ],
        [
            "2026-12-21T01:02:00+00:00",
            "acme-demo",
            "0002",
            "implement",
            "aaa",
            "bbb",
            "-",
            "-",
            "0",
            "0",
            "0",
            "verify",
            "exit=0 dur=2.5 head=bbb",
        ],
        [
            "2026-12-21T01:05:00+00:00",
            "acme-demo",
            "0002",
            "verify",
            "bbb",
            "ccc",
            "-",
            "-",
            "0",
            "0",
            "0",
            "review",
            "run=run-verify",
        ],
        [
            "2026-12-21T01:10:00+00:00",
            "acme-demo",
            "0002",
            "review",
            "ccc",
            "ddd",
            "-",
            "-",
            "0",
            "1",
            "2",
            "fix",
            "run=run-review",
        ],
        [
            "2026-12-21T01:15:00+00:00",
            "acme-demo",
            "0002",
            "implement",
            "ddd",
            "eee",
            "-",
            "-",
            "0",
            "1",
            "1",
            "review",
            "run=run-retry",
        ],
        [
            "2026-12-21T01:20:00+00:00",
            "acme-demo",
            "0002",
            "fix",
            "eee",
            "fff",
            "-",
            "-",
            "1",
            "1",
            "0",
            "review",
            "run=run-fix",
        ],
        [
            "2026-12-21T01:25:00+00:00",
            "acme-demo",
            "0002",
            "review",
            "fff",
            "ggg",
            "-",
            "-",
            "1",
            "2",
            "0",
            "gates",
            "run=run-missing",
        ],
    ]
    ledger = root / "ledger.tsv"
    ledger.write_text(
        "\n".join("\t".join(map(str, row)) for row in [header, *rows]) + "\n",
        encoding="utf-8",
    )

    def write_run(name: str, usage: dict | None, duration_s: float = 1.0) -> None:
        run_dir = root / "gdd-runs" / "2026-12-21" / name
        run_dir.mkdir(parents=True)
        state = {
            "name": name,
            "agent": "omp",
            "state": "done",
            "exit": 0,
            "cwd": "/repo",
            "started": "2026-12-21T01:00:00Z",
            "ended": "2026-12-21T01:00:02Z",
            "duration_s": duration_s,
            "model": None,
            "observed_model": "fixture-model",
            "observed_provider": "acme",
            "turns": 1,
            "usage": usage
            if usage is not None
            else {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "total_tokens": 0,
            },
        }
        (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

    write_run(
        "run-impl",
        {
            "input_tokens": 190,
            "output_tokens": 50,
            "cache_read_tokens": 30,
            "total_tokens": 270,
        },
        2.5,
    )
    write_run(
        "run-verify",
        {
            "input_tokens": 10,
            "output_tokens": 20,
            "cache_read_tokens": 0,
            "total_tokens": 30,
        },
        1.0,
    )
    write_run(
        "run-review",
        {
            "input_tokens": 5,
            "output_tokens": 5,
            "cache_read_tokens": 0,
            "total_tokens": 10,
        },
        1.0,
    )
    write_run(
        "run-retry",
        {
            "input_tokens": 20,
            "output_tokens": 10,
            "cache_read_tokens": 0,
            "total_tokens": 30,
        },
        1.0,
    )
    write_run(
        "run-fix",
        {
            "input_tokens": 7,
            "output_tokens": 3,
            "cache_read_tokens": 0,
            "total_tokens": 10,
        },
        0.5,
    )
    write_run(
        "run-zero", None, 0.2
    )  # all-zero placeholder is missing usage, not explicit zero

    report = _analyze(tmp_path, "--logs-root", str(root))
    task = next(t for t in report["tasks"] if t["task_id"] == "gdd:acme-demo:0002")
    roles = task["roles"]
    assert roles["stages"]["tokens"] == {
        "input_tokens": 230,
        "output_tokens": 70,
        "cache_read_tokens": 30,
        "cache_write_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": 300,
    }
    assert roles["review"]["tokens"]["total_tokens"] == 10
    assert roles["retries"]["coverage"]["turns_total"] == 2
    assert roles["retries"]["coverage"]["turns_with_usage"] == 1
    assert roles["retries"]["tokens"]["total_tokens"] == 30
    assert roles["rework"]["tokens"]["total_tokens"] == 10
    assert task["tokens"]["total_tokens"] == 350
    assert task["coverage"] == {
        "turns_total": 6,
        "turns_with_usage": 5,
        "turns_with_token_breakdown": 5,
        "pct": pytest.approx(83.3333, abs=0.001),
    }
    assert task["stages"]["implement"] == {
        "attempts": 2,
        "roles": ["stages", "retries"],
    }
    assert task["stages"]["review"] == {"attempts": 2, "roles": ["review", "retries"]}
    assert task["stages"]["fix"] == {"attempts": 1, "roles": ["rework"]}
    assert task["retry_attempts"] == 2
    assert (
        report["summary"]["tokens"]["total_tokens"] == 350 + 0
    )  # run-zero has no linked ledger row
    zero_tasks = [t for t in report["tasks"] if "run-zero" in t["sessions"]]
    assert zero_tasks
    assert zero_tasks[0]["coverage"]["turns_with_usage"] == 0
    assert zero_tasks[0]["tokens"]["total_tokens"] is None


def _write_gdd_dispatch(root: Path, *run_names: str) -> None:
    (root / "ledger.tsv").write_text(
        "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\t"
        "rounds_simplify\trounds_review\tfindings\tnext_action\tnote\n"
        + "".join(
            f"2026-01-01T10:00:{2 * index:02}Z\tdemo\t0002\timplement\taaa\tbbb\t-\t-\t0\t0\t0\timplement\trun={run_name}\n"
            f"2026-01-01T10:00:{2 * index + 1:02}Z\tdemo\t0002\timplement\taaa\tbbb\t-\t-\t0\t0\t0\tverify\texit=0 dur=1 head=bbb\n"
            for index, run_name in enumerate(run_names)
        ),
        encoding="utf-8",
    )


def _write_codex_gdd_state(
    root: Path,
    run_name: str,
    session_id: str,
    *,
    day: str = "2026-01-01",
    agent: str = "codex",
    state_name: str | None = None,
    state: str = "done",
    start_second: int = 0,
    resumed_from: str | None = None,
    usage: dict,
) -> None:
    path = root / "gdd-runs" / day / run_name / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "name": state_name or run_name,
                "agent": agent,
                "session_id": session_id,
                "state": state,
                "exit": 0,
                "started": f"{day}T10:00:{start_second:02}Z",
                "ended": f"{day}T10:00:{start_second + 1:02}Z",
                "run_dir": str(path.parent),
                "resumed_from": resumed_from,
                "duration_s": 1,
                "observed_provider": "acme",
                "observed_model": "fixture-model",
                "turns": 1,
                "usage": usage,
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("has_run_usage", [False, True])
def test_gdd_codex_dispatch_uses_one_inclusive_run_or_raw_session(
    tmp_path: Path,
    has_run_usage: bool,
) -> None:
    root = tmp_path / "cohort"
    run_name, session_id = "demo-0002-implement-a1", "codex-thread"
    run_usage = {
        "input_tokens": 1000,
        "output_tokens": 200,
        "cache_read_tokens": 400,
        "total_tokens": 1200,
    }
    _write_codex_gdd_state(
        root,
        run_name,
        session_id,
        agent="Codex",
        usage=run_usage if has_run_usage else dict.fromkeys(run_usage, 0),
    )
    _write_gdd_dispatch(root, run_name)
    _write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": session_id},
            {"type": "turn.started"},
            {
                "type": "turn.completed",
                "model": "fixture-model",
                "model_provider": "acme",
                "usage": {
                    "input_tokens": 1100,
                    "output_tokens": 250,
                    "cached_input_tokens": 500,
                },
            },
        ],
    )

    report = _analyze(tmp_path, "--logs-root", str(root))
    (task,) = report["tasks"]
    assert task["task_id"] == "gdd:demo:0002"
    assert task["sessions"] == [session_id]
    assert task["stages"]["implement"] == {"attempts": 1, "roles": ["stages"]}
    assert task["retry_attempts"] == 0
    assert task["coverage"]["turns_with_usage"] == task["coverage"]["turns_total"] == 1
    assert task["tokens"]["input_tokens"] == (1000 if has_run_usage else 1100)
    assert task["tokens"]["cache_read_tokens"] == (400 if has_run_usage else 500)
    assert task["tokens"]["total_tokens"] == (1200 if has_run_usage else 1350)
    assert task["cost"]["total_usd"] == pytest.approx(
        (1040 if has_run_usage else 1150) / 1e6
    )


def test_terminal_gdd_totals_do_not_erase_failed_turn_from_codex_stream(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    run_name, session_id = "demo-0002-implement-a1", "codex-thread"
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    _write_codex_gdd_state(root, run_name, session_id, usage=usage)
    _write_gdd_dispatch(root, run_name)
    _write_jsonl(
        root / "codex" / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": session_id}},
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": usage},
                },
            },
        ],
    )
    _write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": session_id},
            {"type": "turn.completed", "usage": usage},
            {"type": "turn.failed"},
        ],
    )

    report = _analyze(tmp_path, "--logs-root", str(root))
    (task,) = report["tasks"]
    assert task["task_id"] == "gdd:demo:0002"
    assert task["tokens"]["total_tokens"] == 120
    assert task["coverage"]["pct"] == report["summary"]["coverage"]["turns_pct"] == 50.0
    assert task["stages"]["implement"] == {"attempts": 1, "roles": ["stages"]}
    assert report["summary"]["sessions"] == 1
    assert report["summary"]["cost"]["complete"] is False


def test_gdd_resumed_codex_attempts_count_each_run_not_the_overlapping_raw_thread(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    session_id = "codex-thread"
    run_names = ("demo-0002-implement-a1", "demo-0002-implement-a2")
    usages = (
        {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        {"input_tokens": 200, "output_tokens": 30, "total_tokens": 230},
    )
    for index, (run_name, usage) in enumerate(zip(run_names, usages, strict=True)):
        _write_codex_gdd_state(
            root,
            run_name,
            session_id,
            start_second=2 * index,
            resumed_from=session_id if index else None,
            usage=usage,
        )
    _write_gdd_dispatch(root, *run_names)
    _write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": session_id},
            *({"type": "turn.completed", "usage": usage} for usage in usages),
        ],
    )

    report = _analyze(tmp_path, "--logs-root", str(root))
    (task,) = report["tasks"]
    assert task["task_id"] == "gdd:demo:0002"
    assert task["sessions"] == [session_id]
    assert task["retry_attempts"] == 1
    assert task["coverage"]["turns_total"] == task["coverage"]["turns_with_usage"] == 2
    assert task["roles"]["stages"]["tokens"]["total_tokens"] == 120
    assert task["roles"]["retries"]["tokens"]["total_tokens"] == 230
    assert report["summary"]["tokens"]["total_tokens"] == 350
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(400 / 1e6)


def test_gdd_running_snapshot_does_not_use_provisional_state_or_raw_usage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    run_name, session_id = "demo-0002-implement-a1", "codex-thread"
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    _write_codex_gdd_state(root, run_name, session_id, state="running", usage=usage)
    _write_gdd_dispatch(root, run_name)
    _write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            {"type": "thread.started", "thread_id": session_id},
            {"type": "turn.completed", "usage": usage, "duration_ms": 23},
        ],
    )

    report = _analyze(tmp_path, "--logs-root", str(root))
    (task,) = report["tasks"]
    assert task["task_id"] == "gdd:demo:0002"
    assert task["coverage"]["turns_total"] == 1
    assert task["coverage"]["turns_with_usage"] == 0
    assert all(value is None for value in task["tokens"].values())
    assert task["cost"]["complete"] is False
    assert task["cost"]["total_usd"] is None
    assert report["summary"]["latency_ms"]["records_with_latency"] == 0


@pytest.mark.parametrize(
    ("bad_row", "error"),
    [
        (b"2026-01-01T11:00:00Z\tdemo\t0002\timplement", "expected 13 columns, got 4"),
        (
            b"2026-01-01T11:00:00Z\tdemo\t0002\timplement\taaa\tbbb\t-\t-\t0\t0\t0\tverify\texit=0 \xff",
            "invalid UTF-8",
        ),
        (
            b"2026-01-01T11:00:00Z\tdemo\t0002\t\taaa\tbbb\t-\t-\t0\t0\t0\tverify\trun=lost\n",
            "invalid dispatch stage ''",
        ),
        (
            b"2026-01-01T11:00:00Z\tdemo\t0002\tbogus\taaa\tbbb\t-\t-\t0\t0\t0\tverify\trun=lost\n",
            "invalid dispatch stage 'bogus'",
        ),
    ],
)
def test_corrupt_gdd_ledger_invalidates_cohort_and_breakdown_costs(
    tmp_path: Path, bad_row: bytes, error: str
) -> None:
    root = tmp_path / "cohort"
    run_name = "demo-0002-implement-a1"
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    _write_codex_gdd_state(root, run_name, "codex-thread", usage=usage)
    _write_gdd_dispatch(root, run_name)
    ledger = root / "ledger.tsv"
    ledger.write_bytes(ledger.read_bytes() + bad_row)

    report = _analyze(tmp_path, "--logs-root", str(root))
    source = next(
        entry for entry in report["sources"] if entry["source"] == "gdd-ledger"
    )
    assert source["skipped_lines"] == 1
    assert source["errors"] == [f"ledger.tsv:4: {error}"]
    summary = report["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert summary["tokens"]["total_tokens"] == 120
    assert summary["coverage"] == {"turns_pct": None, "sessions_pct": None}
    for cost in (
        summary["cost"],
        summary["providers"]["acme"]["cost"],
        summary["models"]["fixture-model"]["cost"],
    ):
        assert cost["complete"] is False
        assert cost["total_usd"] is None
        assert cost["provenance"] == "unknown"
        assert cost["total_known_usd"] == pytest.approx(140 / 1e6)


def test_gdd_ledger_ignores_non_agent_rows_without_run_tokens(tmp_path: Path) -> None:
    root = tmp_path / "cohort"
    run_name = "demo-0002-implement-a1"
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    _write_codex_gdd_state(root, run_name, "codex-thread", usage=usage)
    _write_gdd_dispatch(root, run_name)
    with (root / "ledger.tsv").open("a", encoding="utf-8") as ledger:
        for stage in ("contract", "gates", "pr", "merge", "close", "reset", "verify"):
            ledger.write(
                f"2026-01-01T11:00:00Z\tdemo\t0002\t{stage}\taaa\tbbb\t-\t-\t0\t0\t0\t-\tcompleted\n"
            )

    report = _analyze(tmp_path, "--logs-root", str(root))
    summary = report["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert summary["coverage"]["turns_pct"] == 100.0
    assert summary["cost"]["total_usd"] == pytest.approx(140 / 1e6)


@pytest.mark.parametrize("source", ["gdd-runs", "codex"])
def test_invalid_utf8_usage_source_preserves_observed_tokens_but_not_completion(
    tmp_path: Path, source: str
) -> None:
    root = tmp_path / "cohort"
    usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    invalid = (
        b'{"type":"turn.completed","description":"\xff",'
        b'"usage":{"input_tokens":100,"output_tokens":50}}\n'
    )
    if source == "gdd-runs":
        _write_codex_gdd_state(root, "valid-run", "valid-thread", usage=usage)
        bad_state = root / "gdd-runs" / "bad-run" / "state.json"
        bad_state.parent.mkdir(parents=True)
        bad_state.write_bytes(invalid)
    else:
        log = root / "codex" / "exec.jsonl"
        _write_jsonl(
            log,
            [
                {"type": "thread.started", "thread_id": "valid-thread"},
                {
                    "type": "turn.completed",
                    "model_provider": "acme",
                    "model": "fixture-model",
                    "usage": usage,
                },
            ],
        )
        header, valid = log.read_bytes().split(b"\n", 1)
        log.write_bytes(header + b"\n" + invalid + valid)

    report = _analyze(tmp_path, "--logs-root", str(root))
    assert any(
        entry["errors"] for entry in report["sources"] if entry["source"] == source
    )
    summary = report["summary"]
    assert summary["tokens"]["total_tokens"] == 15
    assert summary["coverage"]["turns_pct"] is None
    assert summary["coverage"]["sessions_pct"] is None
    assert summary["cost"]["complete"] is False
    assert summary["cost"]["total_usd"] is None


@pytest.mark.parametrize(
    "agent, expected_total", [("codex", 1250), ("unrecognized", None)]
)
def test_gdd_cache_convention_and_authoritative_total(
    tmp_path: Path, agent: str, expected_total: int | None
) -> None:
    root = tmp_path / "cohort"
    _write_codex_gdd_state(
        root,
        "demo-0002-implement-a1",
        "recorded-session",
        agent=agent,
        usage={
            "input_tokens": 1000,
            "output_tokens": 200,
            "cache_read_tokens": 400,
            "total_tokens": 1250,
        },
    )

    report = _analyze(tmp_path, "--logs-root", str(root))
    (task,) = report["tasks"]
    assert task["tokens"]["total_tokens"] == expected_total
    assert task["tokens"]["input_tokens"] is None
    assert task["coverage"]["turns_with_usage"] == int(expected_total is not None)
    assert task["cost"]["total_usd"] is None


def test_gdd_ambiguous_run_name_does_not_assign_a_state_to_dispatch(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    run_name = "demo-0002-implement-a1"
    for day, session_id, count in [
        ("2026-01-01", "first-thread", 10),
        ("2026-01-02", "second-thread", 20),
    ]:
        _write_codex_gdd_state(
            root,
            run_name,
            session_id,
            day=day,
            state_name=session_id,
            usage={
                "input_tokens": count,
                "output_tokens": count,
                "cache_read_tokens": 0,
                "total_tokens": count * 2,
            },
        )
    _write_gdd_dispatch(root, run_name)

    report = _analyze(tmp_path, "--logs-root", str(root))
    tasks = {task["task_id"]: task for task in report["tasks"]}
    ledger_task = tasks["gdd:demo:0002"]
    assert ledger_task["coverage"]["turns_total"] == 1
    assert ledger_task["coverage"]["turns_with_usage"] == 0
    assert ledger_task["tokens"]["total_tokens"] is None
    assert tasks["gdd-run:first-thread"]["tokens"]["total_tokens"] == 20
    assert tasks["gdd-run:second-thread"]["tokens"]["total_tokens"] == 40
    assert any(warning["code"] == "ambiguous_gdd_run" for warning in report["warnings"])


@pytest.mark.parametrize("source", ["omp", "pi", "agy"])
@pytest.mark.parametrize("child_first", [False, True])
def test_overlapping_usage_roots_count_each_file_once(
    tmp_path: Path, source: str, child_first: bool
) -> None:
    root = tmp_path / source
    child = root / "project"
    usage = {"input_tokens": 900, "output_tokens": 100}
    if source in ("omp", "pi"):
        omp_usage = {"input": 900, "output": 100}
        row = {"type": "message", "message": {"role": "assistant", "usage": omp_usage}}
        _write_jsonl(child / "logs" / "session.jsonl", [row])
    else:
        row = {"type": "PLANNER_RESPONSE", **usage}
        _write_jsonl(_agy_transcript(child, "conversation-1"), [row])

    first, second = (child, root) if child_first else (root, child)
    flag = f"--{source}-root"
    report = _analyze(tmp_path, flag, str(first), flag, str(second))
    assert sum(entry["files"] for entry in report["sources"]) == 1
    assert report["summary"]["turns_total"] == 1
    assert report["summary"]["tokens"]["total_tokens"] == 1000


def test_nested_omp_and_agy_roots_preserve_both_sources(tmp_path: Path) -> None:
    root = tmp_path / "logs"
    agy_root = root / "agy"
    _write_jsonl(
        root / "project" / "session.jsonl",
        [
            {
                "type": "message",
                "task_id": "omp-task",
                "message": {"role": "assistant", "usage": {"input": 100, "output": 20}},
            },
        ],
    )
    _write_jsonl(
        _agy_transcript(agy_root, "agy-task"),
        [{"type": "PLANNER_RESPONSE", "input_tokens": 50, "output_tokens": 25}],
    )

    report = _analyze(tmp_path, "--omp-root", str(root), "--agy-root", str(agy_root))
    sources = {entry["source"]: entry for entry in report["sources"]}
    for source in ("omp", "agy"):
        stats = sources[source]
        assert stats["turns_total"] == stats["turns_with_usage"] == 1
        assert not stats["errors"]
    assert report["summary"]["coverage"]["turns_pct"] == 100.0
    totals = {
        task["task_id"]: task["tokens"]["total_tokens"] for task in report["tasks"]
    }
    assert totals == {"omp-task": 120, "agy:agy-task": 75}


@pytest.mark.parametrize(
    ("other_source", "subdirectory", "owner"),
    [("pi", "pi", "pi"), ("pi", "", "omp")],
    ids=["deepest-root", "equal-root"],
)
def test_cross_source_roots_assign_a_shared_message_to_one_parser(
    tmp_path: Path, other_source: str, subdirectory: str, owner: str
) -> None:
    root = tmp_path / "logs"
    other_root = root / subdirectory
    _write_jsonl(
        other_root / "session.jsonl",
        [
            {
                "type": "message",
                "message": {"role": "assistant", "usage": {"input": 7, "output": 3}},
            },
        ],
    )

    report = _analyze(
        tmp_path, "--omp-root", str(root), f"--{other_source}-root", str(other_root)
    )
    parsed_files = [
        (entry["source"], entry["files"])
        for entry in report["sources"]
        if entry["files"]
    ]
    assert parsed_files == [(owner, 1)]
    summary = report["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert summary["tokens"]["total_tokens"] == 10


def test_nested_codex_roots_keep_same_named_logs_as_distinct_threads(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    child = root / "project"
    for directory in (root, child):
        _write_jsonl(
            directory / "exec.jsonl",
            [
                {
                    "type": "response.completed",
                    "response_id": "r1",
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                },
            ],
        )

    report = _analyze(tmp_path, "--codex-root", str(root), "--codex-root", str(child))
    assert report["summary"]["turns_total"] == 2
    assert report["summary"]["tokens"]["total_tokens"] == 20


def test_cursor_usage_is_retired_from_mirror_analyze(tmp_path: Path) -> None:
    root = tmp_path / "cohort"
    cursor_dir = root / "cursor"
    _write_jsonl(
        cursor_dir / "usage.jsonl",
        [
            {
                "type": "usage",
                "session_id": "cursor-1",
                "task_id": "task-cursor",
                "usage": {"input_tokens": 50, "output_tokens": 25},
            },
        ],
    )
    _write_jsonl(
        _agy_transcript(root / "agy", "task-agy"),
        [
            {"type": "USER_INPUT", "content": "review"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "fixture-model",
                "input_tokens": 20,
                "output_tokens": 10,
            },
        ],
    )

    err = io.StringIO()
    with redirect_stderr(err), pytest.raises(SystemExit) as exc:
        main(["mirror", "analyze", "--cursor-root", str(cursor_dir)])
    assert exc.value.code == 2
    assert "unrecognized arguments: --cursor-root" in err.getvalue()

    report = _analyze(tmp_path, "--logs-root", str(root))
    assert [entry["source"] for entry in report["sources"]] == ["agy"]
    assert [task["task_id"] for task in report["tasks"]] == ["agy:task-agy"]
    assert report["summary"]["tokens"] == {
        "input_tokens": 20,
        "output_tokens": 10,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": 30,
    }
    assert report["summary"]["coverage"]["turns_pct"] == 100.0
    unsupported = [
        warning
        for warning in report["warnings"]
        if warning["code"] == "unsupported_source"
    ]
    assert [(w["source"], w["path"]) for w in unsupported] == [
        ("cursor", str(cursor_dir))
    ]
    assert str(cursor_dir) in unsupported[0]["reason"]

    # A supported root enclosing `cursor/` must not parse the unanalyzed directory's files.
    omp_shaped = {
        "type": "message",
        "message": {"role": "assistant", "usage": {"input": 7, "output": 3}},
    }
    _write_jsonl(cursor_dir / "assistant.jsonl", [omp_shaped])
    report = _analyze(tmp_path, "--logs-root", str(root), "--omp-root", str(root))
    assert [
        (entry["source"], entry["files"])
        for entry in report["sources"]
        if entry["source"] == "omp"
    ] == [("omp", 0)]
    assert [task["task_id"] for task in report["tasks"]] == ["agy:task-agy"]
    assert report["summary"]["tokens"]["total_tokens"] == 30

    # A cohort holding only `cursor/` reports the unsupported source, not "no input logs".
    only_cursor = tmp_path / "only-cursor"
    _write_jsonl(only_cursor / "cursor" / "usage.jsonl", [{"type": "usage"}])
    report = _analyze(tmp_path, "--logs-root", str(only_cursor))
    assert report["sources"] == []
    assert [
        warning["source"]
        for warning in report["warnings"]
        if warning["code"] == "unsupported_source"
    ] == ["cursor"]
