"""Read-only Codex usage extractors for rollout, exec stream, and SQLite snapshots."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .usage_codex_reconcile import _append_codex_record, _select_codex_representation
from .usage_common import (
    ROLES,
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


def codex_meta(record: dict) -> dict:
    meta = session_meta(record)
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


def _parse_codex_rollout_file(rows: list[dict], rel: str, stats: dict) -> list[dict]:
    rollout_meta: dict = {}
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
            meta = codex_meta(row)
            rollout_meta = {
                **rollout_meta,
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
            row_meta = session_meta(row)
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
        rollout_meta.get("session_id")
        or next((sid for row in rows if (sid := codex_meta(row)["session_id"])), None)
        or rel
    )
    parent = rollout_meta.get("parent_session")
    base_task = rollout_meta.get("task_id")
    base_role = rollout_meta.get("role")
    base_stage = rollout_meta.get("stage")
    base_origin = rollout_meta.get("data_origin")
    is_subagent = bool(rollout_meta.get("is_subagent")) or bool(parent)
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
            attempt=_first(ctx["attempt"], rollout_meta.get("attempt")),
            is_subagent=is_subagent,
            provider=None
            if ctx.get("mixed_model")
            else provider or rollout_meta.get("provider"),
            model=None
            if ctx.get("mixed_model")
            else model or rollout_meta.get("model"),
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
    if not chosen and rollout_meta:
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
                provider=rollout_meta.get("provider"),
                model=rollout_meta.get("model"),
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
        meta = session_meta(row)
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


def parse_codex_roots(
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
