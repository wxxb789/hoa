"""Read-only usage extractors for Claude, OMP, Pi, and Agy logs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from . import agy_log, omp_log
from .session_events import session_facts
from .steps import split_model_identity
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


def _canonical_usage_object(raw: object) -> tuple[dict, bool]:
    if not isinstance(raw, dict):
        return _empty_tokens(), False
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
    """Usage from OMP or Pi session files through the Session Event decoder.

    A fork copies its parent's entries with their ids and timestamps; those entries belong to
    the parent and are skipped in the fork. A session is a subagent only when it sits in
    ``<session>/`` beside its parent's ``<session>.jsonl``.
    """
    label = label or source
    stats = _source_stats(source, label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    parsed = []
    for path, _ in files:
        stats["files"] += 1
        malformed: list[int] = []
        stdout: list[int] = []
        try:
            entries = list(omp_log.read(path, malformed, stdout))
        except OSError as exc:
            stats["errors"].append(f"{path.name}: unreadable JSONL ({exc.strerror})")
            stats["skipped_lines"] += 1
            continue
        if malformed:
            stats["errors"].append(
                f"{path.name}: skipped {len(malformed)} malformed JSONL rows"
            )
            stats["skipped_lines"] += len(malformed)
        if stdout:
            message = omp_log.UNSUPPORTED_STDOUT.format(fmt=source)
            stats["errors"].append(f"{path.name}: {message}")
            stats.setdefault("unsupported", []).append(message)
        header = next((row for row, _ in entries if row.get("type") == "session"), {})
        parsed.append((path, header, entries))
    file_ids = {
        path.resolve(): session_meta(header)["session_id"] for path, header, _ in parsed
    }
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    facts = {"user_turns": 0, "tool_calls": 0, "tool_errors": 0}
    origins = set(stats.get("data_origins", ()))
    for path, header, entries in parsed:
        rel = path.relative_to(root).as_posix()
        meta = session_meta(header)
        session_id = meta["session_id"] or rel
        sessions.setdefault(session_id, False)
        # A subagent lives in `<parent>/` beside its parent's `<parent>.jsonl`.
        parent_file = path.parent.with_name(f"{path.parent.name}.jsonl")
        is_subagent = parent_file.is_file()
        parent_session = (
            file_ids.get(parent_file.resolve()) or meta["parent_session"]
            if is_subagent
            else None
        )
        if origin := meta["data_origin"]:
            origins.add(origin)
        copied = omp_log.copied_keys(path)
        entries = [
            (row, row_events)
            for row, row_events in entries
            if omp_log.entry_key(row) not in copied
        ]
        events = [event for _, row_events in entries for event in row_events]
        for key, value in session_facts(events).items():
            facts[key] += value
        turn_index = 0
        current_provider = meta["provider"] or ""
        current_model = meta["model"] or ""
        for row, row_events in entries:
            if row.get("type") == "model_change":
                current_provider, current_model = split_model_identity(
                    _as_str(_first(row.get("provider"), current_provider or None))
                    or "",
                    _as_str(
                        _first(
                            row.get("modelId"), row.get("model"), current_model or None
                        )
                    )
                    or "",
                )
                continue
            if row.get("type") == "session" and row is not header:
                # A file can hold more than one session header (HOA cohort fixtures).
                meta = session_meta(row)
                session_id = meta["session_id"] or rel
                sessions.setdefault(session_id, False)
                current_provider = meta["provider"] or ""
                current_model = meta["model"] or ""
                continue
            # HOA cohort labels (task, role, stage, attempt, latency, origin) may annotate a row.
            message = row.get("message") if isinstance(row.get("message"), dict) else {}
            label = {
                key: _first(message.get(key), row.get(key), meta.get(key))
                for key in ("task_id", "stage", "attempt", "data_origin")
            }
            label["role"] = _first(
                message.get("mirror_role"), row.get("mirror_role"), meta["role"]
            )
            latency = _nonneg_number(
                _first(
                    message.get("latency_ms"),
                    message.get("duration_ms"),
                    message.get("durationMs"),
                    row.get("latency_ms"),
                    row.get("duration_ms"),
                    row.get("durationMs"),
                    row.get("duration"),
                )
            )
            usage_events = [event for event in row_events if event.kind == "usage"]
            assistant = next((e for e in row_events if e.kind == "assistant"), None)
            if not usage_events and assistant is not None:
                usage_events = [None]  # an assistant turn without usage stays visible
            for event in usage_events:
                turn_index += 1
                has_usage = (
                    event is not None and event.tokens["total_tokens"] is not None
                )
                source_event = event if event is not None else assistant
                provider, model = split_model_identity(
                    source_event.provider, source_event.model
                )
                if source_event.kind == "assistant" or row.get("type") == "message":
                    # A turn without its own identity runs on the session's current model.
                    provider = provider or current_provider
                    model = model or current_model
                    current_provider, current_model = provider, model
                records.append(
                    _record(
                        record_id=f"{source}:{rel}:{turn_index}",
                        source=source,
                        source_file=rel,
                        session_id=session_id,
                        task_id=_as_str(label["task_id"]),
                        parent_session=parent_session,
                        role=_as_str(label["role"]),
                        stage=_as_str(label["stage"]),
                        attempt=_nonneg_int(label["attempt"]),
                        is_subagent=is_subagent,
                        provider=provider or None,
                        model=model or None,
                        tokens=event.tokens if event is not None else _empty_tokens(),
                        latency_ms=latency,
                        timestamp=source_event.timestamp or _as_str(row.get("ts")),
                        snapshot_mode="delta",
                        has_usage=has_usage,
                        data_origin=_as_str(label["data_origin"]),
                    )
                )
                if origin := _as_str(label["data_origin"]):
                    origins.add(origin)
                sessions[session_id] = sessions[session_id] or has_usage
                stats["turns_total"] += 1
                stats["turns_with_usage"] += int(has_usage)
                stats["snapshot_modes"]["delta"] += 1
    if origins:
        stats["data_origins"] = sorted(origins)
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    stats["session_facts"] = facts
    return records, stats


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


def parse_agy_root(
    root: Path, files: Iterable[tuple[Path, Path]], *, label: str = "agy"
) -> tuple[list[dict], dict]:
    """Usage from Antigravity ``transcript_full.jsonl`` files; other JSONL copies are skipped."""
    stats = _source_stats("agy", label)
    if not root.exists():
        stats["status"] = "not-found"
        return [], stats
    records: list[dict] = []
    sessions: dict[str, bool] = {}
    facts = {"user_turns": 0, "tool_calls": 0, "tool_errors": 0}
    for path, _ in files:
        if not agy_log.is_transcript(path):
            continue
        stats["files"] += 1
        rel = path.relative_to(root).as_posix()
        sid = agy_log.session_id(path)
        malformed: list[int] = []
        try:
            events = list(agy_log.read(path, malformed))
        except OSError as exc:
            stats["errors"].append(f"{path.name}: unreadable JSONL ({exc.strerror})")
            stats["skipped_lines"] += 1
            continue
        if malformed:
            stats["errors"].append(
                f"{path.name}: skipped {len(malformed)} malformed JSONL rows"
            )
            stats["skipped_lines"] += len(malformed)
        for key, value in session_facts(events).items():
            facts[key] += value
        usage = {event.line: event for event in events if event.kind == "usage"}
        has_any = False
        for turn_index, event in enumerate(
            (event for event in events if event.kind == "assistant"), start=1
        ):
            used = usage.get(event.line)
            tokens = used.tokens if used is not None else _empty_tokens()
            has_usage = used is not None
            provider, model = split_model_identity(event.provider, event.model)
            records.append(
                _record(
                    record_id=f"agy:{rel}:{turn_index}",
                    source="agy",
                    source_file=rel,
                    session_id=sid,
                    task_id=None,
                    parent_session=None,
                    role=None,
                    stage=None,
                    attempt=None,
                    is_subagent=False,
                    provider=provider or None,
                    model=model or None,
                    tokens=tokens,
                    latency_ms=None,
                    timestamp=None,
                    snapshot_mode="delta",
                    has_usage=has_usage,
                    data_origin=None,
                )
            )
            has_any = has_any or has_usage
            stats["turns_total"] += 1
            stats["turns_with_usage"] += int(has_usage)
            stats["snapshot_modes"]["delta"] += 1
        sessions[sid] = sessions.get(sid, False) or has_any
    stats["sessions"] = len(sessions)
    stats["sessions_with_usage"] = sum(1 for value in sessions.values() if value)
    stats["session_facts"] = facts
    stats["unsupported"] = list(agy_log.UNSUPPORTED)
    return records, stats
