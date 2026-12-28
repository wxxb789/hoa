"""Extract Codex sessions from rollouts or the local SQLite history stores."""

import json
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import ExitStack, closing
from itertools import batched, groupby
from operator import itemgetter
from pathlib import Path

from .session_events import session_key
from .codex_log import is_rollout, resolve, rollouts
from .codex_rollout import (
    _codex_clean_thread,
    _codex_project,
    _codex_steps,
    _read_codex_rollout_with_cursor,
)
from .redact import redact_text
from .sources import EmitSession, Scope, first_user_brief


def _open_codex_db(stack: ExitStack, path: Path) -> tuple[sqlite3.Connection, bool]:
    resolved = path.resolve()
    uri = resolved.as_uri() + "?mode=ro"
    with resolved.open("rb") as stream:
        wal_mode = stream.read(20)[18:20] == b"\x02\x02"
    # mode=ro alone can create WAL sidecars in a writable directory.
    use_immutable = wal_mode and not all(
        resolved.with_name(f"{resolved.name}-{suffix}").exists()
        for suffix in ("wal", "shm")
    )
    if not use_immutable:
        try:
            with ExitStack() as opened:
                db = opened.enter_context(
                    closing(sqlite3.connect(uri, uri=True, timeout=0.1))
                )
                db.execute("BEGIN")
                db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
                stack.enter_context(opened.pop_all())
                return db, False
        except sqlite3.OperationalError as exc:
            if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            ):
                raise
    print(
        f"codex: {path}: using immutable read-only view; recent WAL changes may be unavailable",
        file=sys.stderr,
    )
    return stack.enter_context(
        closing(sqlite3.connect(uri + "&immutable=1", uri=True))
    ), True


def _has_thread_turns(db: sqlite3.Connection) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'thread_turns'"
        ).fetchone()
    )


def _turn_anomaly_row(
    ord_start: object,
    ord_end: object,
    status: object,
    err_json: object,
    *,
    as_json: bool = False,
) -> tuple[int, str, object]:
    ordinal = int(ord_end if ord_end is not None else (ord_start or 0))
    kind = (
        "turnAborted"
        if status in ("interrupted", "aborted") and not err_json
        else "turnFailed"
    )
    payload = (
        {"reason": status or "aborted"}
        if kind == "turnAborted"
        else {"error": err_json or status or "failed"}
    )
    return (
        ordinal,
        kind,
        (json.dumps(payload, ensure_ascii=False) if as_json else payload),
    )


