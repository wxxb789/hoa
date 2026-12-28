"""`hoa mirror analyze` on OMP, Pi, Claude, AGY and GDD logs: normalization and attribution."""

from __future__ import annotations

import io
from contextlib import redirect_stderr
from pathlib import Path

import pytest

from hoa_cli.cli import main
from tests.hoa_cli.mirror_usage_support import (
    ACME,
    ACME_CODEX,
    GDD_COLUMNS,
    LogRow,
    analyze,
    assistant,
    event,
    gdd_dispatch,
    gdd_state,
    meta,
    task,
    token_count,
    tokens,
    usage,
    write_jsonl,
)

OMP_USAGE = {"input": 900, "output": 100}


def _agy_transcript(root: Path, conversation: str) -> Path:
    return (
        root
        / "brain"
        / conversation
        / ".system_generated"
        / "logs"
        / "transcript_full.jsonl"
    )


def _claude(session: str | None = None, **message: object) -> LogRow:
    row: LogRow = {"type": "assistant", "message": message}
    if session is not None:
        row["sessionId"] = session
    return row


def test_omp_pi_usage_normalization_and_subagent_worker_attribution(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    first = {"input": 100, "output": 50, "cacheRead": 30, "cacheWrite": 10}
    write_jsonl(
        root / "omp" / "project" / "parent.jsonl",
        [
            event("session", id="omp-parent", task_id="task-1", role="parent"),
            assistant(
                latency_ms=12.5,
                usage={**first, "reasoning": 5, "totalTokens": 190},
                **ACME,
            ),
            assistant(usage={"input": 10, "output": 5}, **ACME),
        ],
    )
    write_jsonl(
        root / "omp" / "project" / "parent" / "subagent.jsonl",
        [
            event(
                "session", id="omp-worker", parentSession="omp-parent", role="worker"
            ),
            assistant(usage={"input": 20, "output": 10, "cacheRead": 5}, **ACME),
        ],
    )
    pi_usage = {"input": 40, "output": 15, "cacheRead": 10, "cacheWrite": 5}
    write_jsonl(
        root / "pi" / "project" / "pi-session.jsonl",
        [
            event("session", id="pi-1", task_id="task-pi"),
            assistant(usage=pi_usage, **ACME),
        ],
    )
    report = analyze(tmp_path, "--logs-root", root)
    assert report["data_origin"] == "synthetic"
    schema = report["token_schema"]["total_tokens"]
    assert schema.startswith("input_tokens + output_tokens")
    summary = report["summary"]
    # OMP parent: input 100+30+10=140, output 50, total 190; then 10/5; worker 25/10; Pi 55/15.
    assert summary["tokens"] == tokens(230, 80, 45, 15, 5, 310)
    assert summary["coverage"] == {"turns_pct": 100.0, "sessions_pct": 100.0}
    assert summary["turns_total"] == summary["turns_with_usage"] == 4
    assert summary["latency_ms"]["records_with_latency"] == 1
    assert summary["latency_ms"]["total_ms"] == pytest.approx(12.5)
    omp = task(report, "task-1")
    assert omp["roles"]["parent"]["tokens"]["total_tokens"] == 205
    assert omp["roles"]["worker"]["tokens"]["total_tokens"] == 35
    assert omp["tokens"]["total_tokens"] == 240
    assert omp["cost"]["priced"]["records"] == 3
    pi = task(report, "task-pi")
    assert pi["roles"]["parent"]["tokens"] == tokens(55, 15, 10, 5, None, 70)


def test_claude_cache_subsets_not_double_counted_and_stdout_capture_unsupported(
    tmp_path: Path,
) -> None:
    claude_usage = usage(
        10,
        30,
        cache_read_input_tokens=20,
        cache_creation_input_tokens=5,
        reasoning_tokens=4,
    )
    message = {"role": "assistant", "usage": claude_usage, "latency_ms": 7.5, **ACME}
    write_jsonl(
        tmp_path / "cohort" / "claude" / "project" / "c1.jsonl",
        [{**_claude("claude-1", **message), "task_id": "task-claude"}],
    )
    report = analyze(tmp_path, "--logs-root", tmp_path / "cohort")
    assert report["summary"]["tokens"] == tokens(35, 30, 20, 5, 4, 65)
    expected_usd = (10 * 1.0 + 20 * 0.1 + 5 * 0.5 + 30 * 2.0) / 1e6
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(expected_usd)

    # A stream-json stdout capture is not a session log: its result usage and cost are unread.
    capture = tmp_path / "capture"
    write_jsonl(
        capture / "claude" / "project" / "r1.jsonl",
        [
            event("system", subtype="init", session_id="claude-r"),
            event(
                "result",
                subtype="success",
                session_id="claude-r",
                total_cost_usd=99.0,
                usage=usage(4, 2),
            ),
        ],
    )
    [source] = analyze(tmp_path, "--logs-root", capture)["sources"]
    assert source["turns_total"] == 0
    assert source["unsupported"] == [
        "unsupported: claude stream-json stdout capture is not a session log"
    ]


def test_missing_usage_stays_null_and_reports_partial_coverage(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    write_jsonl(
        missing / "omp" / "project" / "s1.jsonl",
        [event("session", id="miss-1", task_id="task-missing"), assistant(**ACME)],
    )
    report = analyze(tmp_path, "--logs-root", missing)
    summary = report["summary"]
    assert summary["tokens"] == tokens()
    assert summary["coverage"]["turns_pct"] == 0.0
    assert summary["cost"]["unknown"]["records"] == 1
    assert summary["cost"]["unknown"]["usd"] is None
    assert summary["cost"]["total_usd"] is None
    assert summary["cost"]["complete"] is False
    assert any(w["code"] == "missing_usage" for w in report["warnings"])

    partial = tmp_path / "partial"
    write_jsonl(
        partial / "omp" / "project" / "s1.jsonl",
        [
            event("session", id="partial-1", task_id="task-partial"),
            assistant(usage={"input": 100, "output": 50}, **ACME),
            assistant(usage={"input": 20}, **ACME),
        ],
    )
    report = analyze(tmp_path, "--logs-root", partial)
    summary = report["summary"]
    assert summary["turns_total"] == 2
    assert summary["turns_with_usage"] == 1
    assert summary["coverage"]["turns_pct"] == 50.0
    assert summary["tokens"]["total_tokens"] == 150
    assert summary["cost"]["total_usd"] is None
    assert summary["cost"]["complete"] is False
    distribution = report["distributions"]["task_total_tokens"]
    assert distribution["n"] == 0
    assert distribution["excluded_unknown"] == 1


@pytest.mark.parametrize("source", ["omp", "pi"])
def test_nested_subagents_forks_and_new_session_headers(
    tmp_path: Path, source: str
) -> None:
    root = tmp_path / "cohort"
    project = root / source / "project"
    parent = project / "parent.session.jsonl"

    def turn(entry_id: str) -> LogRow:
        row = assistant(usage={"input": 7, "output": 3})
        return {**row, "id": entry_id, "timestamp": "2026-12-01T10:00:00Z"}

    write_jsonl(
        parent,
        [event("session", id="parent-id", task_id="parent-task"), turn("a1")],
    )
    # A fork copies the parent's entries with their ids; its header names the parent.
    # It is not a subagent, and the copied entry is counted once.
    parent_ref = str(parent) if source == "omp" else parent.name
    fork_header = event(
        "session", id="fork-id", task_id="fork-task", parentSession=parent_ref
    )
    write_jsonl(project / "fork.jsonl", [fork_header, turn("a1"), turn("a2")])
    # A subagent lives in `<parent>/` beside the parent's file.
    write_jsonl(
        project / "parent.session" / "nested.jsonl",
        [event("session", id="nested-worker"), turn("w1")],
    )
    write_jsonl(
        project / "multi.jsonl",
        [
            event("session", id="first-session", task_id="first-task"),
            turn("m1"),
            event("session", id="second-session", task_id="second-task"),
            turn("m1"),
        ],
    )

    report = analyze(tmp_path, "--logs-root", root)
    tasks = {t["task_id"]: t for t in report["tasks"]}
    assert set(tasks) == {"parent-task", "fork-task", "first-task", "second-task"}
    assert tasks["parent-task"]["roles"]["worker"]["tokens"]["total_tokens"] == 10
    assert tasks["parent-task"]["tokens"]["total_tokens"] == 20
    assert tasks["fork-task"]["tokens"]["total_tokens"] == 10
    assert tasks["first-task"]["sessions"] == ["first-session"]
    assert tasks["second-task"]["sessions"] == ["second-session"]
    assert report["summary"]["turns_total"] == 5
    assert report["summary"]["coverage"]["sessions_pct"] == 100.0


def test_claude_deduplicates_assistant_messages_and_overlapping_roots(
    tmp_path: Path,
) -> None:
    root = tmp_path / "claude"
    child = root / "project"
    other = tmp_path / "claude-other"
    identified = _claude("shared", id="message-1", usage=usage(10, 5))
    unidentified = _claude("shared", usage=usage(20, 10))
    write_jsonl(child / "session.jsonl", [identified, unidentified])
    write_jsonl(
        other / "export.jsonl", [identified, {**identified, "sessionId": "distinct"}]
    )

    flags = ["--claude-root", root, "--claude-root", child, "--claude-root", other]
    report = analyze(tmp_path, *flags)
    assert sum(source["files"] for source in report["sources"]) == 2
    totals = {t["task_id"]: t["tokens"]["total_tokens"] for t in report["tasks"]}
    assert totals == {"claude:shared": 45, "claude:distinct": 15}
    assert report["summary"]["turns_total"] == 3


def test_claude_agent_log_is_a_worker_not_the_parent_session(tmp_path: Path) -> None:
    project = tmp_path / "claude" / "project"
    subagents = project / "parent" / "subagents"
    parent = _claude("parent", id="message-1", usage=usage(10, 5))
    worker = {
        **_claude("parent", id="message-1", usage=usage(7, 3)),
        "agentId": "worker",
    }
    write_jsonl(project / "parent.jsonl", [{**parent, "task_id": "shared-task"}])
    write_jsonl(subagents / "agent-worker.jsonl", [{**worker, "isSidechain": True}])
    write_jsonl(subagents / "agent-legacy.jsonl", [_claude(usage=usage(3, 2))])
    write_jsonl(subagents / "worker-export.jsonl", [worker])

    (only,) = analyze(tmp_path, "--claude-root", tmp_path / "claude")["tasks"]
    assert only["task_id"] == "shared-task"
    assert len(only["sessions"]) == 3
    assert only["roles"]["parent"]["tokens"]["total_tokens"] == 15
    assert only["roles"]["worker"]["tokens"]["total_tokens"] == 15


# (stage, base, head, rounds_simplify, rounds_review, findings, next_action, note)
LEDGER = [
    ("implement", "aaa", "bbb", 0, 0, 0, "verify", "run=run-impl"),
    ("implement", "aaa", "bbb", 0, 0, 0, "verify", "exit=0 dur=2.5 head=bbb"),
    ("verify", "bbb", "ccc", 0, 0, 0, "review", "run=run-verify"),
    ("review", "ccc", "ddd", 0, 1, 2, "fix", "run=run-review"),
    ("implement", "ddd", "eee", 0, 1, 1, "review", "run=run-retry"),
    ("fix", "eee", "fff", 1, 1, 0, "review", "run=run-fix"),
    ("review", "fff", "ggg", 1, 2, 0, "gates", "run=run-missing"),
]
# run name -> (input, output, cache_read, total, duration_s)
RUNS = {
    "run-impl": (190, 50, 30, 270, 2.5),
    "run-verify": (10, 20, 0, 30, 1.0),
    "run-review": (5, 5, 0, 10, 1.0),
    "run-retry": (20, 10, 0, 30, 1.0),
    "run-fix": (7, 3, 0, 10, 0.5),
    # An all-zero placeholder is missing usage, not an explicit zero.
    "run-zero": (0, 0, 0, 0, 0.2),
}


def test_gdd_ledger_and_run_state_attribution_roles_retries_review_rework(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    root.mkdir()
    (root / "ledger.tsv").write_text(
        GDD_COLUMNS
        + "".join(
            f"2026-12-21T01:{5 * i:02}:00+00:00\tacme-demo\t0002\t{stage}\t{base}\t{head}"
            f"\t-\t-\t{simplify}\t{review}\t{findings}\t{action}\t{note}\n"
            for i, (stage, base, head, simplify, review, findings, action, note) in (
                enumerate(LEDGER)
            )
        ),
        encoding="utf-8",
    )
    for name, (inp, out, cache, total, duration) in RUNS.items():
        counts = usage(inp, out, cache_read_tokens=cache, total_tokens=total)
        gdd_state(
            root,
            name,
            None,
            usage=counts,
            day="2026-12-21",
            duration_s=duration,
            agent="omp",
            run_dir=None,  # older states name no run_dir
        )

    report = analyze(tmp_path, "--logs-root", root)
    gdd = task(report, "gdd:acme-demo:0002")
    roles = gdd["roles"]
    assert roles["stages"]["tokens"] == tokens(230, 70, 30, None, None, 300)
    assert roles["review"]["tokens"]["total_tokens"] == 10
    assert roles["retries"]["coverage"]["turns_total"] == 2
    assert roles["retries"]["coverage"]["turns_with_usage"] == 1
    assert roles["retries"]["tokens"]["total_tokens"] == 30
    assert roles["rework"]["tokens"]["total_tokens"] == 10
    assert gdd["tokens"]["total_tokens"] == 350
    assert gdd["coverage"] == {
        "turns_total": 6,
        "turns_with_usage": 5,
        "turns_with_token_breakdown": 5,
        "pct": pytest.approx(83.3333, abs=0.001),
    }
    assert gdd["stages"]["implement"] == {"attempts": 2, "roles": ["stages", "retries"]}
    assert gdd["stages"]["review"] == {"attempts": 2, "roles": ["review", "retries"]}
    assert gdd["stages"]["fix"] == {"attempts": 1, "roles": ["rework"]}
    assert gdd["retry_attempts"] == 2
    # run-zero has no linked ledger row and no usage.
    assert report["summary"]["tokens"]["total_tokens"] == 350
    zero = next(t for t in report["tasks"] if "run-zero" in t["sessions"])
    assert zero["coverage"]["turns_with_usage"] == 0
    assert zero["tokens"]["total_tokens"] is None


RUN = "demo-0002-implement-a1"
U120 = usage(100, 20, total_tokens=120)


@pytest.mark.parametrize("has_run_usage", [False, True])
def test_gdd_codex_dispatch_uses_one_inclusive_run_or_raw_session(
    tmp_path: Path, has_run_usage: bool
) -> None:
    root = tmp_path / "cohort"
    run_usage = usage(1000, 200, cache_read_tokens=400, total_tokens=1200)
    recorded = run_usage if has_run_usage else dict.fromkeys(run_usage, 0)
    gdd_state(root, RUN, "codex-thread", agent="Codex", usage=recorded)
    gdd_dispatch(root, RUN)
    stream = usage(1100, 250, cached_input_tokens=500)
    write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            event("thread.started", thread_id="codex-thread"),
            event("turn.started"),
            event("turn.completed", usage=stream, **ACME_CODEX),
        ],
    )

    (gdd,) = analyze(tmp_path, "--logs-root", root)["tasks"]
    assert gdd["task_id"] == "gdd:demo:0002"
    assert gdd["sessions"] == ["codex-thread"]
    assert gdd["stages"]["implement"] == {"attempts": 1, "roles": ["stages"]}
    assert gdd["retry_attempts"] == 0
    assert gdd["coverage"]["turns_with_usage"] == gdd["coverage"]["turns_total"] == 1
    assert gdd["tokens"]["input_tokens"] == (1000 if has_run_usage else 1100)
    assert gdd["tokens"]["cache_read_tokens"] == (400 if has_run_usage else 500)
    assert gdd["tokens"]["total_tokens"] == (1200 if has_run_usage else 1350)
    expected_usd = (1040 if has_run_usage else 1150) / 1e6
    assert gdd["cost"]["total_usd"] == pytest.approx(expected_usd)


def test_terminal_gdd_totals_do_not_erase_failed_turn_from_codex_stream(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    gdd_state(root, RUN, "codex-thread", usage=U120)
    gdd_dispatch(root, RUN)
    write_jsonl(
        root / "codex" / "rollout.jsonl",
        [meta("codex-thread"), token_count(total_token_usage=U120)],
    )
    write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            event("thread.started", thread_id="codex-thread"),
            event("turn.completed", usage=U120),
            event("turn.failed"),
        ],
    )

    report = analyze(tmp_path, "--logs-root", root)
    (gdd,) = report["tasks"]
    assert gdd["task_id"] == "gdd:demo:0002"
    assert gdd["tokens"]["total_tokens"] == 120
    assert gdd["coverage"]["pct"] == report["summary"]["coverage"]["turns_pct"] == 50.0
    assert gdd["stages"]["implement"] == {"attempts": 1, "roles": ["stages"]}
    assert report["summary"]["sessions"] == 1
    assert report["summary"]["cost"]["complete"] is False


