"""Read-only usage extractors for Claude, OMP, Pi, and Agy logs."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from . import agy_log, claude_log, omp_log
from .session_events import session_facts
from .steps import split_model_identity
from .usage_common import (
    keyed,
    _as_str,
    _empty_tokens,
    _first,
    _iter_jsonl_tolerant,
    _nonneg_int,
    _nonneg_number,
    _record,
    _source_stats,
    session_meta,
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
    return keyed(records, source), stats


def _claude_session(path: Path, rows: list[dict]) -> tuple[str, str | None]:
    """(session key, parent key). A session is its records' ``sessionId`` (else the file
    stem); a Subagent Session is ``<sid>:agent:<id>``, its parent the main session or the
    subagent that spawned it."""
    native = next((sid for row in rows if (sid := _as_str(row.get("sessionId")))), None)
    if (link := claude_log.subagent_link(path)) is None:
        return native or path.stem, None
    session, agent, parent_agent = link
    parent = f"{session}:agent:{parent_agent}" if parent_agent else session
    return f"{session}:agent:{agent}", parent


def parse_claude_roots(
    roots: Iterable[tuple[Path, str, Iterable[tuple[Path, Path]]]],
) -> list[tuple[list[dict], dict]]:
    """Usage from Claude Code session files through the Session Event decoder.

    Usage is the last record per ``message.id`` (streamed records repeat it, and a resumed
    session copies it); the ``<synthetic>`` model is not a model. A stream-json stdout capture
    (``system/init`` or ``result``) is reported unsupported and is not read for usage or cost.
    """
    parsed: list[tuple[list[dict], dict]] = []
    latest: dict[str, tuple[int, int]] = {}
    for root_index, (root, label, files) in enumerate(roots):
        stats = _source_stats("claude", label)
        records: list[dict] = []
        sessions: set[str] = set()
        facts = {"user_turns": 0, "tool_calls": 0, "tool_errors": 0}
        if not root.exists():
            stats["status"] = "not-found"
            parsed.append((records, stats))
            continue
        for path, _ in files:
            stats["files"] += 1
            rel = path.relative_to(root).as_posix()
            rows = _iter_jsonl_tolerant(path, stats)
            session_key, parent = _claude_session(path, rows)
            sessions.add(session_key)
            labels: dict = {}
            events = []
            if any(claude_log.is_stdout_capture(row) for row in rows):
                stats["errors"].append(f"{path.name}: {claude_log.UNSUPPORTED_STDOUT}")
                stats.setdefault("unsupported", []).append(
                    claude_log.UNSUPPORTED_STDOUT
                )
            for number, row in enumerate(rows, 1):
                if row.get("type") == "mirror_meta":
                    labels.update(
                        {k: v for k, v in session_meta(row).items() if v is not None}
                    )
                    continue
                row_events = claude_log.decode(row, f"{rel}:{number}", number)
                events.extend(row_events)
                message = raw if isinstance(raw := row.get("message"), dict) else {}
                synthetic = message.get("model") == claude_log.SYNTHETIC_MODEL
                for event in row_events:
                    if event.kind != "assistant" or synthetic:
                        continue  # a <synthetic> error stub is not a model turn
                    used = next((e for e in row_events if e.kind == "usage"), None)
                    tokens = (
                        used.tokens if used is not None else None
                    ) or _empty_tokens()
                    row_session = (
                        session_key
                        if parent is not None
                        else _as_str(row.get("sessionId")) or session_key
                    )
                    record = _record(
                        record_id=f"claude:{rel}:{number}",
                        source="claude",
                        source_file=rel,
                        session_id=row_session,
                        task_id=_as_str(
                            _first(
                                message.get("task_id"),
                                row.get("task_id"),
                                labels.get("task_id"),
                            )
                        ),
                        parent_session=parent,
                        role=_as_str(
                            _first(
                                message.get("mirror_role"),
                                row.get("mirror_role"),
                                labels.get("role"),
                            )
                        ),
                        stage=_as_str(_first(row.get("stage"), labels.get("stage"))),
                        attempt=_nonneg_int(
                            _first(row.get("attempt"), labels.get("attempt"))
                        ),
                        is_subagent=parent is not None,
                        provider=_as_str(event.provider),
                        model=_as_str(event.model),
                        tokens=tokens,
                        latency_ms=_nonneg_number(
                            _first(message.get("latency_ms"), row.get("latency_ms"))
                        ),
                        timestamp=event.timestamp or None,
                        snapshot_mode="delta",
                        has_usage=tokens["total_tokens"] is not None,
                        data_origin=_as_str(
                            _first(row.get("data_origin"), labels.get("data_origin"))
                        ),
                    )
                    key = event.call_id and f"{row_session}\0{event.call_id}"
                    if key:
                        record["message_id"] = event.call_id
                        latest[key] = (root_index, len(records))
                    records.append(record)
                    sessions.add(row_session)
            for key, value in session_facts(events).items():
                facts[key] += value
        stats["session_facts"] = facts
        parsed.append((records, stats))
        stats["_sessions"] = sessions
    keep = set(latest.values())
    result: list[tuple[list[dict], dict]] = []
    for root_index, (records, stats) in enumerate(parsed):
        sessions = stats.pop("_sessions", set())
        records = [
            record
            for index, record in enumerate(records)
            if "message_id" not in record or (root_index, index) in keep
        ]
        used_sessions = {r["session_id"] for r in records if r["has_usage"]}
        stats["turns_total"] = len(records)
        stats["turns_with_usage"] = sum(1 for r in records if r["has_usage"])
        stats["snapshot_modes"]["delta"] = len(records)
        stats["sessions"] = len(sessions)
        stats["sessions_with_usage"] = len(used_sessions)
        result.append((keyed(records, "claude"), stats))
    return result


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
    return keyed(records, "agy"), stats