def extract_codex_root(
    root: Path, scope: Scope, emit: EmitSession, *, include_subagents: bool = False
) -> dict:
    coverage = dict(
        root=str(root),
        status="available",
        included_threads=0,
        skipped_threads=0,
        jsonl_backed=0,
        sqlite_backed=0,
    )
    if not root.is_dir():
        coverage["status"] = "not-found"
        return coverage

    def emit_thread(
        tid: str,
        project: str | None,
        path: str,
        backing: str,
        include_clean: bool,
        meta: dict,
        steps: list[dict],
    ) -> None:
        if (
            project is None
            or not steps
            or not (
                include_clean
                or include_subagents
                or meta["tool_errors"]
                or meta.get("stop_anomalies")
            )
        ):
            coverage["skipped_threads"] += 1
            return
        if parent := meta.get("parent_session"):
            meta["parent_session"] = session_key("codex", parent)
        emitted = emit(session_key("codex", tid), "codex", project, path, meta, steps)
        if emitted is False:
            coverage["skipped_threads"] += 1
            return
        coverage["included_threads"] += 1
        coverage[backing] += 1

    state_path = root / "state_5.sqlite"
    history_path = root / "thread_history_1.sqlite"
    if state_path.is_file() and history_path.is_file():
        with ExitStack() as stack:
            state, state_immutable = _open_codex_db(stack, state_path)
            history, history_immutable = _open_codex_db(stack, history_path)
            if state_immutable or history_immutable:
                coverage["immutable_fallback"] = True
                if scope.cursor is not None:
                    scope.cursor.hold_watermark = True
            cols = {row[1] for row in state.execute("PRAGMA table_info(threads)")}
            model_expr = "model" if "model" in cols else "NULL"
            provider_expr = "model_provider" if "model_provider" in cols else "NULL"
            has_thread_turns = _has_thread_turns(history)
            pending: dict[str, tuple[str, bool, bool, str | None, str | None]] = {}
            effective_db_since = (
                scope.db_since if scope.db_since is not None else scope.since
            )
            use_json_cursor = scope.cursor is not None and scope.cursor.is_json
            if use_json_cursor and scope.since is None:
                # Let JSON line-offset cursor inspect JSONL-backed rollouts directly; filter SQLite-only rows below.
                since_clause, params = ("", ())
            elif effective_db_since is not None:
                since_clause, params = (
                    "WHERE updated_at >= ? ",
                    (effective_db_since.timestamp(),),
                )
            else:
                since_clause, params = ("", ())
            updated_expr = "updated_at" if "updated_at" in cols else "NULL"
            for (
                tid,
                cwd,
                rollout_path,
                source,
                role,
                row_model,
                row_provider,
                updated_at,
            ) in state.execute(
                f"SELECT id, cwd, rollout_path, thread_source, agent_role, {model_expr}, {provider_expr}, {updated_expr} FROM threads "
                f"{since_clause}ORDER BY id",
                params,
            ):
                project = _codex_project(cwd, scope)
                if project is None:
                    coverage["skipped_threads"] += 1
                    continue
                include_clean = _codex_clean_thread(source, role)
                rollout = resolve(root / rollout_path) if rollout_path else None
                if rollout is not None and is_rollout(rollout) and rollout.is_file():
                    try:
                        parsed = _read_codex_rollout_with_cursor(
                            rollout,
                            scope,
                            check_mtime=False,
                            models=(row_model,) if row_model else (),
                            providers=(row_provider,) if row_provider else (),
                        )
                    except OSError as exc:
                        print(f"codex: skipped {exc}", file=sys.stderr)
                        parsed = None  # counted as skipped below
                    if parsed is None:
                        coverage["skipped_threads"] += 1
                        continue
                    meta, steps = parsed
                    meta["is_subagent"] = meta["is_subagent"] or source == "subagent"
                    emit_thread(
                        tid,
                        project,
                        str(rollout),
                        "jsonl_backed",
                        include_clean,
                        meta,
                        steps,
                    )
                else:
                    if (
                        use_json_cursor
                        and scope.since is None
                        and effective_db_since is not None
                        and updated_at is not None
                        and float(updated_at) < effective_db_since.timestamp()
                    ):
                        coverage["skipped_threads"] += 1
                        continue
                    pending[tid] = (
                        project,
                        include_clean,
                        source == "subagent",
                        row_model,
                        row_provider,
                    )

            # Batch across threads, including when an exported store has no index.
            for batch in batched(tuple(pending), 500):
                placeholders = ",".join("?" for _ in batch)
                turn_anomalies: dict[str, list[tuple[int, str, dict]]] = {}
                if has_thread_turns:
                    for tid, ord_start, ord_end, status, err_json in history.execute(
                        "SELECT thread_id, rollout_ordinal, rollout_end_ordinal, status, error_json FROM thread_turns "
                        f"WHERE thread_id IN ({placeholders}) AND (status IN ('failed', 'interrupted', 'aborted') OR error_json IS NOT NULL) "
                        "ORDER BY thread_id, rollout_ordinal ASC",
                        batch,
                    ):
                        ordinal, kind, payload = _turn_anomaly_row(
                            ord_start, ord_end, status, err_json
                        )
                        turn_anomalies.setdefault(tid, []).append(
                            (ordinal, kind, payload)
                        )  # type: ignore[arg-type]
                rows = history.execute(
                    "SELECT thread_id, rollout_ordinal, item_type, item_json FROM thread_items "
                    f"WHERE thread_id IN ({placeholders}) ORDER BY thread_id, rollout_ordinal ASC",
                    batch,
                )
                for tid, items in groupby(rows, key=itemgetter(0)):
                    project, include_clean, is_subagent, row_model, row_provider = (
                        pending.pop(tid)
                    )
                    combined_rows = [row[1:] for row in items]
                    if extra := turn_anomalies.pop(tid, None):
                        combined_rows.extend(extra)
                        combined_rows.sort(key=itemgetter(0))
                    meta, steps = _codex_steps(
                        combined_rows,
                        scope.redact,
                        scope.extra_high_signal,
                        models=(row_model,) if row_model else (),
                        providers=(row_provider,) if row_provider else (),
                        strip_prefixes=scope.strip_prefixes,
                        start_line=0,
                    )
                    meta["brief_excerpt"] = first_user_brief(
                        steps, max_chars=scope.brief_chars
                    )
                    meta["is_subagent"] = is_subagent
                    emit_thread(
                        tid,
                        project,
                        f"{history_path}#thread={tid}",
                        "sqlite_backed",
                        include_clean,
                        meta,
                        steps,
                    )
                for tid, extra in turn_anomalies.items():
                    if tid in pending:
                        project, include_clean, is_subagent, row_model, row_provider = (
                            pending.pop(tid)
                        )
                        meta, steps = _codex_steps(
                            extra,
                            scope.redact,
                            scope.extra_high_signal,
                            models=(row_model,) if row_model else (),
                            providers=(row_provider,) if row_provider else (),
                            strip_prefixes=scope.strip_prefixes,
                            start_line=0,
                        )
                        meta["brief_excerpt"] = first_user_brief(
                            steps, max_chars=scope.brief_chars
                        )
                        meta["is_subagent"] = is_subagent
                        emit_thread(
                            tid,
                            project,
                            f"{history_path}#thread={tid}",
                            "sqlite_backed",
                            include_clean,
                            meta,
                            steps,
                        )
            coverage["skipped_threads"] += len(pending)
    else:
        for rollout in rollouts(root):
            if rollout.is_file():
                if scope.cursor is not None and scope.cursor.is_json:
                    stat_now = rollout.stat()
                    prev = scope.cursor.get(rollout)
                    if (
                        prev is not None
                        and stat_now.st_size == prev.size
                        and stat_now.st_mtime_ns == prev.mtime_ns
                    ):
                        continue
                try:
                    parsed = _read_codex_rollout_with_cursor(
                        rollout, scope, check_project=True
                    )
                except OSError as exc:
                    print(f"codex: skipped {exc}", file=sys.stderr)
                    parsed = None  # counted as skipped below
                if parsed is None:
                    if scope.cursor is None or not scope.cursor.is_json:
                        if scope.modified_since(rollout):
                            coverage["skipped_threads"] += 1
                    else:
                        coverage["skipped_threads"] += 1
                    continue
                meta, steps = parsed
                emit_thread(
                    meta["tid"],
                    meta["project"],
                    str(rollout),
                    "jsonl_backed",
                    meta["include_clean"],
                    meta,
                    steps,
                )
    return coverage