def test_gdd_resumed_codex_attempts_count_each_run_not_the_overlapping_raw_thread(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    runs = {
        "demo-0002-implement-a1": U120,
        "demo-0002-implement-a2": usage(200, 30, total_tokens=230),
    }
    for index, (name, counts) in enumerate(runs.items()):
        resumed = "codex-thread" if index else None
        gdd_state(
            root,
            name,
            "codex-thread",
            usage=counts,
            start_second=2 * index,
            resumed_from=resumed,
        )
    gdd_dispatch(root, *runs)
    write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            event("thread.started", thread_id="codex-thread"),
            *(event("turn.completed", usage=counts) for counts in runs.values()),
        ],
    )

    report = analyze(tmp_path, "--logs-root", root)
    (gdd,) = report["tasks"]
    assert gdd["task_id"] == "gdd:demo:0002"
    assert gdd["sessions"] == ["codex-thread"]
    assert gdd["retry_attempts"] == 1
    assert gdd["coverage"]["turns_total"] == gdd["coverage"]["turns_with_usage"] == 2
    assert gdd["roles"]["stages"]["tokens"]["total_tokens"] == 120
    assert gdd["roles"]["retries"]["tokens"]["total_tokens"] == 230
    assert report["summary"]["tokens"]["total_tokens"] == 350
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(400 / 1e6)


