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
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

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
# The persisted terminal states accepted by gdd_plan.py, not live process probes.
TERMINAL_GDD_RUN_STATES = ("done", "failed", "killed", "stale")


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
        with path.open("rb") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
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


def _omp_tokens(raw: object) -> tuple[dict, bool]:
    if not isinstance(raw, dict):
        return _empty_tokens(), False
    return _normalize_tokens(
        raw,
        input_keys=("input", "input_tokens"),
        output_keys=("output", "output_tokens"),
        cache_read_keys=("cacheRead", "cache_read_tokens"),
        cache_write_keys=("cacheWrite", "cache_write_tokens"),
        reasoning_keys=("reasoning", "reasoning_tokens"),
        input_includes_cache=False,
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
    tokens, complete = _normalize_tokens(
        effective,
        input_keys=("input_tokens", "input"),
        output_keys=("output_tokens", "output"),
        cache_read_keys=("cached_input_tokens", "cache_read_tokens"),
        cache_write_keys=("cache_write_input_tokens", "cache_write_tokens"),
        reasoning_keys=("reasoning_output_tokens", "reasoning_tokens"),
    )
    # A legacy token_count may be a context-window estimate, serialized with
    # zero base counters and a positive total. It is not observed API usage.
    if tokens["total_tokens"] == 0 and (_nonneg_int(raw.get("total_tokens")) or 0) > 0:
        return _empty_tokens(), False
    return tokens, complete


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


def _usage_files(
    root: Path, source: str, seen: set[Path]
) -> Iterable[tuple[Path, Path]]:
    pattern = "state.json" if source == "gdd-runs" else "*.jsonl"
    skip_name = {
        "omp": "changes.jsonl",
        "pi": "changes.jsonl",
        "claude": "journal.jsonl",
    }.get(source)
    paths = sorted(
        p for p in root.rglob(pattern) if p.name != skip_name and p.is_file()
    )
    if source == "codex":
        for name in ("state_5.sqlite", "state.sqlite"):
            path = root / name
            if path.is_file():
                paths.append(path)
                break
    for path in paths:
        realpath = path.resolve()
        if realpath not in seen:
            seen.add(realpath)
            yield path, realpath


def parse_omp_root(
    root: Path,
    files: Iterable[tuple[Path, Path]],
    *,
    source: str = "omp",
    label: str | None = None,
) -> tuple[list[dict], dict]:
    label = label or source
    stats = _source_stats(source, label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    path_sessions: dict[Path, set[str]] = defaultdict(set)
    for path, realpath in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rel_parts = path.relative_to(root).parts
        rows = _iter_jsonl_tolerant(path, stats)
        current_provider = current_model = ""
        meta = _session_meta({})
        seen_ids: set[str] = set()
        turn_index = 0
        session_id = ""
        file_sessions = path_sessions[realpath]
        for row in rows:
            kind = row.get("type")
            if kind == "session":
                meta = _session_meta(row)
                current_provider = meta["provider"] or ""
                current_model = meta["model"] or ""
                session_id = meta["session_id"] or rel
                file_sessions.add(session_id)
                sessions.setdefault(session_id, False)
                seen_ids.clear()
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
            is_subagent = bool(meta["parent_session"]) or len(rel_parts) > 2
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
            file_sessions.add(session_id)
            sessions[session_id] = sessions.get(session_id, False) or has_usage
            if has_usage:
                stats["turns_with_usage"] += 1
            stats["turns_total"] += 1
            stats["snapshot_modes"]["delta"] += 1
        if not file_sessions:
            file_sessions.add(rel)
            sessions.setdefault(rel, False)
    for record in records:
        if not record["is_subagent"]:
            continue
        parent = record["parent_session"]
        if parent in sessions:
            continue
        path = root / record["source_file"]
        if parent and (parent.endswith(".jsonl") or "/" in parent or "\\" in parent):
            parent_path = Path(parent.replace("\\", "/"))
            candidates = (path.parent / parent_path, root / parent_path)
        elif not parent:
            candidates = (path.parent.with_name(f"{path.parent.name}.jsonl"),)
        else:
            continue  # An opaque parent session ID may be outside the supplied corpus.
        record["parent_session"] = None
        for candidate in candidates:
            parent_ids = path_sessions.get(candidate.resolve())
            if parent_ids is not None:
                if len(parent_ids) == 1:
                    (record["parent_session"],) = parent_ids
                break
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    return records, stats


def parse_claude_root(root: Path, *, label: str = "claude") -> tuple[list[dict], dict]:
    return _parse_claude_roots(((root, label, _usage_files(root, "claude", set())),))[0]


def _read_claude_root(
    root: Path,
    label: str,
    results: dict[str, tuple[dict, int]],
    root_index: int,
    files: Iterable[tuple[Path, Path]],
) -> tuple[list[dict], set[str], dict]:
    stats = _source_stats("claude", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], set(), stats
    records: list[dict] = []
    sessions: set[str] = set()
    for path, _ in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rows = _iter_jsonl_tolerant(path, stats)
        agent_id = next(
            (value for row in rows if (value := _as_str(row.get("agentId")))),
            path.stem.removeprefix("agent-")
            if path.stem.startswith("agent-")
            else None,
        )
        parent_session = None
        session_id = ""
        task_id = role = stage = data_origin = None
        attempt = None
        init_provider = init_model = ""
        result_event: dict | None = None
        file_records = 0
        first_record = len(records)
        for row in rows:
            kind = row.get("type")
            if agent_id:
                parent_session = _session_meta(row)["parent_session"] or parent_session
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
            if turn_provider:
                init_provider = turn_provider
            if turn_model:
                init_model = turn_model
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
            if message_id is not None:
                records[-1]["message_id"] = message_id
        if result_event is not None:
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
        session_key = session_id or rel
        if agent_id:
            directory = (
                path.parent.parent if path.parent.name == "subagents" else path.parent
            )
            if parent_session is None:
                parent_session = (
                    session_id if session_id not in ("", rel, agent_id) else None
                )
            if parent_session is None and (
                path.parent.name == "subagents"
                or directory.with_name(f"{directory.name}.jsonl").is_file()
            ):
                parent_session = directory.name
            session_key = (
                f"{parent_session}:agent:{agent_id}"
                if parent_session
                else f"agent:{agent_id}"
            )
            for index in range(first_record, len(records)):
                records[index].update(
                    session_id=session_key,
                    parent_session=parent_session,
                    is_subagent=True,
                )
        sessions.add(session_key)
        if result_event is not None:
            raw_usage = result_event.get("usage")
            tokens, has_usage = _claude_tokens(raw_usage)
            previous = results.get(session_key)
            if has_usage and (
                previous is None or tokens["total_tokens"] > previous[0]["total_tokens"]
            ):
                results[session_key] = (
                    _record(
                        record_id=f"claude:{rel}:result",
                        source="claude",
                        source_file=rel,
                        session_id=session_key,
                        task_id=_as_str(_first(result_event.get("task_id"), task_id)),
                        parent_session=parent_session,
                        role=role,
                        stage=stage,
                        attempt=attempt,
                        is_subagent=bool(agent_id),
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
                    ),
                    root_index,
                )
    return records, sessions, stats


def _parse_claude_roots(
    roots: Iterable[tuple[Path, str, Iterable[tuple[Path, Path]]]],
) -> list[tuple[list[dict], dict]]:
    results: dict[str, tuple[dict, int]] = {}
    raw = [
        _read_claude_root(root, label, results, index, files)
        for index, (root, label, files) in enumerate(roots)
    ]
    messages: dict[tuple[str, str], dict] = {}
    duplicates = False
    for records, _, _ in raw:
        for record in records:
            if message_id := record.get("message_id"):
                key = record["session_id"], message_id
                previous = messages.get(key)
                if previous is not None:
                    duplicates = True
                if previous is None or (
                    record["has_usage"]
                    and (not previous["has_usage"] or not previous["total_tokens"])
                ):
                    messages[key] = record
    # A result can be aggregated with assistant rows from any file or root.
    if results:
        for records, _, _ in raw:
            for record in records:
                sid = record["session_id"]
                candidate = results.get(sid)
                if candidate is None:
                    continue
                result, _ = candidate
                if record["has_usage"] and (
                    record["total_tokens"] > 0
                    or record["reasoning_tokens"]
                    or result["total_tokens"] == 0
                ):
                    del results[sid]
                    continue
                for key in (
                    "task_id",
                    "role",
                    "stage",
                    "attempt",
                    "provider",
                    "model",
                    "data_origin",
                ):
                    if result[key] is None:
                        result[key] = record[key]
    fallbacks: dict[int, list[dict]] = defaultdict(list)
    for record, root_index in results.values():
        fallbacks[root_index].append(record)

    parsed: list[tuple[list[dict], dict]] = []
    for index, (records, sessions, stats) in enumerate(raw):
        if results or duplicates:
            records = [
                record
                for record in records
                if record["session_id"] not in results
                and messages.get(
                    (record["session_id"], record.get("message_id")), record
                )
                is record
            ]
            records.extend(fallbacks.get(index, ()))
        used_sessions: set[str] = set()
        for record in records:
            sid = record["session_id"]
            sessions.add(sid)
            if record["has_usage"]:
                used_sessions.add(sid)
                stats["turns_with_usage"] += 1
            stats["snapshot_modes"][record["snapshot_mode"]] += 1
        stats["turns_total"] = len(records)
        stats["sessions"] = len(sessions)
        stats["sessions_with_usage"] = len(used_sessions)
        parsed.append((records, stats))
    return parsed


def _codex_meta(record: dict) -> dict:
    meta = _session_meta(record)
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    source = payload.get("source")
    subagent = source.get("subagent") if isinstance(source, dict) else None
    spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
    return {
        "session_id": _as_str(
            _first(
                payload.get("thread_id"),
                record.get("thread_id"),
                payload.get("id"),
                meta["session_id"],
            )
        ),
        "parent_session": _as_str(
            _first(
                meta["parent_session"],
                payload.get("parent_thread_id"),
                payload.get("parent_session"),
                spawn.get("parent_thread_id") if isinstance(spawn, dict) else None,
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
        "is_subagent": subagent is not None
        or str(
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
    if "usage" in info or "thread_token_usage" in info:
        # Current rollouts store one actual API response and running thread/turn
        # totals. The turn total is not an additional response or a thread total.
        last, total = info.get("usage"), info.get("thread_token_usage")
    else:
        last, total = info.get("last_token_usage"), info.get("total_token_usage")
    items: list[tuple[str, dict, dict]] = []
    if isinstance(last, dict):
        items.append(("delta", last, info))
    if isinstance(total, dict):
        items.append(("cumulative_deduped", total, info))
    if not items and any(
        key in info
        for key in (
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "cached_input_tokens",
        )
    ):
        items.append(("cumulative_deduped", info, info))
    return items


def _append_codex_record(
    records: list[dict],
    exact: dict[str, int],
    record: dict,
    stats: dict,
    *,
    complete_usage: bool = True,
) -> None:
    if response_id := record.get("response_id"):
        index = exact.setdefault(response_id, len(records))
        if index < len(records):
            previous = records[index]
            if record["has_usage"] and not previous["has_usage"]:
                records[index] = record
                previous, record = record, previous
            for key in _TOKEN_FIELDS:
                prior = previous[key]
                value = record[key]
                if prior is None:
                    previous[key] = value
                if key == "total_tokens":
                    # Keep the reported total for comparison, not accounting.
                    prior = previous.get("reported_total_tokens", prior)
                    value = record.get("reported_total_tokens", value)
                if prior is not None and value is not None and value != prior:
                    stats["errors"].append(
                        f"{record['session_id']}: Codex response {response_id!r} has "
                        f"conflicting {key}: {prior} ({previous['source_file']}) "
                        f"vs {value} ({record['source_file']})"
                    )
            if "reported_total_tokens" in record:
                previous.setdefault(
                    "reported_total_tokens", record["reported_total_tokens"]
                )
            if previous["total_tokens"] is None:
                input_tokens = previous["input_tokens"]
                output_tokens = previous["output_tokens"]
                if input_tokens is not None and output_tokens is not None:
                    total = input_tokens + output_tokens
                    reported = previous.get("reported_total_tokens")
                    if reported is not None and reported != total:
                        stats["errors"].append(
                            f"{record['session_id']}: Codex response {response_id!r} "
                            f"has conflicting total_tokens: {reported} reported vs "
                            f"{total} from input and output"
                        )
                    if not complete_usage or (total == 0 and reported):
                        # Anonymous usage may already cover this response. A
                        # positive total with zero base tokens is a context estimate.
                        previous.update(_empty_tokens())
                    else:
                        previous["total_tokens"] = total
                        previous["has_usage"] = True
            for key in (
                "provider",
                "model",
                "task_id",
                "role",
                "stage",
                "attempt",
                "parent_session",
                "latency_ms",
                "timestamp",
                "data_origin",
            ):
                if previous[key] is None:
                    previous[key] = record[key]
            previous["is_subagent"] |= record["is_subagent"]
            checkpoint = record.get("response_checkpoint", 0)
            if checkpoint > previous.get("response_checkpoint", 0):
                previous["response_checkpoint"] = checkpoint
            return
    records.append(record)


def _parse_codex_rollout_file(rows: list[dict], rel: str, stats: dict) -> list[dict]:
    session_meta: dict = {}
    current_provider = current_model = ""
    chosen: list[
        tuple[str, dict, bool, str | None, str | None, float | None, str | None, dict]
    ] = []
    covered = dict.fromkeys(_empty_tokens(), 0)
    missing = 0
    exact_responses = False
    last_checkpoint: int | None = None
    seen_updates: set[tuple[str, object]] = set()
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
        contexts: list[tuple[str, dict, dict]] = []
        response_id = None
        update_key = None
        if kind == "token_usage_record":
            response_id = _as_str(payload.get("response_id"))
            contexts = _codex_usage_container(payload)
        elif kind == "event_msg":
            ptype = payload.get("type")
            if ptype == "token_count" and not exact_responses:
                contexts = _codex_usage_container(payload)
                if (
                    contexts
                    and (
                        counter := _nonneg_int(
                            _first(
                                contexts[0][2].get("turn_count"),
                                payload.get("turn_count"),
                                row.get("turn_count"),
                            )
                        )
                    )
                    is not None
                ):
                    update_key = ("count", counter)
            elif ptype in (
                "turn_completed",
                "turn_complete",
                "task_complete",
            ):
                response_id = _as_str(payload.get("response_id"))
                usage = payload.get("usage")
                if isinstance(usage, dict) and (response_id or not exact_responses):
                    contexts = [("delta", usage, payload)]
                    if not response_id and (turn_id := _as_str(payload.get("turn_id"))):
                        update_key = ("turn", turn_id)
        elif kind == "response.completed" and (
            response_id := _as_str(row.get("response_id"))
        ):
            payload = row
            contexts = _codex_usage_container(row)
        if response_id:
            # Legacy event_msg counters mirror the modern response records.
            exact_responses = True
            if not contexts or contexts[0][0] != "delta":
                contexts.insert(
                    0, ("delta", {}, contexts[0][2] if contexts else payload)
                )
        elif exact_responses and contexts:
            if contexts[0][0] != "delta":
                stats["errors"].append(
                    f"{rel}: anonymous Codex checkpoint after identified responses"
                )
                continue
            # Keep the observed delta, not its overlapping thread checkpoint.
            del contexts[1:]
        if contexts:
            normalized = [
                (mode, *_codex_tokens(raw), ctx) for mode, raw, ctx in contexts
            ]
            checkpoint = next(
                (
                    tokens
                    for mode, tokens, valid, _ in normalized
                    if mode == "cumulative_deduped" and valid
                ),
                None,
            )
            repeated_count = False
            if update_key is not None:
                if update_key in seen_updates:
                    if update_key[0] != "count" or checkpoint is None:
                        continue
                    # An advancing checkpoint can supersede this count's earlier delta.
                    repeated_count = True
                else:
                    seen_updates.add(update_key)
            if checkpoint is not None and not response_id:
                # Legacy rate-limit updates can replay both the increment and
                # the counter. Modern response IDs already identify replays.
                checkpoint_total = checkpoint["total_tokens"]
                if last_checkpoint is not None and checkpoint_total <= last_checkpoint:
                    continue
                last_checkpoint = checkpoint_total
            row_meta = _session_meta(row)
            for mode, tokens, has_usage, ctx in normalized:
                if mode == "delta" and repeated_count:
                    continue
                if response_id and mode != "delta":
                    # The thread checkpoint also covers responses in other files.
                    # Check it after the exact response IDs are reconciled.
                    continue
                if mode == "cumulative_deduped" and not has_usage and chosen:
                    continue  # An incomplete snapshot cannot supersede observed deltas.
                provider = _as_str(
                    _first(
                        ctx.get("provider"),
                        ctx.get("model_provider"),
                        payload.get("provider"),
                        payload.get("model_provider"),
                        current_provider or None,
                    )
                )
                model = _as_str(
                    _first(
                        ctx.get("model"), payload.get("model"), current_model or None
                    )
                )
                if not response_id:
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
                            row_meta["task_id"],
                            payload.get("task_id"),
                            turn_context_fields.get("task_id"),
                        )
                    ),
                    "role": _as_str(
                        _first(
                            row_meta["role"],
                            payload.get("mirror_role"),
                            turn_context_fields.get("mirror_role"),
                        )
                    ),
                    "stage": _as_str(
                        _first(
                            row_meta["stage"],
                            payload.get("stage"),
                            turn_context_fields.get("stage"),
                        )
                    ),
                    "attempt": _nonneg_int(
                        _first(
                            row_meta["attempt"],
                            payload.get("attempt"),
                            turn_context_fields.get("attempt"),
                        )
                    ),
                    "data_origin": _as_str(
                        _first(
                            row_meta["data_origin"],
                            payload.get("data_origin"),
                        )
                    ),
                }
                if response_id:
                    context["response_id"] = response_id
                    reported_total = _nonneg_int(contexts[0][1].get("total_tokens"))
                    if reported_total is not None:
                        context["reported_total_tokens"] = reported_total
                    if checkpoint is not None:
                        context["response_checkpoint"] = checkpoint["total_tokens"]
                item = (
                    mode,
                    tokens,
                    has_usage,
                    provider,
                    model,
                    latency,
                    timestamp,
                    context,
                )
                if mode == "delta":
                    chosen.append(item)
                    if exact_responses:
                        continue
                    if has_usage:
                        for key, value in tokens.items():
                            covered[key] += value or 0
                    else:
                        missing += 1
                elif not has_usage:
                    chosen.append(item)
                    missing += 1
                elif (
                    not chosen
                    or missing
                    or any(
                        value is not None and value != covered[key]
                        for key, value in tokens.items()
                    )
                ):
                    # The checkpoint includes the prefix through this event,
                    # including its own last_token_usage, but not later deltas.
                    context["mixed_model"] = any(
                        prior[7].get("mixed_model")
                        or prior[3] not in (None, provider)
                        or prior[4] not in (None, model)
                        for prior in chosen
                    )
                    chosen[:] = [item]
                    covered = {key: value or 0 for key, value in tokens.items()}
                    missing = 0
    session_id = (
        session_meta.get("session_id")
        or next((sid for row in rows if (sid := _codex_meta(row)["session_id"])), None)
        or rel
    )
    parent = session_meta.get("parent_session")
    base_task = session_meta.get("task_id")
    base_role = session_meta.get("role")
    base_stage = session_meta.get("stage")
    base_origin = session_meta.get("data_origin")
    is_subagent = bool(session_meta.get("is_subagent")) or bool(parent)
    records: list[dict] = []
    exact: dict[str, int] = {}
    for index, item in enumerate(chosen, start=1):
        mode, tokens, has_usage, provider, model, latency, timestamp, ctx = item
        record = _record(
            record_id=f"codex-rollout:{rel}:{index}",
            source="codex",
            source_file=rel,
            session_id=session_id,
            task_id=ctx["task_id"] or base_task,
            parent_session=parent,
            role=ctx["role"] or (base_role if base_role in ROLES else None),
            stage=ctx["stage"] or base_stage,
            attempt=_first(ctx["attempt"], session_meta.get("attempt")),
            is_subagent=is_subagent,
            provider=None
            if ctx.get("mixed_model")
            else provider or session_meta.get("provider"),
            model=None
            if ctx.get("mixed_model")
            else model or session_meta.get("model"),
            tokens=tokens,
            latency_ms=latency,
            timestamp=timestamp,
            snapshot_mode=mode,
            has_usage=has_usage,
            data_origin=ctx["data_origin"] or base_origin,
        )
        if "response_id" in ctx:
            record["response_id"] = ctx["response_id"]
        if "reported_total_tokens" in ctx:
            record["reported_total_tokens"] = ctx["reported_total_tokens"]
        if "response_checkpoint" in ctx:
            record["response_checkpoint"] = ctx["response_checkpoint"]
        _append_codex_record(records, exact, record, stats)
    if not chosen and session_meta:
        records.append(
            _record(
                record_id=f"codex-rollout:{rel}:missing",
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
        records[-1]["_coverage_placeholder"] = True
    return records


@dataclass(slots=True)
class _CodexTurnSummary:
    source_file: str
    response_ids: set[str]
    tokens: dict
    stats: dict


def _parse_codex_stream_file(
    rows: list[dict],
    rel: str,
    stats: dict,
    pending_summaries: dict[str, list[_CodexTurnSummary]],
) -> list[dict]:
    records: list[dict] = []
    exact: dict[str, int] = {}
    session_id = rel
    pending_turns = 0
    responses_in_turn: set[str] = set()
    current_provider = ""
    current_model = ""
    task_id = role = stage = data_origin = None
    attempt = None
    turn_index = 0
    for row in rows:
        kind = row.get("type")
        if kind == "thread.started" or row.get("thread_id"):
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
        response_id = _as_str(row.get("response_id"))
        provider = _as_str(_first(row.get("model_provider"), row.get("provider")))
        model = _as_str(row.get("model"))
        if not response_id:
            current_provider = provider or current_provider
            current_model = model or current_model
        if kind == "turn.started":
            if not (pending_turns and responses_in_turn):
                pending_turns += 1
            responses_in_turn.clear()
            continue
        if kind in ("turn.completed", "turn.failed"):
            if pending_turns > 0:
                pending_turns -= 1
            if responses_in_turn and not response_id and kind == "turn.completed":
                usage = row.get("usage")
                if isinstance(usage, dict):
                    tokens, _ = _codex_tokens(usage)
                    if tokens["total_tokens"] is None:
                        tokens["total_tokens"] = _nonneg_int(usage.get("total_tokens"))
                    pending_summaries[session_id].append(
                        _CodexTurnSummary(rel, responses_in_turn, tokens, stats)
                    )
                    responses_in_turn = set()
                else:
                    responses_in_turn.clear()
                continue  # Never count the summary as an additional response.
            responses_in_turn.clear()
        elif kind == "response.completed" and response_id:
            responses_in_turn.add(response_id)
        else:
            continue
        turn_index += 1
        raw_usage = row.get("usage")
        tokens, has_usage = _codex_tokens(raw_usage)
        latency = _nonneg_number(_first(row.get("latency_ms"), row.get("duration_ms")))
        record = _record(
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
            provider=provider or current_provider or None,
            model=model or current_model or None,
            tokens=tokens,
            latency_ms=latency,
            timestamp=_as_str(row.get("timestamp")),
            snapshot_mode="delta",
            has_usage=has_usage,
            data_origin=data_origin,
        )
        if response_id:
            record["response_id"] = response_id
            if isinstance(raw_usage, dict):
                reported_total = _nonneg_int(raw_usage.get("total_tokens"))
                if reported_total is not None:
                    record["reported_total_tokens"] = reported_total
            if isinstance(checkpoint_usage := row.get("thread_token_usage"), dict):
                checkpoint, valid = _codex_tokens(checkpoint_usage)
                if valid:
                    record["response_checkpoint"] = checkpoint["total_tokens"]
        _append_codex_record(records, exact, record, stats)
    if pending_turns and responses_in_turn:
        pending_turns -= 1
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
    return records


def _parse_codex_sqlite(
    db_path: Path,
    resolved: Path,
    stats: dict,
    jsonl_sessions: dict[Path, str],
    sessions: dict[str, list[dict]],
    root_index: int,
) -> None:
    stats["files"] += 1
    try:
        wal = resolved.with_name(f"{resolved.name}-wal")
        if wal.is_file() and wal.stat().st_size:
            stats["errors"].append(
                "codex sqlite: immutable view may omit uncheckpointed WAL changes"
            )
        # mode=ro alone can create WAL shared-memory sidecars in the input tree.
        uri = resolved.as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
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
                    "rollout_path",
                    "thread_source",
                    "model",
                    "model_provider",
                    "tokens_used",
                )
                if col in columns
            ]
            rows = db.execute(
                f"SELECT {', '.join(wanted)} FROM threads ORDER BY id"
            ).fetchall()
    except (OSError, sqlite3.Error) as exc:
        stats["errors"].append(f"codex sqlite: {exc}")
        return
    for raw_row in rows:
        row = dict(zip(wanted, raw_row))
        tid = _as_str(row.get("id"))
        if not tid:
            continue
        rollout_raw = _as_str(row.get("rollout_path"))
        parsed_id = tid
        if rollout_raw:
            try:
                rollout_path = (db_path.parent / rollout_raw).resolve()
            except (OSError, ValueError):
                pass
            else:
                parsed_id = jsonl_sessions.get(rollout_path, tid)
        parsed = sessions.get(tid) or sessions.get(parsed_id) or []
        # A thread-level database total cannot measure an identified response.
        if (
            parsed
            and parsed[0]["source"] != "codex-sqlite"
            and any(
                record["has_usage"] or record.get("response_id") for record in parsed
            )
        ):
            continue
        tokens_used = _nonneg_int(row.get("tokens_used"))
        has_usage = tokens_used is not None and tokens_used > 0
        if parsed and not has_usage:
            continue
        tokens = _empty_tokens()
        if has_usage:
            tokens["total_tokens"] = tokens_used
        source_name = _as_str(row.get("thread_source")) or ""
        base = parsed[0] if parsed else {}
        sessions.pop(parsed_id, None)
        sqlite_records = [
            _record(
                record_id=f"codex-sqlite:{db_path.name}:{tid}",
                source="codex-sqlite",
                source_file=db_path.name,
                session_id=tid,
                task_id=base.get("task_id"),
                parent_session=base.get("parent_session"),
                role=base.get("role"),
                stage=base.get("stage"),
                attempt=base.get("attempt"),
                is_subagent=bool(base.get("is_subagent"))
                or source_name.lower() == "subagent",
                provider=_as_str(row.get("model_provider")) or base.get("provider"),
                model=_as_str(row.get("model")) or base.get("model"),
                tokens=tokens,
                latency_ms=None,
                timestamp=None,
                snapshot_mode="cumulative_deduped",
                has_usage=has_usage,
                data_origin=base.get("data_origin"),
            )
        ]
        if not has_usage:
            sqlite_records[0]["_coverage_placeholder"] = True
        sqlite_records[0]["root_index"] = root_index
        sessions[tid] = (
            _select_codex_representation(sqlite_records, parsed)
            if parsed
            else sqlite_records
        )
        for record in sessions[tid]:
            record["session_id"] = tid


def _select_codex_representation(
    current: list[dict],
    alternate: list[dict],
    *,
    stats: dict | None = None,
    alternate_view: bool = False,
) -> list[dict]:
    """Merge identifiable responses; keep one view of anonymous overlapping usage."""

    def rank(records: list[dict]) -> tuple[bool, bool, bool, bool, int, bool]:
        first = records[0]
        return (
            any(record["has_usage"] for record in records),
            not first.get("_coverage_placeholder", False),
            first["source"] != "codex-sqlite",
            any(record.get("response_id") for record in records),
            sum(record["total_tokens"] or 0 for record in records),
            first["record_id"].startswith("codex-rollout:"),
        )

    current_rank, alternate_rank = rank(current), rank(alternate)
    if alternate_rank > current_rank:
        current, alternate = alternate, current
        current_rank, alternate_rank = alternate_rank, current_rank
    if stats is not None:

        def anonymous_usage(records: list[dict]) -> Iterable[dict]:
            return (
                record
                for record in records
                if record["has_usage"] and not record.get("response_id")
            )

        def same_exec_file(record: dict, anonymous: dict) -> bool:
            return (
                anonymous["record_id"].startswith("codex-stream:")
                and record["root_index"] == anonymous["root_index"]
                and record["source_file"] == anonymous["source_file"]
            )

        current_anonymous = next(anonymous_usage(current), None)
        overlapping_views = False
        if alternate_view and current_rank[0] and alternate_rank[0]:
            alternate_anonymous = next(anonymous_usage(alternate), None)
            anonymous = current_anonymous or alternate_anonymous
            overlapping_views = anonymous is not None
            if (
                anonymous is not None
                and anonymous["record_id"].startswith("codex-stream:")
                and (current_anonymous is None or alternate_anonymous is None)
            ):
                mixed, keyed = (
                    (current, alternate)
                    if current_anonymous is not None
                    else (alternate, current)
                )
                # An exec file emits anonymous usage only for turns without keyed
                # responses. Match the IDs even when their usage is incomplete.
                stream_ids = {
                    rid
                    for record in mixed
                    if (rid := record.get("response_id"))
                    and same_exec_file(record, anonymous)
                }
                if all(
                    rid in stream_ids
                    for record in keyed
                    if (rid := record.get("response_id"))
                ):
                    current, alternate = mixed, keyed
                    current_anonymous = None  # Retained, but not overlapping.
                    overlapping_views = False

        ambiguous = False
        if overlapping_views:

            def observed(
                records: list[dict],
            ) -> tuple[int, int, dict[str, tuple[int, int]]]:
                input_tokens = output_tokens = 0
                responses: dict[str, tuple[int, int]] = {}
                for record in records:
                    if record["has_usage"]:
                        input_count = record["input_tokens"]
                        output_count = record["output_tokens"]
                        input_tokens += input_count
                        output_tokens += output_count
                        if response_id := record.get("response_id"):
                            responses[response_id] = (input_count, output_count)
                return input_tokens, output_tokens, responses

            # Compare whole views when anonymous usage might already cover the
            # other view's response IDs, rather than unioning their responses.
            identified, other = (
                (alternate, current)
                if current_anonymous is not None
                else (current, alternate)
            )
            identified_input, identified_output, responses = observed(identified)
            other_input, other_output, other_responses = observed(other)
            if (
                len(responses) == len(identified)
                and identified_input >= other_input
                and identified_output >= other_output
                and all(
                    responses.get(rid) == usage
                    for rid, usage in other_responses.items()
                )
            ):
                current, alternate = identified, other
                current_anonymous = None
            else:
                ambiguous = (
                    identified_input != other_input
                    or identified_output != other_output
                    or responses != other_responses
                )
        elif not alternate_view and current_rank[0] and alternate_rank[0]:
            ambiguous = any(
                record["snapshot_mode"] == "delta" or current_rank[3]
                for group in (current, alternate)
                for record in anonymous_usage(group)
            )

        if ambiguous:
            stats["errors"].append(
                f"{alternate[0]['session_id']}: ambiguous Codex usage overlap between "
                f"{current[0]['source_file']} and {alternate[0]['source_file']}"
            )

        exact = {
            record["response_id"]: index
            for index, record in enumerate(current)
            if record.get("response_id")
        }
        for record in alternate:
            response_id = record.get("response_id")
            if not response_id:
                continue
            index = exact.get(response_id)
            if index is None:
                anonymous_overlap = current_anonymous is not None or overlapping_views
            elif current_anonymous is not None:
                previous = current[index]
                anonymous_overlap = not previous["has_usage"] and not same_exec_file(
                    previous, current_anonymous
                )
            else:
                anonymous_overlap = False
            if anonymous_overlap and record["has_usage"]:
                continue
            _append_codex_record(
                current, exact, record, stats, complete_usage=not anonymous_overlap
            )

    # Without a shared turn identity, missing turns may overlap one another, but
    # a token aggregate cannot prove that a missing turn was measured.
    fallback = alternate[0]
    missing = sum(
        not record["has_usage"]
        and not record.get("_coverage_placeholder")
        and not record.get("response_id")
        for record in current
    )
    for record in alternate:
        if (
            not record["has_usage"]
            and not record.get("_coverage_placeholder")
            and not (stats is not None and record.get("response_id"))
        ):
            if missing:
                missing -= 1
            else:
                record.update(
                    _empty_tokens()
                )  # Partial buckets could overlap chosen usage.
                record["source"] = current[0][
                    "source"
                ]  # Keep thread-level task attribution.
                record["session_id"] = current[0]["session_id"]
                current.append(record)
    for record in current:
        for key in (
            "task_id",
            "stage",
            "role",
            "attempt",
            "parent_session",
        ):
            if record[key] is None:
                record[key] = fallback[key]
        record["is_subagent"] |= fallback["is_subagent"]
    return current


def _parse_codex_roots(
    roots: Iterable[tuple[Path, str, Iterable[tuple[Path, Path]]]],
) -> list[tuple[list[dict], dict]]:
    inputs: list[dict] = []
    databases: list[tuple[int, Path, Path]] = []
    jsonl_sessions: dict[Path, str] = {}
    sessions: dict[str, list[dict]] = {}
    streams: dict[str, list[dict]] = {}
    pending_summaries: dict[str, list[_CodexTurnSummary]] = defaultdict(list)
    for root_index, (root, label, files) in enumerate(roots):
        stats = _source_stats("codex", label)
        inputs.append(stats)
        if not root.exists():
            stats["status"] = "not-found"
            continue
        for path, realpath in files:
            if path.suffix == ".sqlite":
                databases.append((root_index, path, realpath))
                continue
            stats["files"] += 1
            rel = path.relative_to(root).as_posix()
            rows = _iter_jsonl_tolerant(path, stats)
            is_rollout = any(
                row.get("type")
                in ("session_meta", "token_usage_record", "turn_context", "event_msg")
                for row in rows
            )
            parsed = (
                _parse_codex_rollout_file(rows, rel, stats)
                if is_rollout
                else _parse_codex_stream_file(rows, rel, stats, pending_summaries)
            )
            if not parsed:
                continue
            sid = parsed[0]["session_id"]
            jsonl_sessions[realpath] = sid
            for record in parsed:
                record["root_index"] = root_index
            by_thread = sessions if is_rollout else streams
            current = by_thread.get(sid)
            by_thread[sid] = (
                _select_codex_representation(current, parsed, stats=stats)
                if current
                else parsed
            )
    for sid, stream in streams.items():
        rollout = sessions.get(sid)
        sessions[sid] = (
            _select_codex_representation(
                rollout,
                stream,
                stats=inputs[stream[0]["root_index"]],
                alternate_view=True,
            )
            if rollout
            else stream
        )
    for index, path, realpath in databases:
        _parse_codex_sqlite(
            path, realpath, inputs[index], jsonl_sessions, sessions, index
        )

    parsed: list[tuple[list[dict], dict]] = [([], stats) for stats in inputs]
    for sid, group in sessions.items():
        if summaries := pending_summaries.get(sid):
            # Only the reconciled views have all known fields for these responses.
            responses = {
                record["response_id"]: record
                for record in group
                if record.get("response_id")
            }
            for summary in summaries:
                observed = [
                    responses[rid] for rid in summary.response_ids if rid in responses
                ]
                for field, count in summary.tokens.items():
                    if not count:
                        continue
                    total = sum(record[field] or 0 for record in observed)
                    if count > total:
                        summary.stats["errors"].append(
                            f"{summary.source_file}: {sid}: Codex turn.completed has an "
                            f"unexplained delta of {count - total} tokens over "
                            f"observed responses ({field})"
                        )
        checkpoint = max(record.get("response_checkpoint", 0) for record in group)
        # A known response without usage could account for the checkpoint gap.
        # Exec's anonymous turns are separate; legacy rollout counters may overlap.
        if (
            checkpoint
            and not any(
                record.get("response_id") and not record["has_usage"]
                for record in group
            )
            and checkpoint
            > sum(
                record["total_tokens"] or 0
                for record in group
                if record.get("response_id")
                or record["record_id"].startswith("codex-stream:")
            )
        ):
            inputs[group[0]["root_index"]]["errors"].append(
                f"{sid}: Codex thread checkpoint exceeds usage from reconciled turns"
            )
        for record in group:
            records, stats = parsed[record.pop("root_index")]
            records.append(record)
            stats["snapshot_modes"][record["snapshot_mode"]] += 1
    for records, stats in parsed:
        stats["turns_total"] = len(records)
        stats["turns_with_usage"] = sum(record["has_usage"] for record in records)
        stats["sessions"] = len({record["session_id"] for record in records})
        stats["sessions_with_usage"] = len(
            {record["session_id"] for record in records if record["has_usage"]}
        )
    return parsed


def parse_cursor_root(
    root: Path, files: Iterable[tuple[Path, Path]], *, label: str = "cursor"
) -> tuple[list[dict], dict]:
    stats = _source_stats("cursor", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    for path, _ in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rows = _iter_jsonl_tolerant(path, stats)
        session_id = rel
        file_has_usage = False
        turn_index = 0
        for row in rows:
            kind = row.get("type")
            meta = _session_meta(row)
            message = row.get("message") if isinstance(row.get("message"), dict) else {}
            session_id = (
                _as_str(
                    _first(
                        row.get("session_id"),
                        row.get("sessionId"),
                        message.get("session_id"),
                        meta["session_id"]
                        if kind in ("session", "session_meta")
                        else None,
                        session_id,
                    )
                )
                or session_id
            )
            if kind not in ("usage", "llm_usage", "assistant", "message"):
                continue
            if (
                kind == "message"
                and _first(message.get("role"), row.get("role")) != "assistant"
            ):
                continue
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


def parse_agy_root(
    root: Path, files: Iterable[tuple[Path, Path]], *, label: str = "agy"
) -> tuple[list[dict], dict]:
    stats = _source_stats("agy", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    for path, _ in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        rows = _iter_jsonl_tolerant(path, stats)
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


def _has_gdd_run(note: str) -> bool:
    return any(token.startswith("run=") for token in note.split())


def read_gdd_ledger(path: Path) -> tuple[list[dict], dict]:
    stats = _source_stats("gdd-ledger", path.name)
    rows: list[dict] = []
    try:
        with path.open("rb") as handle:
            stats["files"] = 1
            for index, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    cells = line.decode("utf-8").rstrip("\n\r").split("\t")
                except UnicodeDecodeError:
                    stats["errors"].append(f"{path.name}:{index}: invalid UTF-8")
                    stats["skipped_lines"] += 1
                    continue
                if index == 1 and tuple(cells) == GDD_COLUMNS:
                    continue
                if len(cells) != len(GDD_COLUMNS):
                    stats["errors"].append(
                        f"{path.name}:{index}: expected {len(GDD_COLUMNS)} columns, got {len(cells)}"
                    )
                    stats["skipped_lines"] += 1
                    continue
                row = dict(zip(GDD_COLUMNS, cells, strict=True))
                if row["stage"].strip() not in AGENT_GDD_STAGES and _has_gdd_run(
                    row["note"]
                ):
                    stats["errors"].append(
                        f"{path.name}:{index}: invalid dispatch stage {row['stage']!r}"
                    )
                    stats["skipped_lines"] += 1
                    continue
                rows.append(row)
    except FileNotFoundError:
        stats["status"] = "not-found"
    except OSError as exc:
        stats["errors"].append(f"{path.name}: unreadable TSV ({exc.strerror})")
    return rows, stats


def _gdd_run_tokens(usage: object, agent: str | None) -> tuple[dict, bool]:
    if not isinstance(usage, dict):
        return _empty_tokens(), False
    # OMP/Pi/Omo share agent_run.fold_message_events; Claude's result also
    # reports uncached input. Codex's turn.completed input already includes cache.
    # OpenCode adds its separately reported reasoning to the observed total.
    additive = agent in ("omp", "pi", "omo", "claude", "opencode")
    tokens, complete = _normalize_tokens(usage, input_includes_cache=not additive)
    recorded = _nonneg_int(usage.get("total_tokens"))
    if not any(tokens.values()) and not recorded:
        # A GDD accumulator starts at all zeroes even when no usage was observed.
        return _empty_tokens(), False
    if (
        not additive
        and agent != "codex"
        and (tokens["cache_read_tokens"] or tokens["cache_write_tokens"])
    ):
        tokens["input_tokens"] = tokens["total_tokens"] = None
        return tokens, False
    if recorded == 0:
        tokens["total_tokens"] = None
        return tokens, False
    if complete and recorded is not None and recorded != tokens["total_tokens"]:
        difference = recorded - tokens["total_tokens"]
        if (
            additive
            and agent != "opencode"
            and difference > 0
            and tokens["cache_write_tokens"] is None
        ):
            # The bundled launcher keeps the cache writes in the total, but
            # its additive adapters do not persist a separate write counter.
            tokens["input_tokens"] += difference
            tokens["cache_write_tokens"] = difference
        else:
            # Keep the recorded total, not a contradictory or invented breakdown.
            tokens = _empty_tokens()
        tokens["total_tokens"] = recorded
    elif recorded and not any(value is not None for value in tokens.values()):
        tokens["total_tokens"] = recorded
    return tokens, tokens["total_tokens"] is not None


def read_gdd_run_states(
    root: Path, files: Iterable[tuple[Path, Path]], *, label: str = "gdd-runs"
) -> tuple[list[dict], dict]:
    stats = _source_stats("gdd-runs", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    for path, realpath in files:
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            stats["errors"].append(f"{rel}: {exc}")
            continue
        if not isinstance(state, dict):
            stats["errors"].append(f"{rel}: expected object")
            continue
        name = path.parent.name
        runner_session_id = _as_str(state.get("session_id"))
        agent = _as_str(state.get("agent"))
        agent = agent.casefold() if agent else None
        terminal = state.get("state") in TERMINAL_GDD_RUN_STATES
        tokens, has_usage = (
            _gdd_run_tokens(state.get("usage"), agent)
            if terminal
            else (_empty_tokens(), False)
        )
        duration = _nonneg_number(state.get("duration_s")) if terminal else None
        latency = duration * 1000.0 if duration is not None else None
        started = _as_str(state.get("started"))
        run_dir = state.get("run_dir")
        model = _as_str(_first(state.get("observed_model"), state.get("model")))
        provider = _as_str(
            _first(state.get("observed_provider"), state.get("provider"))
        )
        record = _record(
            record_id=f"gdd-run:{label}:{rel}",
            source="gdd-run",
            source_file=rel,
            session_id=runner_session_id or name,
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
            timestamp=started or _as_str(state.get("ended")),
            snapshot_mode="cumulative_deduped",
            has_usage=has_usage,
            data_origin=_as_str(state.get("data_origin")),
        )
        record.update(
            run_name=name,
            runner_session_id=runner_session_id,
            agent=agent,
            run_dir=run_dir
            if isinstance(run_dir, str) and run_dir
            else str(realpath.parent),
            started=started,
            resumed_from=_as_str(state.get("resumed_from")),
            terminal=terminal,
        )
        records.append(record)
        sessions[rel] = has_usage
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
        note = str(row.get("note") or "").lstrip()
        if (
            stage not in AGENT_GDD_STAGES
            or note.startswith("exit=")
            or (stage == "verify" and not _has_gdd_run(note))
        ):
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