def extract_codex_memories(root: Path, scope: Scope) -> tuple[dict, list[dict]]:
    mem_path = root / "memories_1.sqlite"
    state_path = root / "state_5.sqlite"
    if not mem_path.is_file() or not state_path.is_file():
        return {"root": str(root), "status": "not-found", "memory_count": 0}, []
    memories: list[dict] = []
    skipped = 0
    with ExitStack() as stack:
        mem_db, mem_immutable = _open_codex_db(stack, mem_path)
        state_db, state_immutable = _open_codex_db(stack, state_path)
        if (mem_immutable or state_immutable) and scope.cursor is not None:
            scope.cursor.hold_watermark = True
        cwds = dict(state_db.execute("SELECT id, cwd FROM threads").fetchall())
        effective_db_since = (
            scope.db_since if scope.db_since is not None else scope.since
        )
        since_ts = effective_db_since.timestamp() if effective_db_since else None
        try:
            rows = mem_db.execute(
                "SELECT thread_id, source_updated_at, rollout_summary, raw_memory FROM stage1_outputs ORDER BY thread_id"
            ).fetchall()
        except sqlite3.OperationalError:
            return {
                "root": str(root),
                "status": "schema-unsupported",
                "memory_count": 0,
            }, []
        for tid, updated_at, summary, raw_mem in rows:
            if (
                since_ts is not None
                and updated_at is not None
                and float(updated_at) < since_ts
            ):
                skipped += 1
                continue
            cwd = cwds.get(tid)
            if not cwd:
                skipped += 1
                continue
            project = _codex_project(cwd, scope)
            if project is None:
                skipped += 1
                continue
            body = str(summary or raw_mem or "").strip()
            if not body:
                skipped += 1
                continue
            redacted = redact_text(body, scope.redact)
            memories.append(
                {
                    "id": f"codex-memory:{project}:{tid}",
                    "runtime": "codex-memory",
                    "project": project,
                    "path": f"{mem_path}#thread={tid}",
                    "chars": len(redacted),
                    "text": f"MEMORY codex-memory:{project}:{tid}\n{redacted}",
                }
            )
    return {
        "root": str(root),
        "status": "available",
        "memory_count": len(memories),
        "skipped_memories": skipped,
    }, memories


def read_codex_evidence(
    path: Path, thread_id: str, start: int, end: int
) -> Iterator[tuple[int, str, str]]:
    with ExitStack() as stack:
        db, _ = _open_codex_db(stack, path)
        rows = list(
            db.execute(
                "SELECT rollout_ordinal, item_type, item_json FROM thread_items "
                "WHERE thread_id = ? AND rollout_ordinal BETWEEN ? AND ? ORDER BY rollout_ordinal",
                (thread_id, start, end),
            )
        )
        if _has_thread_turns(db):
            for ord_start, ord_end, status, err_json in db.execute(
                "SELECT rollout_ordinal, rollout_end_ordinal, status, error_json FROM thread_turns "
                "WHERE thread_id = ? AND COALESCE(rollout_end_ordinal, rollout_ordinal, 0) BETWEEN ? AND ? "
                "AND (status IN ('failed', 'interrupted', 'aborted') OR error_json IS NOT NULL) "
                "ORDER BY COALESCE(rollout_end_ordinal, rollout_ordinal, 0) ASC",
                (thread_id, start, end),
            ):
                ordinal, kind, item_json = _turn_anomaly_row(
                    ord_start, ord_end, status, err_json, as_json=True
                )
                rows.append((ordinal, kind, str(item_json)))
            rows.sort(key=itemgetter(0))
        yield from rows
