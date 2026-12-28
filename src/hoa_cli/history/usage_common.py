"""Shared record construction, token accounting, and local input helpers."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from .codex_log import open_binary
from .session_events import session_key

ROLES = ("parent", "worker", "stages", "retries", "review", "rework")
SNAPSHOT_MODES = ("delta", "cumulative_deduped")
_TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "total_tokens",
)


def _source_stats(source: str, label: str, *, status: str = "ok") -> dict:
    return {
        "source": source,
        "root": label,
        "status": status,
        "files": 0,
        "sessions": 0,
        "sessions_with_usage": 0,
        "turns_total": 0,
        "turns_with_usage": 0,
        "skipped_lines": 0,
        "snapshot_modes": {"delta": 0, "cumulative_deduped": 0},
        "errors": [],
    }


def _nonneg_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def _nonneg_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number >= 0 else None


def _first(*values: object) -> object:
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _as_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _iter_jsonl_tolerant(path: Path, stats: dict) -> list[dict]:
    rows: list[dict] = []
    skipped = 0
    origins = set(stats.get("data_origins", ()))
    try:
        with open_binary(path) as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line.decode("utf-8"))
                except UnicodeDecodeError, json.JSONDecodeError:
                    skipped += 1
                    continue
                if isinstance(row, dict):
                    rows.append(row)
                    payload = row.get("payload")
                    for container in (
                        row,
                        row.get("metadata"),
                        row.get("message"),
                        payload,
                        payload.get("info") if isinstance(payload, dict) else None,
                    ):
                        if isinstance(container, dict) and (
                            origin := _as_str(container.get("data_origin"))
                        ):
                            origins.add(origin)
                else:
                    skipped += 1
    except OSError as exc:
        stats["errors"].append(f"{path.name}: unreadable JSONL ({exc.strerror})")
        stats["skipped_lines"] += 1
    if skipped:
        stats["errors"].append(f"{path.name}: skipped {skipped} malformed JSONL rows")
    stats["skipped_lines"] += skipped
    if origins:
        stats["data_origins"] = sorted(origins)
    return rows


def _record(
    *,
    record_id: str,
    source: str,
    source_file: str,
    session_id: str,
    task_id: str | None,
    parent_session: str | None,
    role: str | None,
    stage: str | None,
    attempt: int | None,
    is_subagent: bool,
    provider: str | None,
    model: str | None,
    tokens: dict,
    latency_ms: float | None,
    timestamp: str | None,
    snapshot_mode: str,
    has_usage: bool,
    data_origin: str | None,
) -> dict:
    return {
        "record_id": record_id,
        "source": source,
        "source_file": source_file,
        "session_id": session_id,
        "task_id": task_id,
        "parent_session": parent_session,
        "role": role,
        "stage": stage,
        "attempt": attempt,
        "is_subagent": is_subagent,
        "provider": provider,
        "model": model,
        "input_tokens": tokens["input_tokens"],
        "output_tokens": tokens["output_tokens"],
        "cache_read_tokens": tokens["cache_read_tokens"],
        "cache_write_tokens": tokens["cache_write_tokens"],
        "reasoning_tokens": tokens["reasoning_tokens"],
        "total_tokens": tokens["total_tokens"],
        "latency_ms": latency_ms,
        "timestamp": timestamp,
        "snapshot_mode": snapshot_mode,
        "has_usage": has_usage,
        "data_origin": data_origin,
    }


def _empty_tokens() -> dict:
    return dict.fromkeys(_TOKEN_FIELDS)


def _normalize_tokens(
    raw: dict | None,
    *,
    input_keys: tuple[str, ...] = ("input_tokens", "input"),
    output_keys: tuple[str, ...] = ("output_tokens", "output"),
    cache_read_keys: tuple[str, ...] = ("cache_read_tokens", "cacheRead"),
    cache_write_keys: tuple[str, ...] = ("cache_write_tokens", "cacheWrite"),
    reasoning_keys: tuple[str, ...] = ("reasoning_tokens", "reasoning"),
    input_includes_cache: bool = True,
) -> tuple[dict, bool]:
    """Return (canonical token dict, has_usage) using the explicit canonical token rule."""
    if not isinstance(raw, dict) or not raw:
        return _empty_tokens(), False
    input_val = next(
        (v for key in input_keys if (v := _nonneg_int(raw.get(key))) is not None), None
    )
    output_val = next(
        (v for key in output_keys if (v := _nonneg_int(raw.get(key))) is not None), None
    )
    cache_read = next(
        (v for key in cache_read_keys if (v := _nonneg_int(raw.get(key))) is not None),
        None,
    )
    cache_write = next(
        (v for key in cache_write_keys if (v := _nonneg_int(raw.get(key))) is not None),
        None,
    )
    reasoning = next(
        (v for key in reasoning_keys if (v := _nonneg_int(raw.get(key))) is not None),
        None,
    )
    if input_val is not None and not input_includes_cache:
        input_val += (cache_read or 0) + (cache_write or 0)
    total = (
        input_val + output_val
        if input_val is not None and output_val is not None
        else None
    )
    return {
        "input_tokens": input_val,
        "output_tokens": output_val,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "total_tokens": total,
    }, total is not None


def keyed(records: list[dict], host: str) -> list[dict]:
    """Give each record the shared **Session** identity (``session_events.session_key``)."""
    for record in records:
        record["session_id"] = session_key(host, record["session_id"])
        if record["parent_session"]:
            record["parent_session"] = session_key(host, record["parent_session"])
    return records


def session_meta(record: dict) -> dict:
    meta = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    return {
        "session_id": _as_str(
            _first(
                record.get("id"),
                record.get("session_id"),
                record.get("sessionId"),
                meta.get("id"),
            )
        ),
        "parent_session": _as_str(
            _first(
                record.get("parentSession"),
                record.get("parent_session"),
                meta.get("parentSession"),
                meta.get("parent_session"),
            )
        ),
        "task_id": _as_str(
            _first(record.get("task_id"), record.get("task"), meta.get("task_id"))
        ),
        "role": _as_str(
            _first(record.get("mirror_role"), record.get("role"), meta.get("role"))
        ),
        "stage": _as_str(_first(record.get("stage"), meta.get("stage"))),
        "attempt": _nonneg_int(_first(record.get("attempt"), meta.get("attempt"))),
        "provider": _as_str(_first(record.get("provider"), meta.get("provider"))),
        "model": _as_str(
            _first(record.get("model"), record.get("modelId"), meta.get("model"))
        ),
        "data_origin": _as_str(
            _first(record.get("data_origin"), meta.get("data_origin"))
        ),
    }


def usage_files(
    root: Path, source: str, seen: set[Path]
) -> Iterable[tuple[Path, Path]]:
    patterns = {"gdd-runs": ("state.json",), "codex": ("*.jsonl", "*.jsonl.zst")}
    skip_name = {
        "omp": "changes.jsonl",
        "pi": "changes.jsonl",
        "claude": "journal.jsonl",
    }.get(source)
    paths = sorted(
        {
            p
            for pattern in patterns.get(source, ("*.jsonl",))
            for p in root.rglob(pattern)
            if p.name != skip_name and p.is_file()
        }
    )
    if source == "codex":
        for name in ("state_5.sqlite", "state.sqlite"):
            path = root / name
            if path.is_file():
                paths.append(path)
                break
    if source == "codex":
        # Mid-compression a rollout exists as .jsonl and .jsonl.zst; read it once.
        names = set(paths)
        paths = [
            p
            for p in paths
            if not (p.name.endswith(".zst") and p.with_name(p.name[:-4]) in names)
        ]
    for path in paths:
        realpath = path.resolve()
        if realpath not in seen:
            seen.add(realpath)
            yield path, realpath