def test_gdd_running_snapshot_does_not_use_provisional_state_or_raw_usage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    gdd_state(root, RUN, "codex-thread", state="running", usage=U120)
    gdd_dispatch(root, RUN)
    write_jsonl(
        root / "codex" / "exec.jsonl",
        [
            event("thread.started", thread_id="codex-thread"),
            event("turn.completed", usage=U120, duration_ms=23),
        ],
    )

    report = analyze(tmp_path, "--logs-root", root)
    (gdd,) = report["tasks"]
    assert gdd["task_id"] == "gdd:demo:0002"
    assert gdd["coverage"]["turns_total"] == 1
    assert gdd["coverage"]["turns_with_usage"] == 0
    assert gdd["tokens"] == tokens()
    assert gdd["cost"]["complete"] is False
    assert gdd["cost"]["total_usd"] is None
    assert report["summary"]["latency_ms"]["records_with_latency"] == 0


def _ledger_row(stage: bytes, tail: bytes) -> bytes:
    return b"2026-01-01T11:00:00Z\tdemo\t0002\t" + stage + tail


AAA_VERIFY = b"\taaa\tbbb\t-\t-\t0\t0\t0\tverify"


@pytest.mark.parametrize(
    ("bad_row", "error"),
    [
        (_ledger_row(b"implement", b""), "expected 13 columns, got 4"),
        (_ledger_row(b"implement", AAA_VERIFY + b"\texit=0 \xff"), "invalid UTF-8"),
        (
            _ledger_row(b"", AAA_VERIFY + b"\trun=lost\n"),
            "invalid dispatch stage ''",
        ),
        (
            _ledger_row(b"bogus", AAA_VERIFY + b"\trun=lost\n"),
            "invalid dispatch stage 'bogus'",
        ),
    ],
)
def test_corrupt_gdd_ledger_invalidates_cohort_and_breakdown_costs(
    tmp_path: Path, bad_row: bytes, error: str
) -> None:
    root = tmp_path / "cohort"
    gdd_state(root, RUN, "codex-thread", usage=U120)
    ledger = gdd_dispatch(root, RUN)
    ledger.write_bytes(ledger.read_bytes() + bad_row)

    report = analyze(tmp_path, "--logs-root", root)
    (source,) = [s for s in report["sources"] if s["source"] == "gdd-ledger"]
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
    gdd_state(root, RUN, "codex-thread", usage=U120)
    with gdd_dispatch(root, RUN).open("a", encoding="utf-8") as ledger:
        for stage in ("contract", "gates", "pr", "merge", "close", "reset", "verify"):
            ledger.write(
                f"2026-01-01T11:00:00Z\tdemo\t0002\t{stage}\taaa\tbbb\t-\t-\t0\t0\t0"
                "\t-\tcompleted\n"
            )

    summary = analyze(tmp_path, "--logs-root", root)["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert summary["coverage"]["turns_pct"] == 100.0
    assert summary["cost"]["total_usd"] == pytest.approx(140 / 1e6)


@pytest.mark.parametrize("source", ["gdd-runs", "codex"])
def test_invalid_utf8_usage_source_preserves_observed_tokens_but_not_completion(
    tmp_path: Path, source: str
) -> None:
    root = tmp_path / "cohort"
    counts = usage(10, 5, total_tokens=15)
    invalid = (
        b'{"type":"turn.completed","description":"\xff",'
        b'"usage":{"input_tokens":100,"output_tokens":50}}\n'
    )
    if source == "gdd-runs":
        gdd_state(root, "valid-run", "valid-thread", usage=counts)
        bad_state = root / "gdd-runs" / "bad-run" / "state.json"
        bad_state.parent.mkdir(parents=True)
        bad_state.write_bytes(invalid)
    else:
        log = write_jsonl(
            root / "codex" / "exec.jsonl",
            [
                event("thread.started", thread_id="valid-thread"),
                event("turn.completed", usage=counts, **ACME_CODEX),
            ],
        )
        header, valid = log.read_bytes().split(b"\n", 1)
        log.write_bytes(header + b"\n" + invalid + valid)

    report = analyze(tmp_path, "--logs-root", root)
    assert any(s["errors"] for s in report["sources"] if s["source"] == source)
    summary = report["summary"]
    assert summary["tokens"]["total_tokens"] == 15
    assert summary["coverage"] == {"turns_pct": None, "sessions_pct": None}
    assert summary["cost"]["complete"] is False
    assert summary["cost"]["total_usd"] is None


@pytest.mark.parametrize(("agent", "total"), [("codex", 1250), ("unrecognized", None)])
def test_gdd_cache_convention_and_authoritative_total(
    tmp_path: Path, agent: str, total: int | None
) -> None:
    counts = usage(1000, 200, cache_read_tokens=400, total_tokens=1250)
    gdd_state(tmp_path / "cohort", RUN, "recorded-session", agent=agent, usage=counts)

    (only,) = analyze(tmp_path, "--logs-root", tmp_path / "cohort")["tasks"]
    assert only["tokens"]["total_tokens"] == total
    assert only["tokens"]["input_tokens"] is None
    assert only["coverage"]["turns_with_usage"] == int(total is not None)
    assert only["cost"]["total_usd"] is None


def test_gdd_ambiguous_run_name_does_not_assign_a_state_to_dispatch(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort"
    for day, session_id, count in [
        ("2026-01-01", "first-thread", 10),
        ("2026-01-02", "second-thread", 20),
    ]:
        counts = usage(count, count, cache_read_tokens=0, total_tokens=count * 2)
        gdd_state(root, RUN, session_id, day=day, name=session_id, usage=counts)
    gdd_dispatch(root, RUN)

    report = analyze(tmp_path, "--logs-root", root)
    tasks = {t["task_id"]: t for t in report["tasks"]}
    ledger_task = tasks["gdd:demo:0002"]
    assert ledger_task["coverage"]["turns_total"] == 1
    assert ledger_task["coverage"]["turns_with_usage"] == 0
    assert ledger_task["tokens"]["total_tokens"] is None
    assert tasks["gdd-run:first-thread"]["tokens"]["total_tokens"] == 20
    assert tasks["gdd-run:second-thread"]["tokens"]["total_tokens"] == 40
    assert any(w["code"] == "ambiguous_gdd_run" for w in report["warnings"])


@pytest.mark.parametrize("source", ["omp", "pi", "agy"])
@pytest.mark.parametrize("child_first", [False, True])
def test_overlapping_usage_roots_count_each_file_once(
    tmp_path: Path, source: str, child_first: bool
) -> None:
    root = tmp_path / source
    child = root / "project"
    if source == "agy":
        planner = event("PLANNER_RESPONSE", **usage(900, 100))
        write_jsonl(_agy_transcript(child, "conversation-1"), [planner])
    else:
        write_jsonl(child / "logs" / "session.jsonl", [assistant(usage=OMP_USAGE)])

    first, second = (child, root) if child_first else (root, child)
    flag = f"--{source}-root"
    report = analyze(tmp_path, flag, first, flag, second)
    assert sum(entry["files"] for entry in report["sources"]) == 1
    assert report["summary"]["turns_total"] == 1
    assert report["summary"]["tokens"]["total_tokens"] == 1000


def test_nested_omp_and_agy_roots_preserve_both_sources(tmp_path: Path) -> None:
    root = tmp_path / "logs"
    agy_root = root / "agy"
    omp_turn = {**assistant(usage={"input": 100, "output": 20}), "task_id": "omp-task"}
    write_jsonl(root / "project" / "session.jsonl", [omp_turn])
    write_jsonl(
        _agy_transcript(agy_root, "agy-task"),
        [event("PLANNER_RESPONSE", **usage(50, 25))],
    )

    report = analyze(tmp_path, "--omp-root", root, "--agy-root", agy_root)
    sources = {entry["source"]: entry for entry in report["sources"]}
    for source in ("omp", "agy"):
        assert (
            sources[source]["turns_total"] == sources[source]["turns_with_usage"] == 1
        )
        assert not sources[source]["errors"]
    assert report["summary"]["coverage"]["turns_pct"] == 100.0
    totals = {t["task_id"]: t["tokens"]["total_tokens"] for t in report["tasks"]}
    assert totals == {"omp-task": 120, "agy:agy-task": 75}


@pytest.mark.parametrize(
    ("subdirectory", "owner"),
    [("pi", "pi"), ("", "omp")],
    ids=["deepest-root", "equal-root"],
)
def test_cross_source_roots_assign_a_shared_message_to_one_parser(
    tmp_path: Path, subdirectory: str, owner: str
) -> None:
    root = tmp_path / "logs"
    pi_root = root / subdirectory
    write_jsonl(pi_root / "session.jsonl", [assistant(usage={"input": 7, "output": 3})])

    report = analyze(tmp_path, "--omp-root", root, "--pi-root", pi_root)
    parsed = [(s["source"], s["files"]) for s in report["sources"] if s["files"]]
    assert parsed == [(owner, 1)]
    summary = report["summary"]
    assert summary["turns_total"] == summary["turns_with_usage"] == 1
    assert summary["tokens"]["total_tokens"] == 10


def test_cursor_usage_is_retired_from_mirror_analyze(tmp_path: Path) -> None:
    root = tmp_path / "cohort"
    cursor_dir = root / "cursor"
    write_jsonl(
        cursor_dir / "usage.jsonl",
        [
            event(
                "usage",
                session_id="cursor-1",
                task_id="task-cursor",
                usage=usage(50, 25),
            )
        ],
    )
    write_jsonl(
        _agy_transcript(root / "agy", "task-agy"),
        [
            event("USER_INPUT", content="review"),
            event("PLANNER_RESPONSE", model="fixture-model", **usage(20, 10)),
        ],
    )

    err = io.StringIO()
    with redirect_stderr(err), pytest.raises(SystemExit) as exc:
        main(["mirror", "analyze", "--cursor-root", str(cursor_dir)])
    assert exc.value.code == 2
    assert "unrecognized arguments: --cursor-root" in err.getvalue()

    report = analyze(tmp_path, "--logs-root", root)
    assert [entry["source"] for entry in report["sources"]] == ["agy"]
    assert [t["task_id"] for t in report["tasks"]] == ["agy:task-agy"]
    assert report["summary"]["tokens"] == tokens(20, 10, total=30)
    assert report["summary"]["coverage"]["turns_pct"] == 100.0
    unsupported = [w for w in report["warnings"] if w["code"] == "unsupported_source"]
    assert [(w["source"], w["path"]) for w in unsupported] == [
        ("cursor", str(cursor_dir))
    ]
    assert str(cursor_dir) in unsupported[0]["reason"]

    # A supported root enclosing `cursor/` must not parse the unanalyzed directory's files.
    write_jsonl(
        cursor_dir / "assistant.jsonl", [assistant(usage={"input": 7, "output": 3})]
    )
    report = analyze(tmp_path, "--logs-root", root, "--omp-root", root)
    omp = [(s["source"], s["files"]) for s in report["sources"] if s["source"] == "omp"]
    assert omp == [("omp", 0)]
    assert [t["task_id"] for t in report["tasks"]] == ["agy:task-agy"]
    assert report["summary"]["tokens"]["total_tokens"] == 30

    # A cohort holding only `cursor/` reports the unsupported source, not "no input logs".
    only_cursor = tmp_path / "only-cursor"
    write_jsonl(only_cursor / "cursor" / "usage.jsonl", [event("usage")])
    report = analyze(tmp_path, "--logs-root", only_cursor)
    assert report["sources"] == []
    unsupported = [w for w in report["warnings"] if w["code"] == "unsupported_source"]
    assert [w["source"] for w in unsupported] == ["cursor"]
