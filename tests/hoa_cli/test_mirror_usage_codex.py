"""`hoa mirror analyze` on Codex rollouts and the SQLite thread store."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.hoa_cli.mirror_usage_support import (
    ACME_CODEX,
    Digest,
    LogRow,
    analyze,
    digest,
    meta,
    record,
    task,
    token_count,
    tokens,
    usage,
    write_jsonl,
)

U100 = usage(100, 20)


def _sqlite_threads(path: Path, columns: str, *rows: tuple[object, ...]) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"CREATE TABLE threads ({columns})")
        marks = ", ".join("?" * len(rows[0]))
        db.executemany(f"INSERT INTO threads VALUES ({marks})", rows)
        db.commit()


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
    # A response record with inclusive OpenAI token buckets.
    stream = usage(
        1000,
        200,
        cached_input_tokens=400,
        cache_write_input_tokens=100,
        reasoning_output_tokens=80,
    )
    write_jsonl(
        codex / "rollout-stream.jsonl",
        [
            meta("stream-1", task_id="task-stream", **ACME_CODEX),
            record("r1", usage=stream),
        ],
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
    # OpenAI inclusive buckets: total = input + output = 1200 (not 1780).
    assert task(report, "task-stream")["tokens"] == tokens(
        1000, 200, 400, 100, 80, 1200
    )
    (sqlite_task,) = [t for t in report["tasks"] if "codex:sql-1" in t["sessions"]]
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
def test_codex_explicit_response_without_usage_counts_until_replayed(
    tmp_path: Path, across_files: bool, replay: bool
) -> None:
    prefix = [meta("shared-thread")]
    missing = record("r2", latency_ms=420, usage=None)
    first = record("r1", usage=U100, thread_token_usage=usage(150, 30))
    observed = [first, *[record("r2", usage=usage(50, 10))] * replay]
    root = tmp_path / "codex"
    if across_files:
        write_jsonl(root / "fragment-1.jsonl", [*prefix, missing])
        write_jsonl(root / "fragment-2.jsonl", [*prefix, *observed])
    else:
        write_jsonl(root / "fragment.jsonl", [*prefix, missing, *observed])

    summary = analyze(tmp_path, "--codex-root", root)["summary"]
    assert summary["turns_total"] == 2
    assert summary["turns_with_usage"] == (2 if replay else 1)
    assert summary["coverage"]["turns_pct"] == (100.0 if replay else 50.0)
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
    "response": [meta("sqlite-thread"), record("r1", usage=None)],
}


@pytest.mark.parametrize(
    ("log", "total", "turns", "pct"),
    [
        ("empty", 73, 1, 100.0),
        ("header", 73, 1, 100.0),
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
    assert only["sessions"] == ["codex:sqlite-thread"]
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
        tmp_path / "codex" / "rollout-partial.jsonl",
        [meta("partial", **ACME_CODEX), record("r1", usage=partial)],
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
            directory / "rollout.jsonl",
            [record("r1", usage=usage(7, 3))],
        )

    report = analyze(tmp_path, "--codex-root", root, "--codex-root", child)
    assert report["summary"]["turns_total"] == 2
    assert report["summary"]["tokens"]["total_tokens"] == 20
