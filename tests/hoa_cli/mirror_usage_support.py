"""Builders for `hoa mirror analyze` usage tests: log rows, cohorts, and report digests."""

from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import patch

from hoa_cli.cli import main

# A decoded JSON object: a log row written to a fixture or a report read back.
Json = dict[str, Any]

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
# The one priced model, as each log family names it.
ACME = {"provider": "acme", "model": "fixture-model"}
ACME_CODEX = {"model_provider": "acme", "model": "fixture-model"}
GDD_COLUMNS = (
    "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\t"
    "rounds_simplify\trounds_review\tfindings\tnext_action\tnote\n"
)


def run_cli(argv: list[str], *, expected: int = 0) -> tuple[str, str]:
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


def analyze(tmp: Path, *flags: str | Path) -> Json:
    """Run `mirror analyze` on synthetic logs priced by RATES; return the JSON report."""
    rates = tmp / "rates.json"
    rates.write_text(json.dumps(RATES), encoding="utf-8")
    argv = ["mirror", "analyze", "--data-origin", "synthetic", *map(str, flags)]
    out, _ = run_cli([*argv, "--rates-file", str(rates), "--format", "json"])
    return json.loads(out)


def write_jsonl(path: Path, rows: list[Json]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def event(kind: str, **fields: object) -> Json:
    """A flat row: Codex exec stream, Claude, OMP/Pi session header, or AGY step."""
    return {"type": kind, **fields}


def wrapped(kind: str, **payload: object) -> Json:
    """A Codex rollout row whose fields sit under `payload`."""
    return {"type": kind, "payload": payload}


def meta(thread: str, **fields: object) -> Json:
    return wrapped("session_meta", id=thread, **fields)


def token_count(**info: object) -> Json:
    """A Codex rollout `token_count` event (`last_token_usage` / `total_token_usage`)."""
    return wrapped("event_msg", type="token_count", info=info)


def record(response_id: str | None = None, **payload: object) -> Json:
    """A Codex rollout `token_usage_record`; omit `response_id` for an anonymous one."""
    if response_id is not None:
        payload = {"response_id": response_id, **payload}
    return wrapped("token_usage_record", **payload)


def assistant(**message: object) -> Json:
    """An OMP/Pi assistant message; usage uses the `input`/`output` spelling."""
    return {"type": "message", "message": {"role": "assistant", **message}}


def usage(
    input_tokens: int | None = None, output_tokens: int | None = None, **more: int
) -> Json:
    """An OpenAI-style usage object holding only the counts that are given."""
    counts = {"input_tokens": input_tokens, "output_tokens": output_tokens, **more}
    return {key: value for key, value in counts.items() if value is not None}


def tokens(
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cache_read: int | None = None,
    cache_write: int | None = None,
    reasoning: int | None = None,
    total: int | None = None,
) -> Json:
    """The report's six-field token object; None is an unmeasured field."""
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "total_tokens": total,
    }


class Digest(NamedTuple):
    """The headline figures of a report summary or a task."""

    turns: int
    with_usage: int
    total: int | None
    pct: float | None
    complete: bool


def digest(report: Json) -> Digest:
    summary = report["summary"]
    return Digest(
        summary["turns_total"],
        summary["turns_with_usage"],
        summary["tokens"]["total_tokens"],
        summary["coverage"]["turns_pct"],
        summary["cost"]["complete"],
    )


def errors(report: Json) -> list[str]:
    return [error for source in report["sources"] for error in source["errors"]]


def task(report: Json, task_id: str) -> Json:
    return next(t for t in report["tasks"] if t["task_id"] == task_id)


def gdd_dispatch(root: Path, *run_names: str) -> Path:
    """A GDD ledger dispatching `implement` once per run, each ending `exit=0`."""
    rows = "".join(
        f"2026-01-01T10:00:{2 * i:02}Z\tdemo\t0002\timplement\taaa\tbbb\t-\t-\t0\t0\t0"
        f"\timplement\trun={name}\n"
        f"2026-01-01T10:00:{2 * i + 1:02}Z\tdemo\t0002\timplement\taaa\tbbb\t-\t-\t0\t0\t0"
        "\tverify\texit=0 dur=1 head=bbb\n"
        for i, name in enumerate(run_names)
    )
    ledger = root / "ledger.tsv"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(GDD_COLUMNS + rows, encoding="utf-8")
    return ledger


def gdd_state(
    root: Path,
    run_name: str,
    session_id: str | None,
    *,
    usage: Json | None,
    day: str = "2026-01-01",
    start_second: int = 0,
    duration_s: float = 1,
    **fields: object,
) -> Path:
    """A finished GDD run's `state.json`; `fields` override any default key."""
    path = root / "gdd-runs" / day / run_name / "state.json"
    path.parent.mkdir(parents=True)
    state = {
        "name": run_name,
        "agent": "codex",
        "session_id": session_id,
        "state": "done",
        "exit": 0,
        "started": f"{day}T10:00:{start_second:02}Z",
        "ended": f"{day}T10:00:{start_second + 1:02}Z",
        "run_dir": str(path.parent),
        "resumed_from": None,
        "duration_s": duration_s,
        "observed_provider": "acme",
        "observed_model": "fixture-model",
        "turns": 1,
        "usage": usage,
        **fields,
    }
    path.write_text(json.dumps(state), encoding="utf-8")
    return path
