"""Passive, read-only usage extractors for local agent logs and GDD ledgers.

Every extractor returns plain dictionaries matching the Mirror ``UsageRecord`` contract.
Canonical token rule: ``input_tokens`` includes ``cache_read_tokens``/``cache_write_tokens``
subsets, ``output_tokens`` includes ``reasoning_tokens``, and
``total_tokens = input_tokens + output_tokens``. Subsets are reported alongside and never
added again. Missing usage stays ``None`` (never coerced to zero).
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

ROLES = ("parent", "worker", "stages", "retries", "review", "rework")
SNAPSHOT_MODES = ("delta", "cumulative_deduped")
GDD_COLUMNS = (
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
)
AGENT_GDD_STAGES = frozenset(
    {"implement", "verify", "simplify", "apply", "review", "fix"}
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


def _iter_jsonl_tolerant(path: Path) -> tuple[list[dict], int]:
    rows: list[dict] = []
    skipped = 0
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if isinstance(row, dict):
                    rows.append(row)
                else:
                    skipped += 1
    except OSError:
        skipped += 1
    return rows, skipped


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
    return {
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
    }


def _normalize_tokens(
    raw: dict | None,
    *,
    input_keys: tuple[str, ...] = ("input_tokens", "input"),
    output_keys: tuple[str, ...] = ("output_tokens", "output"),
    cache_read_keys: tuple[str, ...] = ("cache_read_tokens", "cacheRead"),
    cache_write_keys: tuple[str, ...] = ("cache_write_tokens", "cacheWrite"),
    reasoning_keys: tuple[str, ...] = ("reasoning_tokens", "reasoning"),
    input_includes_cache: bool = True,
    total_keys: tuple[str, ...] = ("total_tokens", "totalTokens"),
    treat_all_zero_as_missing: bool = False,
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
    raw_total = next(
        (v for key in total_keys if (v := _nonneg_int(raw.get(key))) is not None), None
    )
    recognized = any(
        _nonneg_int(raw.get(key)) is not None
        for key in (
            *input_keys,
            *output_keys,
            *cache_read_keys,
            *cache_write_keys,
            *reasoning_keys,
            *total_keys,
        )
    )
    if not recognized:
        return _empty_tokens(), False
    if treat_all_zero_as_missing and not any(
        value
        for value in (
            input_val,
            output_val,
            cache_read,
            cache_write,
            reasoning,
            raw_total,
        )
    ):
        return _empty_tokens(), False
    canonical_input = input_val
    if input_includes_cache:
        if canonical_input is None and (
            cache_read is not None or cache_write is not None
        ):
            canonical_input = (cache_read or 0) + (cache_write or 0)
    elif canonical_input is not None:
        canonical_input += (cache_read or 0) + (cache_write or 0)
    canonical_output = output_val
    if canonical_input is not None and canonical_output is not None:
        total = canonical_input + canonical_output
    elif raw_total is not None:
        total = raw_total
    else:
        total = None
    return {
        "input_tokens": canonical_input,
        "output_tokens": canonical_output,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "total_tokens": total,
    }, True


def _omp_tokens(raw: object) -> tuple[dict, bool]:
    if not isinstance(raw, dict):
        return _empty_tokens(), False
    nested_total = raw.get("totalTokens")
    return (
        _normalize_tokens(
            raw,
            input_keys=("input", "input_tokens"),
            output_keys=("output", "output_tokens"),
            cache_read_keys=("cacheRead", "cache_read_tokens"),
            cache_write_keys=("cacheWrite", "cache_write_tokens"),
            reasoning_keys=("reasoning", "reasoning_tokens"),
            input_includes_cache=False,
            total_keys=("totalTokens", "total_tokens"),
        )
        if nested_total is not None or raw
        else (_empty_tokens(), False)
    )


def _claude_tokens(raw: object) -> tuple[dict, bool]:
    if not isinstance(raw, dict):
        return _empty_tokens(), False
    reasoning = _nonneg_int(raw.get("reasoning_tokens"))
    if reasoning is None:
        details = raw.get("output_tokens_details")
        if isinstance(details, dict):
            reasoning = _nonneg_int(details.get("reasoning_tokens"))
    effective = dict(raw)
    if reasoning is not None and "reasoning_tokens" not in effective:
        effective["reasoning_tokens"] = reasoning
    cache_read = _nonneg_int(raw.get("cache_read_input_tokens"))
    if cache_read is None:
        cache_read = _nonneg_int(raw.get("cache_read_tokens"))
    cache_write = _nonneg_int(raw.get("cache_creation_input_tokens"))
    if cache_write is None:
        cache_write = _nonneg_int(raw.get("cache_write_input_tokens"))
    if cache_write is None:
        cache_write = _nonneg_int(raw.get("cache_write_tokens"))
    if cache_read is not None:
        effective["cache_read_tokens"] = cache_read
    if cache_write is not None:
        effective["cache_write_tokens"] = cache_write
    return _normalize_tokens(
        effective,
        input_keys=("input_tokens", "input"),
        output_keys=("output_tokens", "output"),
        cache_read_keys=("cache_read_tokens",),
        cache_write_keys=("cache_write_tokens",),
        reasoning_keys=("reasoning_tokens",),
        input_includes_cache=False,
        total_keys=("total_tokens",),
    )


def _codex_tokens(raw: object) -> tuple[dict, bool]:
    if not isinstance(raw, dict):
        return _empty_tokens(), False
    effective = dict(raw)
    input_details = raw.get("input_tokens_details")
    output_details = raw.get("output_tokens_details")

    def detail(container: object, *keys: str) -> int | None:
        if not isinstance(container, dict):
            return None
        for key in keys:
            value = _nonneg_int(container.get(key))
            if value is not None:
                return value
        return None

    if (
        _nonneg_int(raw.get("cached_input_tokens")) is None
        and _nonneg_int(raw.get("cache_read_tokens")) is None
    ):
        val = detail(input_details, "cached_tokens", "cache_read_tokens")
        if val is not None:
            effective["cache_read_tokens"] = val
    if (
        _nonneg_int(raw.get("cache_write_input_tokens")) is None
        and _nonneg_int(raw.get("cache_write_tokens")) is None
    ):
        val = detail(input_details, "cache_write_tokens")
        if val is not None:
            effective["cache_write_tokens"] = val
    if (
        _nonneg_int(raw.get("reasoning_output_tokens")) is None
        and _nonneg_int(raw.get("reasoning_tokens")) is None
    ):
        val = detail(output_details, "reasoning_tokens")
        if val is not None:
            effective["reasoning_tokens"] = val
    return _normalize_tokens(
        effective,
        input_keys=("input_tokens", "input"),
        output_keys=("output_tokens", "output"),
        cache_read_keys=("cached_input_tokens", "cache_read_tokens"),
        cache_write_keys=("cache_write_input_tokens", "cache_write_tokens"),
        reasoning_keys=("reasoning_output_tokens", "reasoning_tokens"),
        input_includes_cache=True,
        total_keys=("total_tokens",),
    )


def _canonical_usage_object(
    raw: object, *, additive_omp_style: bool = False
) -> tuple[dict, bool]:
    if not isinstance(raw, dict):
        return _empty_tokens(), False
    if additive_omp_style and any(
        key in raw
        for key in ("input", "output", "cacheRead", "cacheWrite", "reasoning")
    ):
        return _normalize_tokens(
            raw,
            input_keys=("input", "input_tokens"),
            output_keys=("output", "output_tokens"),
            cache_read_keys=("cacheRead", "cache_read_tokens"),
            cache_write_keys=("cacheWrite", "cache_write_tokens"),
            reasoning_keys=("reasoning", "reasoning_tokens"),
            input_includes_cache=False,
        )
    return _normalize_tokens(
        raw,
        input_includes_cache=True,
        cache_read_keys=("cache_read_tokens", "cacheRead", "cached_input_tokens"),
        cache_write_keys=(
            "cache_write_tokens",
            "cacheWrite",
            "cache_write_input_tokens",
        ),
        reasoning_keys=("reasoning_tokens", "reasoning", "reasoning_output_tokens"),
    )


def _session_meta(record: dict) -> dict:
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


def parse_omp_root(
    root: Path, *, source: str = "omp", label: str | None = None
) -> tuple[list[dict], dict]:
    label = label or source
    stats = _source_stats(source, label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    files = sorted(
        p for p in root.rglob("*.jsonl") if p.is_file() and p.name != "changes.jsonl"
    )
    for path in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rel_parts = path.relative_to(root).parts
        rows, skipped = _iter_jsonl_tolerant(path)
        stats["skipped_lines"] += skipped
        current_provider = current_model = ""
        meta = _session_meta({})
        seen_ids: set[str] = set()
        turn_index = 0
        file_has_usage = False
        session_id = ""
        for row in rows:
            kind = row.get("type")
            if kind == "session":
                meta = _session_meta(row)
                if meta["provider"]:
                    current_provider = meta["provider"]
                if meta["model"]:
                    current_model = meta["model"]
                if not session_id:
                    session_id = meta["session_id"] or rel
                continue
            if kind == "model_change":
                current_provider = (
                    _as_str(_first(row.get("provider"), current_provider)) or ""
                )
                current_model = (
                    _as_str(_first(row.get("modelId"), row.get("model"), current_model))
                    or ""
                )
                continue
            if kind not in ("message", "message_end"):
                continue
            message = row.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            message_id = _as_str(message.get("id"))
            if message_id is not None:
                if message_id in seen_ids:
                    continue
                seen_ids.add(message_id)
            session_id = session_id or meta["session_id"] or rel
            turn_index += 1
            provider = _as_str(
                _first(
                    message.get("provider"),
                    row.get("provider"),
                    current_provider or None,
                    meta["provider"],
                )
            )
            model = _as_str(
                _first(
                    message.get("model"),
                    message.get("modelId"),
                    row.get("model"),
                    current_model or None,
                    meta["model"],
                )
            )
            if provider:
                current_provider = provider
            if model:
                current_model = model
            tokens, has_usage = _omp_tokens(message.get("usage"))
            latency = _nonneg_number(
                _first(
                    message.get("latency_ms"),
                    message.get("duration_ms"),
                    message.get("durationMs"),
                    row.get("latency_ms"),
                    row.get("duration_ms"),
                    row.get("durationMs"),
                )
            )
            timestamp = _as_str(
                _first(message.get("timestamp"), row.get("timestamp"), row.get("ts"))
            )
            role = _as_str(
                _first(
                    message.get("mirror_role"),
                    row.get("mirror_role"),
                    row.get("role"),
                    meta["role"],
                )
            )
            task_id = _as_str(
                _first(message.get("task_id"), row.get("task_id"), meta["task_id"])
            )
            stage = _as_str(
                _first(message.get("stage"), row.get("stage"), meta["stage"])
            )
            attempt = _nonneg_int(
                _first(message.get("attempt"), row.get("attempt"), meta["attempt"])
            )
            is_subagent = bool(meta["parent_session"]) or (
                source == "omp" and len(rel_parts) > 2
            )
            data_origin = _as_str(
                _first(
                    message.get("data_origin"),
                    row.get("data_origin"),
                    meta["data_origin"],
                )
            )
            records.append(
                _record(
                    record_id=f"{source}:{rel}:{turn_index}",
                    source=source,
                    source_file=rel,
                    session_id=session_id,
                    task_id=task_id,
                    parent_session=meta["parent_session"],
                    role=role,
                    stage=stage,
                    attempt=attempt,
                    is_subagent=is_subagent,
                    provider=provider,
                    model=model,
                    tokens=tokens,
                    latency_ms=latency,
                    timestamp=timestamp,
                    snapshot_mode="delta",
                    has_usage=has_usage,
                    data_origin=data_origin,
                )
            )
            file_has_usage = file_has_usage or has_usage
            if has_usage:
                stats["turns_with_usage"] += 1
            stats["turns_total"] += 1
            stats["snapshot_modes"]["delta"] += 1
        session_key = meta["session_id"] or rel
        sessions[session_key] = sessions.get(session_key, False) or file_has_usage
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def parse_claude_root(root: Path, *, label: str = "claude") -> tuple[list[dict], dict]:
    stats = _source_stats("claude", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    files = sorted(p for p in root.rglob("*.jsonl") if p.is_file())
    for path in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rows, skipped = _iter_jsonl_tolerant(path)
        stats["skipped_lines"] += skipped
        session_id = ""
        task_id = role = stage = data_origin = None
        attempt = None
        init_provider = init_model = ""
        result_event: dict | None = None
        file_has_usage = False
        file_records = 0
        seen_ids: set[str] = set()
        for row in rows:
            kind = row.get("type")
            if kind == "system" and row.get("subtype") == "init":
                session_id = _as_str(_first(row.get("session_id"), session_id)) or ""
                init_provider = (
                    _as_str(_first(row.get("provider"), init_provider)) or ""
                )
                init_model = _as_str(_first(row.get("model"), init_model)) or ""
                continue
            if kind == "mirror_meta":
                meta = _session_meta(row)
                session_id = meta["session_id"] or session_id
                task_id = meta["task_id"] or task_id
                role = meta["role"] or role
                stage = meta["stage"] or stage
                attempt = meta["attempt"] if meta["attempt"] is not None else attempt
                data_origin = meta["data_origin"] or data_origin
                continue
            if kind == "result":
                result_event = row
                continue
            if kind != "assistant":
                continue
            message = row.get("message") if isinstance(row.get("message"), dict) else {}
            message_id = _as_str(
                _first(message.get("id"), row.get("uuid"), row.get("message_id"))
            )
            if message_id is not None:
                if message_id in seen_ids:
                    continue
                seen_ids.add(message_id)
            session_id = (
                _as_str(
                    _first(
                        row.get("session_id"),
                        row.get("sessionId"),
                        message.get("session_id"),
                        session_id,
                    )
                )
                or rel
            )
            file_records += 1
            turn_provider = _as_str(
                _first(
                    message.get("provider"), row.get("provider"), init_provider or None
                )
            )
            turn_model = _as_str(
                _first(message.get("model"), row.get("model"), init_model or None)
            )
            raw_usage = (
                message.get("usage")
                if isinstance(message.get("usage"), dict)
                else row.get("usage")
            )
            tokens, has_usage = _claude_tokens(raw_usage)
            latency = _nonneg_number(
                _first(
                    message.get("latency_ms"),
                    message.get("duration_ms"),
                    message.get("durationMs"),
                    row.get("latency_ms"),
                    row.get("duration_ms"),
                    row.get("durationMs"),
                )
            )
            row_task = _as_str(
                _first(message.get("task_id"), row.get("task_id"), task_id)
            )
            row_role = _as_str(
                _first(
                    message.get("mirror_role"),
                    row.get("mirror_role"),
                    row.get("role") if row.get("role") != "assistant" else None,
                    role,
                )
            )
            row_stage = _as_str(_first(message.get("stage"), row.get("stage"), stage))
            row_attempt = _nonneg_int(
                _first(message.get("attempt"), row.get("attempt"), attempt)
            )
            row_origin = _as_str(
                _first(message.get("data_origin"), row.get("data_origin"), data_origin)
            )
            records.append(
                _record(
                    record_id=f"claude:{rel}:{file_records}",
                    source="claude",
                    source_file=rel,
                    session_id=session_id,
                    task_id=row_task,
                    parent_session=None,
                    role=row_role,
                    stage=row_stage,
                    attempt=row_attempt,
                    is_subagent=False,
                    provider=turn_provider,
                    model=turn_model,
                    tokens=tokens,
                    latency_ms=latency,
                    timestamp=_as_str(
                        _first(message.get("timestamp"), row.get("timestamp"))
                    ),
                    snapshot_mode="delta",
                    has_usage=has_usage,
                    data_origin=row_origin,
                )
            )
            file_has_usage = file_has_usage or has_usage
            if has_usage:
                stats["turns_with_usage"] += 1
            stats["turns_total"] += 1
            stats["snapshot_modes"]["delta"] += 1
        if file_records == 0 and isinstance(result_event, dict):
            session_id = (
                _as_str(
                    _first(
                        result_event.get("session_id"),
                        result_event.get("sessionId"),
                        session_id,
                    )
                )
                or rel
            )
            raw_usage = result_event.get("usage")
            tokens, has_usage = _claude_tokens(raw_usage)
            if has_usage:
                records.append(
                    _record(
                        record_id=f"claude:{rel}:result",
                        source="claude",
                        source_file=rel,
                        session_id=session_id,
                        task_id=_as_str(_first(result_event.get("task_id"), task_id)),
                        parent_session=None,
                        role=role,
                        stage=stage,
                        attempt=attempt,
                        is_subagent=False,
                        provider=_as_str(
                            _first(result_event.get("provider"), init_provider or None)
                        ),
                        model=_as_str(
                            _first(result_event.get("model"), init_model or None)
                        ),
                        tokens=tokens,
                        latency_ms=_nonneg_number(
                            _first(
                                result_event.get("latency_ms"),
                                result_event.get("duration_ms"),
                            )
                        ),
                        timestamp=_as_str(result_event.get("timestamp")),
                        snapshot_mode="cumulative_deduped",
                        has_usage=True,
                        data_origin=_as_str(
                            _first(result_event.get("data_origin"), data_origin)
                        ),
                    )
                )
                file_has_usage = True
                stats["turns_total"] += 1
                stats["turns_with_usage"] += 1
                stats["snapshot_modes"]["cumulative_deduped"] += 1
        session_key = session_id or rel
        sessions[session_key] = sessions.get(session_key, False) or file_has_usage
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def _codex_meta(record: dict) -> dict:
    meta = _session_meta(record)
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    return {
        "session_id": _as_str(
            _first(
                meta["session_id"],
                payload.get("id"),
                payload.get("thread_id"),
                record.get("thread_id"),
            )
        ),
        "parent_session": _as_str(
            _first(
                meta["parent_session"],
                payload.get("parent_thread_id"),
                payload.get("parent_session"),
            )
        ),
        "task_id": _as_str(_first(meta["task_id"], payload.get("task_id"))),
        "role": _as_str(_first(meta["role"], payload.get("mirror_role"))),
        "stage": _as_str(_first(meta["stage"], payload.get("stage"))),
        "attempt": _nonneg_int(_first(meta["attempt"], payload.get("attempt"))),
        "provider": _as_str(
            _first(
                meta["provider"], payload.get("model_provider"), payload.get("provider")
            )
        ),
        "model": _as_str(_first(meta["model"], payload.get("model"))),
        "data_origin": _as_str(_first(meta["data_origin"], payload.get("data_origin"))),
        "is_subagent": str(
            _first(payload.get("thread_source"), payload.get("source"), "") or ""
        ).lower()
        == "subagent"
        or str(payload.get("agent_role") or "").lower() not in ("", "default"),
    }


def _codex_usage_container(raw: object) -> list[tuple[str, dict, dict]]:
    """Extract (snapshot_mode, usage_dict, context) items from a Codex payload/info."""
    if not isinstance(raw, dict):
        return []
    info = raw.get("info") if isinstance(raw.get("info"), dict) else raw
    items: list[tuple[str, dict, dict]] = []
    last = info.get("last_token_usage") if isinstance(info, dict) else None
    total = info.get("total_token_usage") if isinstance(info, dict) else None
    if isinstance(last, dict):
        items.append(("delta", last, info))
    if isinstance(total, dict):
        items.append(("cumulative_deduped", total, info))
    if not items:
        direct = info if isinstance(info, dict) else raw
        if any(
            k in direct
            for k in (
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "cached_input_tokens",
            )
        ):
            items.append(("cumulative_deduped", direct, info))
    return items


def _parse_codex_rollout_file(
    path: Path, rel: str, stats: dict, records: list[dict], sessions: dict[str, bool]
) -> str:
    rows, skipped = _iter_jsonl_tolerant(path)
    stats["skipped_lines"] += skipped
    session_meta: dict = {}
    current_provider = current_model = ""
    deltas: list[
        tuple[dict, str | None, str | None, float | None, str | None, dict]
    ] = []
    cumulatives: list[
        tuple[dict, str | None, str | None, float | None, str | None, dict]
    ] = []
    turn_context_fields: dict = {}
    for row in rows:
        kind = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if kind == "session_meta":
            meta = _codex_meta(row)
            session_meta = {
                **session_meta,
                **{k: v for k, v in meta.items() if v not in (None, False)},
            }
            if meta["provider"]:
                current_provider = meta["provider"]
            if meta["model"]:
                current_model = meta["model"]
            continue
        if kind == "turn_context":
            turn_context_fields = payload
            current_provider = (
                _as_str(
                    _first(
                        payload.get("model_provider"),
                        payload.get("provider"),
                        current_provider,
                    )
                )
                or ""
            )
            current_model = _as_str(_first(payload.get("model"), current_model)) or ""
            continue
        contexts: list[dict] = []
        if kind in ("token_usage_record",):
            contexts = _codex_usage_container(payload)
        elif kind == "event_msg":
            ptype = payload.get("type")
            if ptype == "token_count":
                contexts = _codex_usage_container(payload)
            elif ptype in ("turn_completed", "turn_complete") and isinstance(
                payload.get("usage"), dict
            ):
                contexts = [("delta", payload["usage"], payload)]
        if contexts:
            for mode, raw_usage, ctx in contexts:
                provider = _as_str(
                    _first(
                        ctx.get("provider"),
                        ctx.get("model_provider"),
                        payload.get("provider"),
                        current_provider or None,
                    )
                )
                model = _as_str(
                    _first(
                        ctx.get("model"), payload.get("model"), current_model or None
                    )
                )
                if provider:
                    current_provider = provider
                if model:
                    current_model = model
                latency = _nonneg_number(
                    _first(
                        ctx.get("latency_ms"),
                        ctx.get("duration_ms"),
                        payload.get("latency_ms"),
                        payload.get("duration_ms"),
                        row.get("latency_ms"),
                        row.get("duration_ms"),
                    )
                )
                timestamp = _as_str(
                    _first(
                        ctx.get("timestamp"),
                        payload.get("timestamp"),
                        row.get("timestamp"),
                    )
                )
                context = {
                    "task_id": _as_str(
                        _first(
                            _session_meta(row)["task_id"],
                            payload.get("task_id"),
                            turn_context_fields.get("task_id"),
                        )
                    ),
                    "role": _as_str(
                        _first(
                            _session_meta(row)["role"],
                            payload.get("mirror_role"),
                            turn_context_fields.get("mirror_role"),
                        )
                    ),
                    "stage": _as_str(
                        _first(
                            _session_meta(row)["stage"],
                            payload.get("stage"),
                            turn_context_fields.get("stage"),
                        )
                    ),
                    "attempt": _nonneg_int(
                        _first(
                            _session_meta(row)["attempt"],
                            payload.get("attempt"),
                            turn_context_fields.get("attempt"),
                        )
                    ),
                    "data_origin": _as_str(
                        _first(
                            _session_meta(row)["data_origin"],
                            payload.get("data_origin"),
                        )
                    ),
                }
                item = (raw_usage, provider, model, latency, timestamp, context)
                if mode == "delta":
                    deltas.append(item)
                else:
                    cumulatives.append(item)
    session_id = (
        session_meta.get("session_id")
        or _as_str(_first(*(_session_meta(row)["session_id"] for row in rows)))
        or rel
    )
    parent = session_meta.get("parent_session")
    base_task = session_meta.get("task_id")
    base_role = session_meta.get("role")
    base_stage = session_meta.get("stage")
    base_origin = session_meta.get("data_origin")
    is_subagent = bool(session_meta.get("is_subagent")) or bool(parent)
    chosen = deltas if deltas else cumulatives[-1:]
    file_has_usage = False
    for index, (raw_usage, provider, model, latency, timestamp, ctx) in enumerate(
        chosen, start=1
    ):
        tokens, has_usage = _codex_tokens(raw_usage)
        mode = "delta" if deltas else "cumulative_deduped"
        records.append(
            _record(
                record_id=f"codex:{rel}:{index}",
                source="codex",
                source_file=rel,
                session_id=session_id,
                task_id=ctx["task_id"] or base_task,
                parent_session=parent,
                role=ctx["role"] or (base_role if base_role in ROLES else None),
                stage=ctx["stage"] or base_stage,
                attempt=ctx["attempt"],
                is_subagent=is_subagent,
                provider=provider or session_meta.get("provider"),
                model=model or session_meta.get("model"),
                tokens=tokens,
                latency_ms=latency,
                timestamp=timestamp,
                snapshot_mode=mode,
                has_usage=has_usage,
                data_origin=ctx["data_origin"] or base_origin,
            )
        )
        if has_usage:
            file_has_usage = True
            stats["turns_with_usage"] += 1
        stats["turns_total"] += 1
        stats["snapshot_modes"][mode] += 1
    if not chosen and session_meta:
        records.append(
            _record(
                record_id=f"codex:{rel}:missing",
                source="codex",
                source_file=rel,
                session_id=session_id,
                task_id=base_task,
                parent_session=parent,
                role=base_role if base_role in ROLES else None,
                stage=base_stage,
                attempt=None,
                is_subagent=is_subagent,
                provider=session_meta.get("provider"),
                model=session_meta.get("model"),
                tokens=_empty_tokens(),
                latency_ms=None,
                timestamp=None,
                snapshot_mode="cumulative_deduped",
                has_usage=False,
                data_origin=base_origin,
            )
        )
        stats["turns_total"] += 1
        stats["snapshot_modes"]["cumulative_deduped"] += 1
    sessions[session_id] = sessions.get(session_id, False) or file_has_usage
    return session_id


def _parse_codex_stream_file(
    path: Path, rel: str, stats: dict, records: list[dict], sessions: dict[str, bool]
) -> str:
    rows, skipped = _iter_jsonl_tolerant(path)
    stats["skipped_lines"] += skipped
    session_id = rel
    pending_turns = 0
    completed_events = 0
    file_has_usage = False
    current_provider = ""
    current_model = ""
    task_id = role = stage = data_origin = None
    attempt = None
    turn_index = 0
    for row in rows:
        kind = row.get("type")
        if kind == "thread.started":
            session_id = (
                _as_str(_first(row.get("thread_id"), row.get("id"), session_id))
                or session_id
            )
        meta = _session_meta(row)
        task_id = meta["task_id"] or task_id
        role = meta["role"] or role
        stage = meta["stage"] or stage
        attempt = meta["attempt"] if meta["attempt"] is not None else attempt
        data_origin = meta["data_origin"] or data_origin
        current_provider = (
            _as_str(
                _first(row.get("model_provider"), row.get("provider"), current_provider)
            )
            or current_provider
        )
        current_model = (
            _as_str(_first(row.get("model"), current_model)) or current_model
        )
        if kind == "turn.started":
            pending_turns += 1
            continue
        if kind != "turn.completed":
            continue
        completed_events += 1
        if pending_turns > 0:
            pending_turns -= 1
        turn_index += 1
        raw_usage = row.get("usage")
        tokens, has_usage = _codex_tokens(raw_usage)
        latency = _nonneg_number(_first(row.get("latency_ms"), row.get("duration_ms")))
        records.append(
            _record(
                record_id=f"codex-stream:{rel}:{turn_index}",
                source="codex",
                source_file=rel,
                session_id=session_id,
                task_id=task_id,
                parent_session=None,
                role=role,
                stage=stage,
                attempt=attempt,
                is_subagent=False,
                provider=current_provider or None,
                model=current_model or None,
                tokens=tokens,
                latency_ms=latency,
                timestamp=_as_str(row.get("timestamp")),
                snapshot_mode="delta",
                has_usage=has_usage,
                data_origin=data_origin,
            )
        )
        if has_usage:
            file_has_usage = True
            stats["turns_with_usage"] += 1
        stats["turns_total"] += 1
        stats["snapshot_modes"]["delta"] += 1
    if pending_turns > 0:
        for _ in range(pending_turns):
            turn_index += 1
            records.append(
                _record(
                    record_id=f"codex-stream:{rel}:missing-{turn_index}",
                    source="codex",
                    source_file=rel,
                    session_id=session_id,
                    task_id=task_id,
                    parent_session=None,
                    role=role,
                    stage=stage,
                    attempt=attempt,
                    is_subagent=False,
                    provider=current_provider or None,
                    model=current_model or None,
                    tokens=_empty_tokens(),
                    latency_ms=None,
                    timestamp=None,
                    snapshot_mode="delta",
                    has_usage=False,
                    data_origin=data_origin,
                )
            )
            stats["turns_total"] += 1
            stats["snapshot_modes"]["delta"] += 1
    if (
        completed_events == 0
        and pending_turns == 0
        and not any(r["session_id"] == session_id for r in records)
    ):
        sessions[rel] = False
        return rel
    sessions[session_id] = sessions.get(session_id, False) or file_has_usage
    return session_id


def _open_readonly_sqlite(path: Path) -> sqlite3.Connection:
    resolved = path.resolve()
    uri = resolved.as_uri() + "?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True, timeout=0.1)
    except sqlite3.OperationalError:
        return sqlite3.connect(uri + "&immutable=1", uri=True)


def _parse_codex_sqlite(
    root: Path,
    stats: dict,
    rollout_sessions: set[str],
    records: list[dict],
    sessions: dict[str, bool],
) -> None:
    db_path = root / "state_5.sqlite"
    if not db_path.is_file():
        alt = root / "state.sqlite"
        if not alt.is_file():
            return
        db_path = alt
    stats["files"] += 1
    try:
        with closing(_open_readonly_sqlite(db_path)) as db:
            has_threads = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='threads'"
            ).fetchone()
            if not has_threads:
                stats["errors"].append("codex sqlite: missing threads table")
                return
            columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
            wanted = [
                col
                for col in (
                    "id",
                    "cwd",
                    "rollout_path",
                    "thread_source",
                    "agent_role",
                    "model",
                    "model_provider",
                    "tokens_used",
                )
                if col in columns
            ]
            rows = db.execute(
                f"SELECT {', '.join(wanted)} FROM threads ORDER BY id"
            ).fetchall()
    except sqlite3.Error as exc:
        stats["errors"].append(f"codex sqlite: {exc}")
        return
    for raw_row in rows:
        row = dict(zip(wanted, raw_row))
        tid = _as_str(row.get("id"))
        if not tid:
            continue
        if tid in rollout_sessions:
            continue
        rollout_raw = _as_str(row.get("rollout_path"))
        if rollout_raw:
            candidate = Path(rollout_raw)
            if not candidate.is_absolute():
                candidate = root / candidate
            try:
                candidate.resolve().relative_to(root.resolve())
            except (OSError, ValueError):
                candidate = None
            if candidate is not None and candidate.is_file():
                continue
        tokens_used = _nonneg_int(row.get("tokens_used"))
        has_usage = tokens_used is not None and tokens_used > 0
        tokens = _empty_tokens()
        if has_usage:
            tokens["total_tokens"] = tokens_used
        source_name = _as_str(row.get("thread_source")) or ""
        records.append(
            _record(
                record_id=f"codex-sqlite:{db_path.name}:{tid}",
                source="codex-sqlite",
                source_file=db_path.name,
                session_id=tid,
                task_id=None,
                parent_session=None,
                role=None,
                stage=None,
                attempt=None,
                is_subagent=source_name.lower() == "subagent",
                provider=_as_str(row.get("model_provider")),
                model=_as_str(row.get("model")),
                tokens=tokens,
                latency_ms=None,
                timestamp=None,
                snapshot_mode="cumulative_deduped",
                has_usage=has_usage,
                data_origin=None,
            )
        )
        sessions[tid] = sessions.get(tid, False) or has_usage
        stats["turns_total"] += 1
        if has_usage:
            stats["turns_with_usage"] += 1
        stats["snapshot_modes"]["cumulative_deduped"] += 1


def parse_codex_root(root: Path, *, label: str = "codex") -> tuple[list[dict], dict]:
    stats = _source_stats("codex", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    rollout_sessions: set[str] = set()
    for path in sorted(p for p in root.rglob("*.jsonl") if p.is_file()):
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rows, _ = _iter_jsonl_tolerant(path)
        kinds = {row.get("type") for row in rows}
        payload_types = {
            (row.get("payload") or {}).get("type")
            for row in rows
            if isinstance(row.get("payload"), dict)
        }
        is_rollout = bool(
            kinds & {"session_meta", "token_usage_record", "turn_context"}
            or payload_types & {"token_count", "item_completed"}
        )
        if is_rollout:
            sid = _parse_codex_rollout_file(path, rel, stats, records, sessions)
            rollout_sessions.add(sid)
        else:
            sid = _parse_codex_stream_file(path, rel, stats, records, sessions)
            rollout_sessions.add(sid)
    _parse_codex_sqlite(root, stats, rollout_sessions, records, sessions)
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def parse_cursor_root(root: Path, *, label: str = "cursor") -> tuple[list[dict], dict]:
    stats = _source_stats("cursor", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    for path in sorted(p for p in root.rglob("*.jsonl") if p.is_file()):
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rows, skipped = _iter_jsonl_tolerant(path)
        stats["skipped_lines"] += skipped
        session_id = rel
        file_has_usage = False
        turn_index = 0
        for row in rows:
            kind = row.get("type")
            meta = _session_meta(row)
            session_id = (
                _as_str(
                    _first(
                        row.get("session_id"),
                        row.get("sessionId"),
                        meta["session_id"],
                        session_id,
                    )
                )
                or session_id
            )
            if kind not in ("usage", "llm_usage", "assistant", "message"):
                continue
            message = row.get("message") if isinstance(row.get("message"), dict) else {}
            raw_usage = (
                row.get("usage")
                if isinstance(row.get("usage"), dict)
                else message.get("usage")
            )
            if kind in ("usage", "llm_usage"):
                tokens, has_usage = _canonical_usage_object(
                    raw_usage if raw_usage is not None else row
                )
            else:
                tokens, has_usage = _canonical_usage_object(
                    raw_usage, additive_omp_style=True
                )
            turn_index += 1
            records.append(
                _record(
                    record_id=f"cursor:{rel}:{turn_index}",
                    source="cursor",
                    source_file=rel,
                    session_id=session_id,
                    task_id=meta["task_id"],
                    parent_session=meta["parent_session"],
                    role=meta["role"],
                    stage=meta["stage"],
                    attempt=meta["attempt"],
                    is_subagent=bool(meta["parent_session"]),
                    provider=_as_str(
                        _first(
                            message.get("provider"),
                            row.get("provider"),
                            meta["provider"],
                        )
                    ),
                    model=_as_str(
                        _first(message.get("model"), row.get("model"), meta["model"])
                    ),
                    tokens=tokens,
                    latency_ms=_nonneg_number(
                        _first(
                            row.get("latency_ms"),
                            row.get("duration_ms"),
                            message.get("latency_ms"),
                        )
                    ),
                    timestamp=_as_str(_first(row.get("timestamp"), row.get("ts"))),
                    snapshot_mode="delta",
                    has_usage=has_usage,
                    data_origin=meta["data_origin"],
                )
            )
            file_has_usage = file_has_usage or has_usage
            stats["turns_total"] += 1
            if has_usage:
                stats["turns_with_usage"] += 1
            stats["snapshot_modes"]["delta"] += 1
        sessions[session_id] = sessions.get(session_id, False) or file_has_usage
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def parse_agy_root(root: Path, *, label: str = "agy") -> tuple[list[dict], dict]:
    stats = _source_stats("agy", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    for path in sorted(p for p in root.rglob("*.jsonl") if p.is_file()):
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rows, skipped = _iter_jsonl_tolerant(path)
        stats["skipped_lines"] += skipped
        session_id = rel
        file_has_usage = False
        turn_index = 0
        for row in rows:
            rtype = str(row.get("type") or "").upper()
            meta = _session_meta(row)
            session_id = (
                _as_str(
                    _first(
                        row.get("session_id"),
                        row.get("conversation_id"),
                        meta["session_id"],
                        session_id,
                    )
                )
                or session_id
            )
            if rtype not in ("PLANNER_RESPONSE", "ASSISTANT", "ASSISTANT_RESPONSE"):
                continue
            raw_usage = row.get("usage")
            if not isinstance(raw_usage, dict):
                raw_usage = (
                    row.get("tokens")
                    if isinstance(row.get("tokens"), dict)
                    else row.get("token_usage")
                )
            tokens, has_usage = _canonical_usage_object(raw_usage)
            turn_index += 1
            records.append(
                _record(
                    record_id=f"agy:{rel}:{turn_index}",
                    source="agy",
                    source_file=rel,
                    session_id=session_id,
                    task_id=meta["task_id"],
                    parent_session=meta["parent_session"],
                    role=meta["role"],
                    stage=meta["stage"],
                    attempt=meta["attempt"],
                    is_subagent=False,
                    provider=_as_str(_first(row.get("provider"), meta["provider"])),
                    model=_as_str(_first(row.get("model"), meta["model"])),
                    tokens=tokens,
                    latency_ms=_nonneg_number(
                        _first(row.get("latency_ms"), row.get("duration_ms"))
                    ),
                    timestamp=_as_str(_first(row.get("timestamp"), row.get("ts"))),
                    snapshot_mode="delta",
                    has_usage=has_usage,
                    data_origin=meta["data_origin"],
                )
            )
            file_has_usage = file_has_usage or has_usage
            stats["turns_total"] += 1
            if has_usage:
                stats["turns_with_usage"] += 1
            stats["snapshot_modes"]["delta"] += 1
        sessions[session_id] = sessions.get(session_id, False) or file_has_usage
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def read_gdd_ledger(path: Path) -> list[dict]:
    if not path.is_file():
        raise FileNotFoundError(f"GDD ledger not found: {path}")
    rows: list[dict] = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for index, line in enumerate(handle):
            raw = line.rstrip("\n\r")
            if not raw.strip():
                continue
            cells = raw.split("\t")
            if index == 0 and tuple(cells) == GDD_COLUMNS:
                continue
            cells += ["-"] * (len(GDD_COLUMNS) - len(cells))
            rows.append(dict(zip(GDD_COLUMNS, cells[: len(GDD_COLUMNS)])))
    return rows


def _gdd_run_tokens(usage: object) -> tuple[dict, bool]:
    if not isinstance(usage, dict) or not usage:
        return _empty_tokens(), False
    # agent_run stores additive input/cache_read accumulators and never records cache_write/reasoning.
    input_val = _nonneg_int(usage.get("input_tokens"))
    output_val = _nonneg_int(usage.get("output_tokens"))
    cache_read = _nonneg_int(usage.get("cache_read_tokens"))
    cache_write = _nonneg_int(usage.get("cache_write_tokens"))
    reasoning = _nonneg_int(usage.get("reasoning_tokens"))
    raw_total = _nonneg_int(usage.get("total_tokens"))
    if not any(
        value
        for value in (
            input_val,
            output_val,
            cache_read,
            cache_write,
            reasoning,
            raw_total,
        )
    ):
        return _empty_tokens(), False
    canonical_input = (
        None
        if input_val is None
        else input_val + (cache_read or 0) + (cache_write or 0)
    )
    total = (
        canonical_input + output_val
        if canonical_input is not None and output_val is not None
        else raw_total
    )
    return {
        "input_tokens": canonical_input,
        "output_tokens": output_val,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "total_tokens": total,
    }, True


def read_gdd_run_states(
    root: Path, *, label: str = "gdd-runs"
) -> tuple[list[dict], dict]:
    stats = _source_stats("gdd-runs", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    for path in sorted(root.rglob("state.json")):
        if not path.is_file():
            continue
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            stats["errors"].append(f"{rel}: {exc}")
            continue
        if not isinstance(state, dict):
            stats["errors"].append(f"{rel}: expected object")
            continue
        name = _as_str(_first(state.get("name"), path.parent.name)) or path.parent.name
        tokens, has_usage = _gdd_run_tokens(state.get("usage"))
        duration = _nonneg_number(state.get("duration_s"))
        latency = duration * 1000.0 if duration is not None else None
        model = _as_str(_first(state.get("observed_model"), state.get("model")))
        provider = _as_str(
            _first(state.get("observed_provider"), state.get("provider"))
        )
        record = _record(
            record_id=f"gdd-run:{rel}",
            source="gdd-run",
            source_file=rel,
            session_id=name,
            task_id=None,
            parent_session=None,
            role=None,
            stage=None,
            attempt=None,
            is_subagent=False,
            provider=provider,
            model=model,
            tokens=tokens,
            latency_ms=latency,
            timestamp=_as_str(_first(state.get("started"), state.get("ended"))),
            snapshot_mode="cumulative_deduped",
            has_usage=has_usage,
            data_origin=_as_str(state.get("data_origin")),
        )
        records.append(record)
        sessions[name] = sessions.get(name, False) or has_usage
        stats["turns_total"] += 1
        if has_usage:
            stats["turns_with_usage"] += 1
        stats["snapshot_modes"]["cumulative_deduped"] += 1
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def gdd_roles_for_rows(rows: list[dict]) -> list[dict]:
    """Assign one primary role and stage attempt index per ledger row (ordered as recorded)."""
    counts: dict[str, int] = defaultdict(int)
    seen_stage: set[str] = set()
    enriched: list[dict] = []
    for row in rows:
        stage = str(row.get("stage") or "").strip()
        if stage not in AGENT_GDD_STAGES:
            continue
        counts[stage] += 1
        attempt = counts[stage]
        if stage == "review":
            role = "review" if attempt == 1 else "retries"
        elif stage in ("simplify", "apply", "fix"):
            role = "rework"
        elif stage in seen_stage:
            role = "retries"
        else:
            role = "stages"
        seen_stage.add(stage)
        enriched.append({**row, "_role": role, "_attempt": attempt})
    return enriched
