"""Read-only usage extractors for Claude, OMP, Pi, Cursor, and Agy logs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from .usage_common import (
    _as_str,
    _empty_tokens,
    _first,
    _iter_jsonl_tolerant,
    _nonneg_int,
    _nonneg_number,
    _normalize_tokens,
    _record,
    _source_stats,
    session_meta,
    usage_files,
)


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
        meta = session_meta({})
        seen_ids: set[str] = set()
        turn_index = 0
        session_id = ""
        file_sessions = path_sessions[realpath]
        for row in rows:
            kind = row.get("type")
            if kind == "session":
                meta = session_meta(row)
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
    return parse_claude_roots(((root, label, usage_files(root, "claude", set())),))[0]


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
                parent_session = session_meta(row)["parent_session"] or parent_session
            if kind == "system" and row.get("subtype") == "init":
                session_id = _as_str(_first(row.get("session_id"), session_id)) or ""
                init_provider = (
                    _as_str(_first(row.get("provider"), init_provider)) or ""
                )
                init_model = _as_str(_first(row.get("model"), init_model)) or ""
                continue
            if kind == "mirror_meta":
                meta = session_meta(row)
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


def parse_claude_roots(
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
            meta = session_meta(row)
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
            meta = session_meta(row)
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
