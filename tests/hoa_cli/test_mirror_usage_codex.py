"""`hoa mirror analyze` on Codex logs: rollouts, exec streams, SQLite state, reconciliation."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.hoa_cli.mirror_usage_support import (
    ACME,
    ACME_CODEX,
    Digest,
    LogRow,
    Report,
    analyze,
    digest,
    errors,
    event,
    meta,
    record,
    task,
    token_count,
    tokens,
    usage,
    write_jsonl,
)

U100 = usage(100, 20)
THREAD = event("thread.started", thread_id="shared-thread")
THREAD_ACME = {**THREAD, **ACME}


def _sqlite_threads(path: Path, columns: str, *rows: tuple[object, ...]) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"CREATE TABLE threads ({columns})")
        marks = ", ".join("?" * len(rows[0]))
        db.executemany(f"INSERT INTO threads VALUES ({marks})", rows)
        db.commit()


def _dual(tmp: Path, rollout: list[LogRow], stream: list[LogRow]) -> Report:
    """Analyze a rollout and an exec stream of one thread from two Codex roots."""
    write_jsonl(tmp / "rollout" / "rollout.jsonl", [meta("shared-thread"), *rollout])
    write_jsonl(tmp / "exec" / "exec.jsonl", stream)
    return analyze(tmp, "--codex-root", tmp / "rollout", "--codex-root", tmp / "exec")


def test_codex_cumulative_snapshot_keeps_later_deltas_and_sqlite(
    tmp_path: Path,
) -> None:
    codex = tmp_path / "cohort" / "codex"
    # Cumulative snapshots must not be summed: only the final snapshot counts.
    write_jsonl(
        codex / "rollout-cumulative.jsonl",
        [
            meta("cum-1", task_id="task-cum", **ACME_CODEX),
            token_count(
                total_token_usage=usage(
                    100,
                    30,
                    cached_input_tokens=20,
                    reasoning_output_tokens=10,
                    total_tokens=130,
                )
            ),
            token_count(
                total_token_usage=usage(
                    150,
                    40,
                    cached_input_tokens=30,
                    reasoning_output_tokens=15,
                    total_tokens=190,
                )
            ),
        ],
    )
    # A running checkpoint covers earlier activity, not the later deltas.
    write_jsonl(
        codex / "rollout-delta.jsonl",
        [
            meta("delta-1", task_id="task-delta", **ACME_CODEX),
            token_count(total_token_usage=usage(90, 90)),
            token_count(
                last_token_usage=usage(
                    10, 5, cached_input_tokens=2, reasoning_output_tokens=1
                )
            ),
            token_count(last_token_usage=usage(20, 6, cached_input_tokens=4)),
        ],
    )
    # Codex CLI JSON stream delta with inclusive OpenAI token buckets.
    stream = usage(
        1000,
        200,
        cached_input_tokens=400,
        cache_write_input_tokens=100,
        reasoning_output_tokens=80,
    )
    write_jsonl(
        codex / "stream.jsonl",
        [event("turn.completed", task_id="task-stream", usage=stream, **ACME_CODEX)],
    )
    # A total-only SQLite thread is kept; a thread duplicating a rollout is skipped.
    _sqlite_threads(
        codex / "state_5.sqlite",
        "id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT, "
        "model TEXT, model_provider TEXT, tokens_used INTEGER",
        ("sql-1", "/work/demo", "", "cli", "default", "fixture-model", "acme", 500),
        (
            "cum-1",
            "/work/demo",
            str(codex / "rollout-cumulative.jsonl"),
            "cli",
            "default",
            "fixture-model",
            "acme",
            999,
        ),
    )
    report = analyze(tmp_path, "--logs-root", tmp_path / "cohort")

    cumulative = task(report, "task-cum")
    assert cumulative["tokens"] == tokens(150, 40, 30, None, 15, 190)
    assert cumulative["coverage"]["turns_total"] == 1
    delta = task(report, "task-delta")
    assert delta["tokens"] == tokens(120, 101, 6, None, 1, 221)
    assert delta["coverage"]["turns_total"] == 3
    # OpenAI inclusive stream: total = input + output = 1200 (not 1780).
    assert task(report, "task-stream")["tokens"] == tokens(
        1000, 200, 400, 100, 80, 1200
    )
    (sqlite_task,) = [t for t in report["tasks"] if "sql-1" in t["sessions"]]
    assert sqlite_task["tokens"]["input_tokens"] is None
    assert sqlite_task["tokens"]["total_tokens"] == 500
    assert sqlite_task["coverage"]["turns_with_usage"] == 1
    assert sqlite_task["cost"]["provenance"] == "unknown"
    assert sqlite_task["cost"]["total_usd"] is None


def test_codex_duplicate_legacy_snapshots_do_not_repeat_the_last_delta(
    tmp_path: Path,
) -> None:
    delta = usage(100, 20, cached_input_tokens=25, reasoning_output_tokens=8)
    delta["total_tokens"] = 120
    rows = [meta("legacy-thread")]
    for multiplier in (1, 1, 2, 2):
        total = {key: n * multiplier for key, n in delta.items()}
        snapshot = token_count(last_token_usage=delta, total_token_usage=total)
        rows.append({"timestamp": f"2026-01-01T00:00:{len(rows):02}Z", **snapshot})
    write_jsonl(tmp_path / "codex" / "rollout-legacy.jsonl", rows)

    summary = analyze(tmp_path, "--codex-root", tmp_path / "codex")["summary"]
    assert summary["turns_total"] == 2
    assert summary["tokens"]["total_tokens"] == 240
    assert summary["tokens"]["cache_read_tokens"] == 50
    assert summary["tokens"]["reasoning_tokens"] == 16


@pytest.mark.parametrize("delta_before_checkpoint", [False, True])
@pytest.mark.parametrize("count_at", ["info", "payload", "row"])
def test_codex_checkpoint_registers_turn_count_without_replaying_its_delta(
    tmp_path: Path, delta_before_checkpoint: bool, count_at: str
) -> None:
    def update(turn_count: int, input_tokens: int, cumulative: int = 0) -> LogRow:
        info: LogRow = {"last_token_usage": usage(input_tokens, 10)}
        if cumulative:
            info["total_token_usage"] = usage(cumulative, 20)
        row = token_count(**info)
        payload = row["payload"]
        target = {"info": payload["info"], "payload": payload, "row": row}[count_at]
        target["turn_count"] = turn_count
        return row

    rows = [meta("legacy-thread"), update(1, 100)]
    if delta_before_checkpoint:
        rows.append(update(2, 50))
    rows += [update(2, 50, cumulative=150), update(2, 50), update(3, 20)]
    write_jsonl(tmp_path / "codex" / "rollout-legacy.jsonl", rows)

    summary = analyze(tmp_path, "--codex-root", tmp_path / "codex")["summary"]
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
    turn = usage(130, 20, cached_input_tokens=40)
    response = record(
        "response-1",
        thread_id="shared-thread",
        session_id="process-session",
        turn_id="turn-1",
        root_turn_id="turn-1",
        model="fixture-model",
        usage=turn,
        turn_token_usage=turn,
        thread_token_usage=turn,
    )
    write_jsonl(
        root / "rollout-shared.jsonl",
        [
            meta("shared-thread", model_provider="acme"),
            response,
            response,
            token_count(last_token_usage=turn, total_token_usage=usage(240, 50)),
        ],
    )
    failure = [event("turn.started"), event("turn.failed")] if failed_turn else []
    write_jsonl(
        exec_root / "exec.jsonl",
        [
            THREAD,
            event("turn.started"),
            event("turn.completed", usage=turn, task_id="shared-task"),
            *failure,
        ],
    )
    write_jsonl(
        exec_root / "other-exec.jsonl",
        [
            event("thread.started", thread_id="other-thread"),
            event("turn.completed", usage=turn),
        ],
    )

    flags = ["--codex-root", root]
    if separate_roots:
        flags += ["--codex-root", exec_root]
    report = analyze(tmp_path, *flags)
    assert report["summary"]["turns_total"] == (3 if failed_turn else 2)
    assert report["summary"]["tokens"]["total_tokens"] == 300
    shared = task(report, "shared-task")
    assert shared["sessions"] == ["shared-thread"]
    assert shared["tokens"]["total_tokens"] == 150
    assert shared["cost"]["priced"]["records"] == 1
    assert shared["coverage"]["pct"] == (50.0 if failed_turn else 100.0)
    if failed_turn:
        assert shared["cost"]["total_usd"] is None


@pytest.mark.parametrize(
    ("first", "total", "complete"),
    [
        (usage(100, 20), 180, True),
        (usage(120, 20), 200, True),
        (usage(90, 20), 180, False),
        (usage(120, 10), 190, False),
    ],
)
def test_codex_mixed_rollout_is_not_added_to_identified_stream_usage(
    tmp_path: Path, first: LogRow, total: int, complete: bool
) -> None:
    second = usage(50, 10)
    root = tmp_path / "codex"
    write_jsonl(
        root / "rollout.jsonl",
        [
            meta("shared-thread"),
            token_count(last_token_usage=U100),
            record("r2", usage=second),
        ],
    )
    write_jsonl(
        root / "exec.jsonl",
        [
            {**THREAD, **ACME_CODEX},
            event("turn.completed", response_id="r1", usage=first),
            event("turn.completed", response_id="r2", usage=second),
        ],
    )

    report = analyze(tmp_path, "--codex-root", root)
    pct = 100.0 if complete else None
    assert digest(report) == Digest(2, 2, total, pct, complete)
    ambiguous = any("ambiguous" in e for e in report["sources"][0]["errors"])
    assert ambiguous is not complete


@pytest.mark.parametrize(
    "conflict",
    [
        None,
        ("cache_read_tokens", 0),
        ("cache_write_tokens", 1),
        ("reasoning_tokens", 5),
    ],
)
def test_codex_dual_views_merge_subsets_of_the_same_response(
    tmp_path: Path, conflict: tuple[str, int] | None
) -> None:
    second = usage(50, 10)
    subsets = {"cache_read_tokens": 40, "cache_write_tokens": 0, "reasoning_tokens": 4}
    exec_second: LogRow = {**second, "cache_read_tokens": None}
    if conflict is not None:
        exec_second[conflict[0]] = conflict[1]
    report = _dual(
        tmp_path,
        [record("r2", usage={**second, **subsets})],
        [
            {**THREAD, **ACME_CODEX},
            event("response.completed", response_id="r1", usage=U100),
            event("response.completed", response_id="r2", usage=exec_second),
        ],
    )

    summary = report["summary"]
    if conflict is None:
        assert digest(report) == Digest(2, 2, 180, 100.0, True)
        assert summary["tokens"].items() >= subsets.items()
        assert summary["cost"]["total_usd"] == pytest.approx(0.000174)
    else:
        assert digest(report) == Digest(2, 2, 180, None, False)
        assert summary["cost"]["total_usd"] is None
        expected = f"response 'r2' has conflicting {conflict[0]}"
        assert any(expected in error for error in errors(report))


@pytest.mark.parametrize(
    ("rollout_usage", "stream_usage", "conflicts"),
    [
        (U100, usage(90, 30), ("input_tokens", "output_tokens")),
        (
            usage(100, 20, total_tokens=120),
            usage(100, 20, total_tokens=130),
            ("total_tokens",),
        ),
    ],
)
def test_codex_dual_views_report_conflicting_response_token_counts(
    tmp_path: Path,
    rollout_usage: LogRow,
    stream_usage: LogRow,
    conflicts: tuple[str, ...],
) -> None:
    root = tmp_path / "codex"
    write_jsonl(
        root / "rollout.jsonl",
        [meta("shared-thread"), record("r1", usage=rollout_usage)],
    )
    write_jsonl(
        root / "exec.jsonl",
        [
            THREAD,
            event("response.completed", response_id="r1", usage=stream_usage, **ACME),
        ],
    )

    report = analyze(tmp_path, "--codex-root", root)
    assert digest(report) == Digest(1, 1, 120, None, False)
    assert report["summary"]["cost"]["total_usd"] is None
    for field in conflicts:
        expected = f"response 'r1' has conflicting {field}"
        assert any(expected in error for error in report["sources"][0]["errors"])


@pytest.mark.parametrize("summary_cache_read", [40, 45])
def test_codex_turn_summary_uses_reconciled_response_fields(
    tmp_path: Path, summary_cache_read: int
) -> None:
    report = _dual(
        tmp_path,
        [record("r1", usage={**U100, "cache_read_tokens": 40})],
        [
            THREAD_ACME,
            event("turn.started"),
            event("response.completed", response_id="r1", usage=U100),
            event(
                "turn.completed",
                usage={**U100, "cache_read_tokens": summary_cache_read},
            ),
            event("turn.started"),
            event(
                "response.completed",
                response_id="r2",
                usage={**U100, "cache_read_tokens": 20},
            ),
            event("turn.completed"),
        ],
    )

    consistent = summary_cache_read == 40
    pct = 100.0 if consistent else None
    assert digest(report) == Digest(2, 2, 240, pct, consistent)
    assert report["summary"]["tokens"]["cache_read_tokens"] == 60
    by_root = {source["root"]: source["errors"] for source in report["sources"]}
    assert not by_root["rollout"]
    unexplained = (
        "unexplained delta of 5 tokens over observed responses (cache_read_tokens)"
    )
    assert any(unexplained in error for error in by_root["exec"]) is not consistent
    if consistent:
        assert not by_root["exec"]


@pytest.mark.parametrize(
    ("input_count", "output_count", "reported_total"),
    [(100, 20, None), (100, 20, 130), (0, 0, 5000)],
    ids=["complementary", "conflicting-total", "context-estimate"],
)
def test_codex_turn_summary_uses_complementary_response_counts(
    tmp_path: Path, input_count: int, output_count: int, reported_total: int | None
) -> None:
    rollout_usage = usage(input_count)
    if reported_total is not None:
        rollout_usage["total_tokens"] = reported_total
    turn = usage(input_count, output_count, total_tokens=input_count + output_count)
    report = _dual(
        tmp_path,
        [record("r1", usage=rollout_usage)],
        [
            THREAD_ACME,
            event("turn.started"),
            event(
                "response.completed", response_id="r1", usage=usage(None, output_count)
            ),
            event("turn.completed", usage=turn),
        ],
    )

    summary = report["summary"]
    measured = input_count + output_count > 0
    assert summary["turns_total"] == 1
    assert summary["turns_with_usage"] == int(measured)
    assert summary["tokens"]["input_tokens"] == (input_count if measured else None)
    assert summary["tokens"]["output_tokens"] == (output_count if measured else None)
    assert summary["tokens"]["total_tokens"] == (120 if measured else None)
    if reported_total is None:
        assert not errors(report)
        assert summary["coverage"]["turns_pct"] == 100.0
        assert summary["cost"]["complete"] is True
    else:
        expected = "response 'r1' has conflicting total_tokens"
        assert any(expected in error for error in errors(report))
        assert summary["cost"]["complete"] is False


@pytest.mark.parametrize("rollout_complete", [False, True], ids=["partial", "complete"])
@pytest.mark.parametrize(
    "checkpoint_extra", [None, 0, 25], ids=["no-checkpoint", "matching", "gap"]
)
def test_codex_reconciles_anonymous_turn_and_keyed_response(
    tmp_path: Path, rollout_complete: bool, checkpoint_extra: int | None
) -> None:
    payload: LogRow = {"usage": usage(100, 20 if rollout_complete else None)}
    if checkpoint_extra is not None:
        payload["thread_token_usage"] = usage(103 + checkpoint_extra, 22)
    report = _dual(
        tmp_path,
        [record("r1", **payload)],
        [
            THREAD_ACME,
            event("turn.started"),
            event("turn.completed", usage=usage(3, 2)),
            event("turn.started"),
            event("response.completed", response_id="r1", usage=usage(None, 20)),
            event("turn.completed", usage=U100),
        ],
    )

    summary = report["summary"]
    assert summary["tokens"]["input_tokens"] == 103
    assert summary["tokens"]["output_tokens"] == 22
    gap = bool(checkpoint_extra)
    assert digest(report) == Digest(2, 2, 125, None if gap else 100.0, not gap)
    assert len(errors(report)) == int(gap)
    incomplete = any(w["code"] == "incomplete_source" for w in report["warnings"])
    assert incomplete is gap


def test_codex_overlapping_anonymous_views_count_usage_once(tmp_path: Path) -> None:
    root = tmp_path / "codex"
    write_jsonl(root / "rollout.jsonl", [meta("shared-thread"), record(usage=U100)])
    write_jsonl(root / "exec.jsonl", [THREAD, event("turn.completed", usage=U100)])
    report = analyze(tmp_path, "--codex-root", root)
    assert report["summary"]["tokens"]["total_tokens"] == 120
    assert (
        report["summary"]["turns_total"] == report["summary"]["turns_with_usage"] == 1
    )
    assert not errors(report)


def test_codex_partial_responses_do_not_double_count_anonymous_usage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    write_jsonl(
        root / "rollout.jsonl",
        [
            meta("shared-thread"),
            token_count(last_token_usage=U100),
            record("r1", usage=usage(100)),
        ],
    )
    write_jsonl(
        root / "exec.jsonl",
        [THREAD, event("response.completed", response_id="r1", usage=usage(None, 20))],
    )

    summary = analyze(tmp_path, "--codex-root", root)["summary"]
    assert summary["turns_total"] == 2
    assert summary["turns_with_usage"] == 1
    assert summary["tokens"]["input_tokens"] == 100
    assert summary["tokens"]["output_tokens"] == 20
    assert summary["tokens"]["total_tokens"] == 120


@pytest.mark.parametrize(
    ("turn_usage", "field", "delta"),
    [
        (U100, None, 0),
        (usage(150, 30), "total_tokens", 60),
        (usage(total_tokens=180), "total_tokens", 60),
        (usage(150), "input_tokens", 50),
        (usage(None, 30), "output_tokens", 10),
        (usage(cached_input_tokens=15), "cache_read_tokens", 5),
        (usage(cache_write_input_tokens=4), "cache_write_tokens", 3),
        (usage(reasoning_output_tokens=7), "reasoning_tokens", 5),
    ],
)
def test_codex_anonymous_turn_summary_reports_unexplained_response_usage(
    tmp_path: Path, turn_usage: LogRow, field: str | None, delta: int
) -> None:
    response = usage(
        100, 20, cache_read_tokens=10, cache_write_tokens=1, reasoning_tokens=2
    )
    write_jsonl(
        tmp_path / "codex" / "exec.jsonl",
        [
            THREAD,
            event("turn.started"),
            event("response.completed", response_id="r1", usage=response, **ACME),
            event("turn.completed", usage=turn_usage),
        ],
    )

    report = analyze(tmp_path, "--codex-root", tmp_path / "codex")
    assert report["summary"]["tokens"] == tokens(100, 20, 10, 1, 2, 120)
    pct = None if delta else 100.0
    assert digest(report) == Digest(1, 1, 120, pct, not delta)
    found = report["sources"][0]["errors"]
    if delta:
        expected = (
            f"unexplained delta of {delta} tokens over observed responses ({field})"
        )
        assert any(expected in error for error in found)
    else:
        assert not found


@pytest.mark.parametrize("separate_roots", [False, True])
@pytest.mark.parametrize("replay", [False, True])
def test_codex_rollout_fragments_merge_by_response_id(
    tmp_path: Path, separate_roots: bool, replay: bool
) -> None:
    root = tmp_path / "codex"
    other = tmp_path / "codex-other" if separate_roots else root
    header = meta("shared-thread", **ACME_CODEX)
    first = record("response-1", usage=U100, thread_token_usage=U100)
    second = record(
        "response-2", usage=usage(200, 30), thread_token_usage=usage(300, 50)
    )
    write_jsonl(root / "rollout-1.jsonl", [header, first])
    write_jsonl(other / "rollout-2.jsonl", [header, *[first] * replay, second])

    flags = ["--codex-root", root]
    if separate_roots:
        flags += ["--codex-root", other]
    report = analyze(tmp_path, *flags)
    assert digest(report) == Digest(2, 2, 350, 100.0, True)
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(400 / 1e6)


def test_codex_unidentified_rollout_fragments_invalidate_complete_coverage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    for index, input_tokens in enumerate((100, 200), start=1):
        write_jsonl(
            root / f"rollout-{index}.jsonl",
            [
                meta("shared-thread"),
                token_count(last_token_usage=usage(input_tokens, 20)),
            ],
        )

    report = analyze(tmp_path, "--codex-root", root)
    assert any("ambiguous" in error for error in report["sources"][0]["errors"])
    assert report["summary"]["coverage"]["turns_pct"] is None
    assert report["summary"]["cost"]["complete"] is False


@pytest.mark.parametrize("replay", [False, True])
def test_codex_rollout_metadata_requires_the_same_response_id(
    tmp_path: Path, replay: bool
) -> None:
    root = tmp_path / "codex"
    header = meta("shared-thread")
    first = record("r1", usage=usage(300, 20))
    second = record("r2", usage=usage(200, 30), **ACME_CODEX)
    duplicate = record("r1", usage=None, **ACME_CODEX)
    write_jsonl(root / "rollout-1.jsonl", [header, first])
    write_jsonl(root / "rollout-2.jsonl", [header, second, *[duplicate] * replay])

    summary = analyze(tmp_path, "--codex-root", root)["summary"]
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
    rollout = event_type == "token_usage_record"
    prefix = [meta("shared-thread")] if rollout else [THREAD]
    if event_type == "response.completed":
        prefix.append(event("turn.started"))

    def response(response_id: str, **fields: object) -> LogRow:
        if rollout:
            return record(response_id, **fields)
        return event(event_type, response_id=response_id, **fields)

    missing_usage = {} if event_type == "turn.completed" else {"usage": None}
    missing = response("r2", latency_ms=420, **missing_usage)
    checkpoint = usage(150, 30)
    first = response("r1", usage=U100, thread_token_usage=checkpoint)
    observed = [first, *[response("r2", usage=usage(50, 10))] * replay]
    root = tmp_path / "codex"
    if across_files:
        if event_type == "response.completed":
            observed.append(event("turn.completed", usage=checkpoint))
        write_jsonl(root / "fragment-1.jsonl", [*prefix, missing])
        write_jsonl(root / "fragment-2.jsonl", [*prefix, *observed])
    else:
        write_jsonl(root / "fragment.jsonl", [*prefix, missing, *observed])

    summary = analyze(tmp_path, "--codex-root", root)["summary"]
    assert summary["turns_total"] == 2
    assert summary["turns_with_usage"] == (2 if replay else 1)
    discrepancy = across_files and event_type == "response.completed" and not replay
    expected_pct = None if discrepancy else 100.0 if replay else 50.0
    assert summary["coverage"]["turns_pct"] == expected_pct
    assert summary["tokens"]["total_tokens"] == (180 if replay else 120)
    assert summary["latency_ms"]["total_ms"] == 420


@pytest.mark.parametrize("anonymous_delta", [False, True])
def test_codex_anonymous_token_record_cannot_replace_an_identified_response(
    tmp_path: Path, anonymous_delta: bool
) -> None:
    anonymous: LogRow = {"thread_token_usage": usage(200, 40)}
    if anonymous_delta:
        anonymous["usage"] = U100
    write_jsonl(
        tmp_path / "codex" / "rollout.jsonl",
        [meta("shared-thread"), record("r1", usage=U100), record(**anonymous)],
    )

    summary = analyze(tmp_path, "--codex-root", tmp_path / "codex")["summary"]
    assert summary["tokens"]["total_tokens"] == (240 if anonymous_delta else 120)
    assert summary["coverage"]["turns_pct"] == (100.0 if anonymous_delta else None)


SQLITE_LOGS: dict[str, list[LogRow]] = {
    "empty": [],
    "header": [meta("sqlite-thread")],
    "failure": [
        event("thread.started", thread_id="sqlite-thread"),
        event("turn.failed"),
    ],
    "response": [meta("sqlite-thread"), record("r1", usage=None)],
}


@pytest.mark.parametrize(
    ("log", "total", "turns", "pct"),
    [
        ("empty", 73, 1, 100.0),
        ("header", 73, 1, 100.0),
        ("failure", 73, 2, 50.0),
        ("response", None, 1, 0.0),
    ],
)
def test_codex_sqlite_fills_absent_usage_without_erasing_failed_turns(
    tmp_path: Path, log: str, total: int | None, turns: int, pct: float
) -> None:
    root = tmp_path / "codex"
    rollout = write_jsonl(root / "rollout-empty.jsonl", SQLITE_LOGS[log])
    if log == "empty":  # a log holding one blank line has no rows
        rollout.write_text("\n", encoding="utf-8")
    _sqlite_threads(
        root / "state_5.sqlite",
        "id TEXT, rollout_path TEXT, tokens_used INTEGER",
        ("sqlite-thread", rollout.name, 73),
    )

    (only,) = analyze(tmp_path, "--codex-root", root)["tasks"]
    assert only["sessions"] == ["sqlite-thread"]
    assert only["tokens"]["total_tokens"] == total
    assert only["tokens"]["input_tokens"] is None
    assert only["coverage"]["turns_with_usage"] == int(total is not None)
    assert only["coverage"]["turns_total"] == turns
    assert only["coverage"]["pct"] == pct
    assert only["cost"]["total_usd"] is None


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

    def observed_connect(database: str, *, uri: bool = False) -> sqlite3.Connection:
        db = connect(database, uri=uri)
        db.set_trace_callback(lambda _statement: observed.update(root.iterdir()))
        return db

    with patch("sqlite3.connect", side_effect=observed_connect):
        report = analyze(tmp_path, "--codex-root", root)

    assert report["summary"]["tokens"]["total_tokens"] == 64
    assert observed == {database}
    assert set(root.iterdir()) == {database}
    assert database.read_bytes() == before


def test_codex_partial_usage_does_not_invent_missing_input(tmp_path: Path) -> None:
    partial = usage(None, 20, cached_input_tokens=30, total_tokens=90)
    write_jsonl(
        tmp_path / "codex" / "exec.jsonl",
        [
            event("thread.started", thread_id="partial"),
            event("turn.completed", usage=partial, **ACME_CODEX),
        ],
    )
    summary = analyze(tmp_path, "--codex-root", tmp_path / "codex")["summary"]
    assert summary["tokens"] == tokens(None, 20, 30)
    assert summary["turns_with_usage"] == 0
    assert summary["cost"]["total_usd"] is None


def test_nested_codex_roots_keep_same_named_logs_as_distinct_threads(
    tmp_path: Path,
) -> None:
    root = tmp_path / "codex"
    child = root / "project"
    for directory in (root, child):
        write_jsonl(
            directory / "exec.jsonl",
            [event("response.completed", response_id="r1", usage=usage(7, 3))],
        )

    report = analyze(tmp_path, "--codex-root", root, "--codex-root", child)
    assert report["summary"]["turns_total"] == 2
    assert report["summary"]["tokens"]["total_tokens"] == 20
