"""Extract Antigravity / Orca (agy) sessions from SQLite summary stores and JSONL transcripts."""

from __future__ import annotations

import os
import re
import sqlite3
import sys
from collections import deque
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from .redact import EXIT_ERR_RE, RegexPatterns, _summarize_tool, redact_text
from .sources import (
    EmitSession,
    Scope,
    first_user_brief,
    numbered_records,
    parse_with_cursor,
)
from .steps import (
    assistant_step,
    assistant_stop_step,
    is_read_only_tool_call,
    prepare_user_text,
    split_model_identity,
    stop_note,
    tool_result_step,
    user_step,
)

AGY_DIR_ENV = "HOA_HISTORY_AGY_DIR"
_ABNORMAL_AGY_STATUSES = frozenset(
    {"ERROR", "FAILED", "ABORTED", "CANCELLED", "CANCELED"}
)
_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def default_agy_dir(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the default AGY history directory via ``HOA_HISTORY_AGY_DIR`` or platform default."""
    env_map = os.environ if env is None else env
    configured = (env_map.get(AGY_DIR_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".gemini" / "antigravity-cli"


def _open_agy_db(stack: ExitStack, path: Path) -> tuple[sqlite3.Connection, bool]:
    resolved = path.resolve()
    uri = resolved.as_uri() + "?mode=ro"
    with resolved.open("rb") as stream:
        wal_mode = stream.read(20)[18:20] == b"\x02\x02"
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
        f"agy: {path}: using immutable read-only view; recent WAL changes may be unavailable",
        file=sys.stderr,
    )
    return stack.enter_context(
        closing(sqlite3.connect(uri + "&immutable=1", uri=True))
    ), True


def _table_columns(db: sqlite3.Connection, table_name: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table_name})")}


def _summary_projection(db: sqlite3.Connection, columns: tuple[str, ...]) -> str:
    existing = _table_columns(db, "conversation_summaries")
    return ", ".join(col if col in existing else "''" for col in columns)


def _has_table(db: sqlite3.Connection, table_name: str) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
    )


def _normalize_workspace_uri(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if _URI_SCHEME_RE.match(cleaned):
        parsed = urlparse(cleaned)
        path_part = unquote(parsed.path or "")
        # Strip leading slash from Windows drive URIs like file:///C:/repo.
        if re.match(r"^/[A-Za-z]:/", path_part):
            path_part = path_part[1:]
        return path_part or cleaned
    return cleaned


def _agy_project(
    workspace_uris: str, project_id: str, fallback: str, scope: Scope
) -> str | None:
    candidates: list[str] = []
    for token in re.split(r"[\n,;]+", workspace_uris or ""):
        norm = _normalize_workspace_uri(token)
        if norm:
            candidates.append(norm)
    primary = candidates[0] if candidates else (project_id.strip() or fallback)
    project = re.sub(r"[\\/:]+", "-", primary).strip("-") or "agy"
    names = tuple(dict.fromkeys([*candidates, project_id.strip(), project]))
    return project if scope.allows(*(n for n in names if n)) else None


def _parse_timestamp(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return None
        # Heuristic: millisecond/microsecond epochs vs seconds.
        if num > 1e14:
            return num / 1e6
        if num > 1e11:
            return num / 1e3
        return num
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _discover_agy_stores(root: Path) -> list[Path]:
    """Return AGY app-data stores directly at ``root`` or nested one level below it (e.g. Orca agy-sessions)."""
    if (root / "conversation_summaries.db").is_file() or (root / "brain").is_dir():
        return [root]
    stores: list[Path] = []
    for child in sorted(p for p in root.iterdir() if p.is_dir()):
        if (child / "conversation_summaries.db").is_file() or (
            child / "brain"
        ).is_dir():
            stores.append(child)
    return stores


def parse_agy_transcript_steps(
    path: Path,
    extra_redact: RegexPatterns | None = None,
    extra_high_signal: RegexPatterns = (),
    *,
    strip_prefixes: RegexPatterns = (),
    start_line: int = 1,
    max_bytes: int | None = None,
    prefetched_lines: list[bytes] | None = None,
    stream_stats: dict[str, object] | None = None,
) -> tuple[dict, list[dict]]:
    """Stream an AGY JSONL transcript into normalized steps and metadata."""
    pending_calls: deque[tuple[int, str, bool]] = deque()
    steps: list[dict] = []
    raw_lines = user_turns = tool_errors = stop_anomalies = 0
    models: set[str] = set()
    providers: set[str] = set()
    model_turns: list[tuple[str | None, str | None]] = []
    last_provider = last_model = ""
    pre_window_brief = ""
    saw_pre_window_user = False
    had_in_window_assistant = False
    pre_window_read_streak = 0

    for raw_lines, record in numbered_records(
        path,
        max_bytes=max_bytes,
        prefetched_lines=prefetched_lines,
        stream_stats=stream_stats,
    ):
        line = raw_lines
        in_window = line >= start_line
        rtype = str(record.get("type") or "").upper()
        status = str(record.get("status") or "").upper()

        if rtype == "USER_INPUT":
            text = str(record.get("content") or "").strip()
            if not in_window:
                if text:
                    pre_window_read_streak = 0
                    saw_pre_window_user = True
                    if not pre_window_brief:
                        pre_window_brief = prepare_user_text(
                            text, extra_redact, strip_prefixes
                        )
                continue
            if text:
                step = user_step(
                    line, text, extra_redact, strip_prefixes=strip_prefixes
                )
                if step is not None:
                    steps.append(step)
                    user_turns += 1
            continue

        if rtype == "PLANNER_RESPONSE":
            msg_provider, msg_model = split_model_identity(
                str(record.get("provider") or ""),
                str(record.get("model") or ""),
            )
            provider = msg_provider or (
                last_provider if not msg_model or msg_model == last_model else ""
            )
            model = msg_model or (
                last_model if not msg_provider or msg_provider == last_provider else ""
            )
            tool_calls = record.get("tool_calls") or []
            has_tools = isinstance(tool_calls, list) and bool(tool_calls)
            if has_tools:
                for call in tool_calls:
                    if not isinstance(call, dict):
                        continue
                    cname = str(call.get("name") or "tool")
                    cargs = call.get("args") or call.get("arguments") or {}
                    pending_calls.append(
                        (
                            line,
                            _summarize_tool(cname, cargs),
                            is_read_only_tool_call(cname, cargs),
                        )
                    )
            is_bad = status in _ABNORMAL_AGY_STATUSES
            err_msg = str(
                record.get("error") or record.get("error_message") or ""
            ).strip()
            if not in_window:
                if provider:
                    last_provider = provider
                if model:
                    last_model = model
                if is_bad or err_msg:
                    pre_window_read_streak = 0
                continue
            had_in_window_assistant = True
            if provider:
                providers.add(provider)
            if model:
                models.add(model)
            if provider or model:
                model_turns.append((provider or None, model or None))
            if is_bad:
                mapped_reason = (
                    "aborted"
                    if status in ("ABORTED", "CANCELLED", "CANCELED")
                    else "error"
                )
                if status in ("FAILED", "CANCELLED", "CANCELED"):
                    detail = (
                        f"{status.lower()}: {err_msg}" if err_msg else status.lower()
                    )
                else:
                    detail = err_msg
                note = stop_note(mapped_reason, detail, extra_redact)
            else:
                note = stop_note("", err_msg, extra_redact)
            anomalous = bool(note)
            stop_anomalies += int(anomalous)
            text = str(
                record.get("content")
                or record.get("response")
                or record.get("text")
                or ""
            ).strip()
            if text:
                steps.append(
                    assistant_step(
                        line,
                        text,
                        extra_redact,
                        pivot=anomalous,
                        note=note,
                        pending_tool=has_tools,
                    )
                )
            elif anomalous:
                steps.append(assistant_stop_step(line, note))
            continue

        if rtype == "GENERIC":
            if pending_calls:
                call_line, summary, read_only = pending_calls.popleft()
            else:
                tname = str(record.get("tool_name") or record.get("name") or "tool")
                call_line, summary, read_only = (
                    line,
                    tname,
                    is_read_only_tool_call(tname, {}),
                )
            exit_code = record.get("exit_code")
            content = str(record.get("content") or "")
            is_err = (exit_code not in (0, None)) or (status in _ABNORMAL_AGY_STATUSES)
            if not in_window:
                if read_only and not is_err and not EXIT_ERR_RE.search(content):
                    pre_window_read_streak += 1
                else:
                    pre_window_read_streak = 0
                continue
            if exit_code not in (0, None) and content:
                content = f"exit={exit_code} {content}"
            elif exit_code not in (0, None):
                content = f"exit={exit_code}"
            step = tool_result_step(
                line,
                call_line,
                summary,
                content,
                is_err,
                extra_redact,
                extra_high_signal,
                read_only=read_only,
            )
            tool_errors += int(step["pivot"])
            steps.append(step)
            continue

        if rtype in ("SYSTEM_MESSAGE", "ERROR"):
            is_bad = rtype == "ERROR" or status in _ABNORMAL_AGY_STATUSES
            if not in_window:
                if is_bad:
                    pre_window_read_streak = 0
                continue
            if is_bad:
                stop_anomalies += 1
                text = redact_text(str(record.get("content") or ""), extra_redact)[:320]
                steps.append(
                    {
                        "line": line,
                        "pivot": True,
                        "kind": "sys_warn",
                        "text": f"[L{line} SYS:{rtype.lower()}] {text}",
                    }
                )

    if (
        start_line > 1
        and steps
        and not had_in_window_assistant
        and (last_provider or last_model)
    ):
        if last_provider:
            providers.add(last_provider)
        if last_model:
            models.add(last_model)
        model_turns.append((last_provider or None, last_model or None))

    return {
        "raw_lines": raw_lines,
        "user_turns": user_turns,
        "tool_errors": tool_errors,
        "hook_errors": 0,
        "parent_session": None,
        "models": models,
        "providers": providers,
        "model_turns": model_turns,
        "stop_anomalies": stop_anomalies,
        "saw_pre_window_user": saw_pre_window_user,
        "pre_window_read_streak": pre_window_read_streak,
        **({"brief_excerpt": pre_window_brief} if pre_window_brief else {}),
    }, steps


def _sqlite_conversation_steps(
    db: sqlite3.Connection,
    conversation_id: str,
    title: str,
    preview: str,
    status: str,
    scope: Scope,
) -> tuple[dict, list[dict]]:
    steps: list[dict] = []
    user_turns = stop_anomalies = 0
    ordinal = 0

    if _has_table(db, "conversations_fts"):
        rows = db.execute(
            "SELECT chunk_index, chunk_first_step, user_body, agent_body "
            "FROM conversations_fts WHERE conversation_id = ? ORDER BY chunk_index ASC",
            (conversation_id,),
        ).fetchall()
        for chunk_idx, first_step, user_body, agent_body in rows:
            line = (
                int(first_step)
                if isinstance(first_step, int) and first_step >= 0
                else max(0, int(chunk_idx or 0))
            )
            if user_text := str(user_body or "").strip():
                step = user_step(
                    line, user_text, scope.redact, strip_prefixes=scope.strip_prefixes
                )
                if step is not None:
                    steps.append(step)
                    user_turns += 1
                    ordinal += 1
            if agent_text := str(agent_body or "").strip():
                steps.append(assistant_step(line, agent_text, scope.redact))
                ordinal += 1

    if not steps:
        for row_ord, kind, text in _sqlite_summary_rows(title, preview, status):
            if kind == "TITLE":
                step = user_step(
                    row_ord, text, scope.redact, strip_prefixes=scope.strip_prefixes
                )
                if step is not None:
                    steps.append(step)
                    user_turns += 1
                    ordinal = row_ord + 1
            elif kind == "PREVIEW":
                steps.append(assistant_step(row_ord, text, scope.redact))
                ordinal = row_ord + 1
            elif kind == "STATUS":
                stop_anomalies += 1
                steps.append(assistant_stop_step(row_ord, f"stop={text.lower()}"))
                ordinal = row_ord + 1
    elif status.strip().upper() in _ABNORMAL_AGY_STATUSES:
        stop_anomalies += 1
        steps.append(assistant_stop_step(ordinal, f"stop={status.strip().lower()}"))

    meta = {
        "raw_lines": max(ordinal, len(steps)),
        "user_turns": user_turns,
        "tool_errors": 0,
        "hook_errors": 0,
        "parent_session": None,
        "models": set(),
        "providers": set(),
        "model_turns": [],
        "stop_anomalies": stop_anomalies,
        "brief_excerpt": first_user_brief(steps, max_chars=scope.brief_chars),
    }
    return meta, steps


def _sqlite_summary_rows(
    title: str,
    preview: str,
    status: str,
) -> list[tuple[int, str, str]]:
    """Build sequential (ordinal, kind, text) rows for SQLite summary fallback."""
    rows: list[tuple[int, str, str]] = []
    title_text = (title or "").strip()
    preview_text = (preview or "").strip()
    status_text = (status or "").strip()
    if title_text:
        rows.append((len(rows), "TITLE", title_text))
    if preview_text and preview_text != title_text:
        rows.append((len(rows), "PREVIEW", preview_text))
    if status_text and status_text.upper() in _ABNORMAL_AGY_STATUSES:
        rows.append((len(rows), "STATUS", status_text))
    return rows


def read_agy_evidence(
    db_path: Path, conversation_id: str, start: int, end: int
) -> Iterator[tuple[int, str, str]]:
    """Read SQLite-backed AGY evidence rows for ``hoa history show``."""
    with ExitStack() as stack:
        db, _ = _open_agy_db(stack, db_path)
        yielded = False
        fts_ordinal = 0
        if _has_table(db, "conversations_fts"):
            for chunk_idx, first_step, user_body, agent_body in db.execute(
                "SELECT chunk_index, chunk_first_step, user_body, agent_body "
                "FROM conversations_fts WHERE conversation_id = ? ORDER BY chunk_index ASC",
                (conversation_id,),
            ):
                ordinal = (
                    int(first_step)
                    if isinstance(first_step, int) and first_step >= 0
                    else max(0, int(chunk_idx or 0))
                )
                user_text = str(user_body or "").strip()
                agent_text = str(agent_body or "").strip()
                if user_text:
                    fts_ordinal += 1
                    if start <= ordinal <= end:
                        yielded = True
                        yield ordinal, "USER_BODY", user_text
                if agent_text:
                    fts_ordinal += 1
                    if start <= ordinal <= end:
                        yielded = True
                        yield ordinal, "AGENT_BODY", agent_text
        if _has_table(db, "conversation_summaries"):
            projection = _summary_projection(db, ("title", "preview", "status"))
            row = db.execute(
                f"SELECT {projection} FROM conversation_summaries WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row:
                title, preview, status = (str(col or "") for col in row)
                if fts_ordinal > 0:
                    status_text = status.strip()
                    if (
                        status_text
                        and status_text.upper() in _ABNORMAL_AGY_STATUSES
                        and start <= fts_ordinal <= end
                    ):
                        yield fts_ordinal, "STATUS", status_text
                elif not yielded:
                    for ordinal, kind, value in _sqlite_summary_rows(
                        title, preview, status
                    ):
                        if start <= ordinal <= end:
                            yield ordinal, kind, value


def extract_agy_root(root: Path, scope: Scope, emit: EmitSession) -> dict:
    """Extract Antigravity / Orca conversations from ``root``."""
    coverage: dict[str, object] = {
        "root": str(root),
        "status": "available",
        "stores": 0,
        "included_conversations": 0,
        "skipped_conversations": 0,
        "jsonl_backed": 0,
        "sqlite_backed": 0,
    }
    if not root.is_dir():
        coverage["status"] = "not-found"
        return coverage

    stores = _discover_agy_stores(root)
    coverage["stores"] = len(stores)
    effective_db_since = scope.db_since if scope.db_since is not None else scope.since
    since_ts = (
        effective_db_since.timestamp() if effective_db_since is not None else None
    )

    for store in stores:
        seen_conv_ids: set[str] = set()
        db_path = store / "conversation_summaries.db"
        if db_path.is_file():
            with ExitStack() as stack:
                db, used_immutable = _open_agy_db(stack, db_path)
                if used_immutable:
                    coverage["immutable_fallback"] = True
                    if scope.cursor is not None:
                        scope.cursor.hold_watermark = True
                parents: dict[str, str] = {}
                if _has_table(db, "conversation_parents"):
                    for cid, pid in db.execute(
                        "SELECT conversation_id, parent_id FROM conversation_parents"
                    ):
                        if cid and pid:
                            parents[str(cid)] = str(pid)
                if _has_table(db, "conversation_summaries"):
                    projection = _summary_projection(
                        db,
                        (
                            "conversation_id",
                            "title",
                            "preview",
                            "last_modified_time",
                            "workspace_uris",
                            "status",
                            "project_id",
                            "parent_conversation_id",
                            "nesting_depth",
                        ),
                    )
                    rows = db.execute(
                        f"SELECT {projection} FROM conversation_summaries ORDER BY conversation_id"
                    ).fetchall()
                    for (
                        conv_id,
                        title,
                        preview,
                        last_modified,
                        workspace_uris,
                        status,
                        project_id,
                        parent_conv_id,
                        nesting_depth,
                    ) in rows:
                        cid = str(conv_id or "").strip()
                        if not cid:
                            continue
                        seen_conv_ids.add(cid)
                        project = _agy_project(
                            str(workspace_uris or ""),
                            str(project_id or ""),
                            store.name,
                            scope,
                        )
                        if project is None:
                            coverage["skipped_conversations"] = (
                                int(coverage["skipped_conversations"]) + 1
                            )
                            continue
                        parent_id = str(parent_conv_id or "").strip() or parents.get(
                            cid
                        )
                        is_subagent = bool(parent_id) or (
                            isinstance(nesting_depth, int) and nesting_depth > 0
                        )

                        transcript = (
                            store
                            / "brain"
                            / cid
                            / ".system_generated"
                            / "logs"
                            / "transcript.jsonl"
                        )
                        if transcript.is_file():
                            parsed = parse_with_cursor(
                                transcript,
                                scope,
                                parse_agy_transcript_steps,
                                check_min_lines=False,
                                check_mtime=True,
                            )
                            if parsed is None:
                                coverage["skipped_conversations"] = (
                                    int(coverage["skipped_conversations"]) + 1
                                )
                                continue
                            meta, steps = parsed
                            meta["parent_session"] = parent_id
                            meta["is_subagent"] = is_subagent
                            emitted = emit(
                                f"agy:{project}:{cid}",
                                "agy",
                                project,
                                str(transcript),
                                meta,
                                steps,
                            )
                            if emitted is False:
                                coverage["skipped_conversations"] = (
                                    int(coverage["skipped_conversations"]) + 1
                                )
                            else:
                                coverage["included_conversations"] = (
                                    int(coverage["included_conversations"]) + 1
                                )
                                coverage["jsonl_backed"] = (
                                    int(coverage["jsonl_backed"]) + 1
                                )
                        else:
                            row_ts = _parse_timestamp(last_modified)
                            if (
                                since_ts is not None
                                and row_ts is not None
                                and row_ts < since_ts
                            ):
                                coverage["skipped_conversations"] = (
                                    int(coverage["skipped_conversations"]) + 1
                                )
                                continue
                            meta, steps = _sqlite_conversation_steps(
                                db,
                                cid,
                                str(title or ""),
                                str(preview or ""),
                                str(status or ""),
                                scope,
                            )
                            if not steps:
                                coverage["skipped_conversations"] = (
                                    int(coverage["skipped_conversations"]) + 1
                                )
                                continue
                            meta["parent_session"] = parent_id
                            meta["is_subagent"] = is_subagent
                            emitted = emit(
                                f"agy:{project}:{cid}",
                                "agy",
                                project,
                                f"{db_path}#conversation={cid}",
                                meta,
                                steps,
                            )
                            if emitted is False:
                                coverage["skipped_conversations"] = (
                                    int(coverage["skipped_conversations"]) + 1
                                )
                            else:
                                coverage["included_conversations"] = (
                                    int(coverage["included_conversations"]) + 1
                                )
                                coverage["sqlite_backed"] = (
                                    int(coverage["sqlite_backed"]) + 1
                                )

        # Also pick up standalone brain/<conv_id>/.system_generated/logs/transcript.jsonl not in SQLite.
        brain_dir = store / "brain"
        if brain_dir.is_dir():
            for transcript in sorted(
                brain_dir.glob("*/.system_generated/logs/transcript.jsonl")
            ):
                if not transcript.is_file():
                    continue
                cid = transcript.parents[2].name
                if cid in seen_conv_ids:
                    continue
                project = _agy_project("", "", store.name, scope)
                if project is None:
                    coverage["skipped_conversations"] = (
                        int(coverage["skipped_conversations"]) + 1
                    )
                    continue
                parsed = parse_with_cursor(
                    transcript,
                    scope,
                    parse_agy_transcript_steps,
                    check_min_lines=True,
                )
                if parsed is None:
                    coverage["skipped_conversations"] = (
                        int(coverage["skipped_conversations"]) + 1
                    )
                    continue
                meta, steps = parsed
                emitted = emit(
                    f"agy:{project}:{cid}",
                    "agy",
                    project,
                    str(transcript),
                    meta,
                    steps,
                )
                if emitted is False:
                    coverage["skipped_conversations"] = (
                        int(coverage["skipped_conversations"]) + 1
                    )
                else:
                    coverage["included_conversations"] = (
                        int(coverage["included_conversations"]) + 1
                    )
                    coverage["jsonl_backed"] = int(coverage["jsonl_backed"]) + 1

    return coverage
