"""Build redacted session trajectories and retrieve the original evidence behind them."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime
from itertools import groupby, islice
from pathlib import Path

from ..io import iter_jsonl, write_json, write_jsonl
from .agy import _ABNORMAL_AGY_STATUSES, extract_agy_root, read_agy_evidence
from .claude import extract_claude_memories, extract_claude_root
from .codex import extract_codex_memories, extract_codex_root, read_codex_evidence
from .cursor import CursorState, load_cursor
from .omp import (
    empty_omp_eval_counts,
    extract_omp_root,
    extract_pi_root,
    finalize_omp_eval_telemetry,
)
from .redact import (
    EXIT_ERR_RE,
    RegexPatterns,
    _summarize_tool,
    _text_blocks,
    redact_text,
    strip_omp_reminders,
)
from .sources import Scope, commit_cursor_update, compile_patterns, first_user_brief
from .steps import (
    ABNORMAL_STOP_REASONS,
    DEFAULT_BRIEF_CHARS,
    DEFAULT_LONG_READ_STREAK,
    build_brief_excerpt,
)

DEFAULT_MAX_SPAN_CHARS = 4600
DEFAULT_READABLE_SKIP_PREFIXES: tuple[str, ...] = ("<system-",)


def _annotate_silent_failure_pivots(
    steps: list[dict],
    *,
    long_read_streak: int = DEFAULT_LONG_READ_STREAK,
    pre_window_read_streak: int = 0,
) -> list[dict]:
    """Mark silent-failure pivots (settlement turn & long read-only streaks) on a shallow copy."""
    annotated = [dict(step) for step in steps]
    # 1. Mark the final non-anomalous substantive assistant turn as a settlement pivot
    # only when it is the final step at the session's tail (not followed by tool calls,
    # user turns, errors, or abnormal stops).
    for step in reversed(annotated):
        kind = step.get("kind")
        if kind == "assistant":
            if not step.get("pivot") and not step.get("pending_tool"):
                step["pivot"] = True
                step["kind"] = "settlement"
                step["pivot_kind"] = "settlement"
        break

    # 2. Mark long consecutive read-only tool streaks (zero edits/writes/errors/user turns in between;
    # brief assistant narration between read-only tool calls does not reset the read-only count).
    if long_read_streak > 0:
        read_indices: list[int] = []
        span_indices: list[int] = []
        streak_id = 0
        carry = max(0, pre_window_read_streak)

        def flush_streak() -> None:
            nonlocal streak_id, carry
            total_reads = carry + len(read_indices)
            if read_indices and total_reads >= long_read_streak:
                streak_id += 1
                first_read, last_read = read_indices[0], read_indices[-1]
                for idx in span_indices:
                    if first_read <= idx <= last_read:
                        annotated[idx]["long_read_streak_id"] = streak_id
                        annotated[idx]["long_read_count"] = total_reads
            read_indices.clear()
            span_indices.clear()
            carry = 0

        for idx, step in enumerate(annotated):
            kind = step.get("kind")
            if kind in ("tool_ok", "tool_special") and step.get("read_only"):
                read_indices.append(idx)
                span_indices.append(idx)
            elif (
                kind == "assistant"
                and not step.get("pivot")
                and (read_indices or carry)
            ):
                span_indices.append(idx)
            else:
                flush_streak()
        flush_streak()
    return annotated


def _compress_clean_streaks(
    steps: list[dict], *, long_read_streak: int = DEFAULT_LONG_READ_STREAK
) -> list[dict]:
    compressed = []

    def _group_key(step: dict) -> tuple[int, bool]:
        sid = int(step.get("long_read_streak_id") or 0)
        return (sid, False) if sid else (0, bool(step.get("compact_ok")))

    for (long_read_id, clean), group in groupby(steps, key=_group_key):
        streak = list(group)
        if long_read_id:
            start, end = streak[0]["line"], streak[-1]["line"]
            read_count = int(streak[0].get("long_read_count") or len(streak))
            # Preserve high-signal tool_special evidence inside the streak chronologically
            # ahead of the folded streak summary so l_start/l_end remain monotonic.
            for item in streak:
                if item.get("kind") == "tool_special":
                    compressed.append(item)
            compressed.append(
                {
                    "line": start,
                    "line_end": end,
                    "pivot": True,
                    "kind": "long_read_streak",
                    "pivot_kind": "long_read_streak",
                    "text": (
                        f"[L{start}-L{end} LONG_READ_STREAK: {read_count} consecutive read-only tool calls "
                        f"(threshold={long_read_streak})]"
                    ),
                }
            )
            continue
        if not clean:
            compressed.extend(streak)
            continue
        if len(streak) <= 2:
            compressed.extend(streak)
        else:
            start, end = streak[0]["line"], streak[-1]["line"]
            compressed.append(
                {
                    "line": start,
                    "line_end": end,
                    "pivot": False,
                    "kind": "clean_fold",
                    "text": f"[L{start}-L{end}: {len(streak)} clean tool calls]",
                }
            )
    return compressed


def build_skeleton_and_spans(
    session_id: str,
    runtime: str,
    project: str,
    locator_path: str,
    meta: dict,
    steps: list[dict],
    *,
    max_span_chars: int = DEFAULT_MAX_SPAN_CHARS,
    extra_redact: RegexPatterns | None = None,
    attach_brief: bool = False,
    brief_chars: int = DEFAULT_BRIEF_CHARS,
    long_read_streak: int = DEFAULT_LONG_READ_STREAK,
) -> tuple[dict, list[dict]]:
    models = sorted(
        {redact_text(str(m), extra_redact) for m in (meta.get("models") or ()) if m}
    )
    providers = sorted(
        {redact_text(str(p), extra_redact) for p in (meta.get("providers") or ()) if p}
    )
    stop_anomalies = int(meta.get("stop_anomalies") or 0)
    raw_parent = meta.get("parent_session")
    parent_session = redact_text(str(raw_parent), extra_redact) if raw_parent else None
    raw_brief = str(meta.get("brief_excerpt") or "").strip()
    if not raw_brief and brief_chars > 0:
        raw_brief = first_user_brief(steps, max_chars=brief_chars)
    brief_excerpt = (
        build_brief_excerpt(raw_brief, max_chars=brief_chars)
        if brief_chars > 0 and raw_brief
        else ""
    )
    annotated = _annotate_silent_failure_pivots(
        steps,
        long_read_streak=long_read_streak,
        pre_window_read_streak=int(meta.get("pre_window_read_streak") or 0),
    )
    compressed = _compress_clean_streaks(annotated, long_read_streak=long_read_streak)
    skeleton_steps = compressed
    if len(compressed) > 50:
        keep = {0, len(compressed) - 1}
        for i, step in enumerate(compressed):
            if step.get("pivot"):
                keep.update(range(max(0, i - 1), min(len(compressed), i + 2)))
        skeleton_steps = [compressed[i] for i in sorted(keep)]
        if len(skeleton_steps) > 85:
            omitted = len(skeleton_steps) - 75
            skeleton_steps = (
                skeleton_steps[:42]
                + [{"text": f"... [{omitted} middle steps omitted in L0 skeleton] ..."}]
                + skeleton_steps[-33:]
            )

    header = (
        f"SESSION {session_id} | runtime={runtime} | project={project} | "
        f"raw_lines={meta['raw_lines']} | user_turns={meta['user_turns']} | "
        f"tool_errors={meta['tool_errors']} | hook_errors={meta['hook_errors']} | "
        f"models={','.join(models) or '-'} | providers={','.join(providers) or '-'} | "
        f"stop_anomalies={stop_anomalies}"
    )
    session_meta = {
        "parent_session": parent_session,
        "is_subagent": bool(meta.get("is_subagent")),
        "models": models,
        "providers": providers,
        "stop_anomalies": stop_anomalies,
    }
    if thinking_levels := sorted(
        {str(level) for level in (meta.get("thinking_levels") or ()) if level}
    ):
        session_meta["thinking_levels"] = thinking_levels
    location = {"runtime": runtime, "project": project, "path": locator_path}
    skeleton = {
        "id": session_id,
        **location,
        "raw_lines": meta["raw_lines"],
        "user_turns": meta["user_turns"],
        "tool_errors": meta["tool_errors"],
        "hook_errors": meta["hook_errors"],
        **session_meta,
    }
    if brief_excerpt:
        skeleton["brief_excerpt"] = brief_excerpt
    if runtime == "omp" and isinstance(
        omp_eval := meta.get("omp_eval_telemetry"), dict
    ):
        skeleton["omp_eval_telemetry"] = omp_eval
    skeleton["text"] = (
        header + "\n" + "\n".join(step["text"] for step in skeleton_steps)
    )

    brief_block = (
        f"[TASK_BRIEF]\n{brief_excerpt}\n[/TASK_BRIEF]\n"
        if attach_brief and brief_excerpt
        else ""
    )

    def make_span(chunk: list[dict]) -> dict:
        start = min(step["line"] for step in chunk)
        end = max(step.get("line_end", step["line"]) for step in chunk)
        span_id = f"{session_id}@L{start}-{end}"
        pivot_kinds = sorted(
            {str(step["pivot_kind"]) for step in chunk if step.get("pivot_kind")}
        )
        body = "\n".join(step["text"] for step in chunk)
        return {
            "id": span_id,
            "session_id": session_id,
            **location,
            **session_meta,
            "l_start": start,
            "l_end": end,
            "has_pivot": any(bool(step.get("pivot")) for step in chunk),
            **({"pivot_kinds": pivot_kinds} if pivot_kinds else {}),
            "text": f"SPAN {span_id}\n{brief_block}{body}",
        }

    spans = []
    chunk = []
    chunk_len = 0
    body_budget = max(400, max_span_chars - len(brief_block))
    for step in compressed:
        step_len = len(step["text"]) + 1
        if len(chunk) >= 5 and chunk_len + step_len > body_budget:
            spans.append(make_span(chunk))
            chunk = chunk[-2:]
            chunk_len = sum(len(item["text"]) + 1 for item in chunk)
        chunk.append(step)
        chunk_len += step_len
    if chunk:
        span = make_span(chunk)
        if not spans or spans[-1]["id"] != span["id"]:
            spans.append(span)
    return skeleton, spans


def extract_all(
    out_dir: Path,
    *,
    claude_roots: Iterable[Path] = (),
    omp_roots: Iterable[Path] = (),
    pi_roots: Iterable[Path] = (),
    codex_roots: Iterable[Path] = (),
    agy_roots: Iterable[Path] = (),
    include_codex_subagents: bool = False,
    include_memories: bool = False,
    dedup_spans: bool = True,
    min_lines: int = 2,
    cursor_file: Path | None = None,
    allow_regex: str | None = None,
    deny_regex: str | None = None,
    model_regex: str | Iterable[str] | None = None,
    provider_regex: str | Iterable[str] | None = None,
    redact_regexes: Iterable[str] = (),
    extra_high_signal: Iterable[str] = (),
    strip_prefix_regexes: Iterable[str] = (),
    attach_brief: bool = False,
    brief_chars: int = DEFAULT_BRIEF_CHARS,
    long_read_streak: int = DEFAULT_LONG_READ_STREAK,
    since: datetime | None = None,
    max_span_chars: int = DEFAULT_MAX_SPAN_CHARS,
    omp_eval_telemetry: bool = False,
) -> dict:
    if brief_chars < 0:
        raise ValueError(f"--brief-chars must be >= 0, got {brief_chars}")
    if long_read_streak < 0:
        raise ValueError(f"--long-read-streak must be >= 0, got {long_read_streak}")
    run_started = datetime.now().astimezone().replace(microsecond=0)
    if cursor_file is not None:
        if since is not None and cursor_file.suffix.lower() != ".json":
            # Preserve backward compat: --since still overrides a corrupt legacy plain-timestamp
            # cursor, while reading a valid prior watermark so immutable=1 fallback never advances it.
            try:
                cursor_state = load_cursor(cursor_file)
            except ValueError:
                cursor_state = CursorState(path=cursor_file, is_json=False)
        else:
            cursor_state = load_cursor(cursor_file)
    else:
        cursor_state = None
    effective_since = since
    if (
        effective_since is None
        and cursor_state is not None
        and not cursor_state.is_json
    ):
        effective_since = cursor_state.last_run_at
    codex_db_since = (
        since
        if since is not None
        else (cursor_state.last_run_at if cursor_state is not None else None)
    )
    if cursor_state is not None and since is not None:
        cursor_state.held_watermark_floor = since
    try:
        scope = Scope(
            allow=re.compile(allow_regex) if allow_regex else None,
            deny=re.compile(deny_regex) if deny_regex else None,
            models=compile_patterns(model_regex),
            providers=compile_patterns(provider_regex),
            since=effective_since,
            db_since=codex_db_since,
            redact=tuple(re.compile(pattern) for pattern in redact_regexes),
            extra_high_signal=tuple(
                re.compile(pattern) for pattern in extra_high_signal
            ),
            strip_prefixes=tuple(
                re.compile(pattern) for pattern in strip_prefix_regexes if pattern
            ),
            brief_chars=brief_chars,
            min_lines=min_lines,
            cursor=cursor_state,
        )
    except re.PatternError as exc:
        raise ValueError(f"invalid history regex: {exc}") from exc
    out_dir.mkdir(parents=True, exist_ok=True)
    seen_skeletons: set[str] = set()
    seen_span_ids: set[str] = set()
    seen_span_hashes: dict[str, str] = {}
    skeleton_count = span_count = pivot_span_count = deduped_span_count = (
        filtered_session_count
    ) = 0
    omp_eval_totals = empty_omp_eval_counts() if omp_eval_telemetry else None
    omp_eval_sessions = 0

    with (
        (out_dir / "skeletons.jsonl").open(
            "w", encoding="utf-8", newline="\n"
        ) as skel_out,
        (out_dir / "spans.jsonl").open("w", encoding="utf-8", newline="\n") as span_out,
    ):

        def emit(
            session_id: str,
            runtime: str,
            project: str,
            path: str,
            meta: dict,
            steps: list[dict],
        ) -> bool:
            nonlocal \
                skeleton_count, \
                span_count, \
                pivot_span_count, \
                deduped_span_count, \
                filtered_session_count, \
                omp_eval_sessions
            if not scope.agent_matches(meta):
                filtered_session_count += 1
                return False
            commit_cursor_update(meta)
            skeleton, chunks = build_skeleton_and_spans(
                session_id,
                runtime,
                project,
                path,
                meta,
                steps,
                max_span_chars=max_span_chars,
                extra_redact=scope.redact,
                attach_brief=attach_brief,
                brief_chars=brief_chars,
                long_read_streak=long_read_streak,
            )
            if session_id not in seen_skeletons:
                seen_skeletons.add(session_id)
                skel_out.write(json.dumps(skeleton, ensure_ascii=False) + "\n")
                skeleton_count += 1
                if (
                    omp_eval_totals is not None
                    and runtime == "omp"
                    and isinstance(omp_eval := meta.get("omp_eval_telemetry"), dict)
                ):
                    omp_eval_sessions += 1
                    for key in omp_eval_totals:
                        omp_eval_totals[key] += int(omp_eval.get(key, 0))
            is_branched = bool(meta.get("parent_session"))
            for chunk in chunks:
                if chunk["id"] in seen_span_ids:
                    continue
                if dedup_spans and (is_branched or runtime in ("omp", "pi")):
                    body = (
                        chunk["text"].split("\n", 1)[1]
                        if "\n" in chunk["text"]
                        else chunk["text"]
                    )
                    if (
                        body.startswith("[TASK_BRIEF]\n")
                        and "\n[/TASK_BRIEF]\n" in body
                    ):
                        body = body.split("\n[/TASK_BRIEF]\n", 1)[1]
                    key = hashlib.sha256(
                        f"{runtime}|{project}|{body}".encode("utf-8")
                    ).hexdigest()
                    if key in seen_span_hashes:
                        deduped_span_count += 1
                        continue
                    seen_span_hashes[key] = chunk["id"]
                seen_span_ids.add(chunk["id"])
                span_out.write(json.dumps(chunk, ensure_ascii=False) + "\n")
                span_count += 1
                if chunk["has_pivot"]:
                    pivot_span_count += 1
            skel_out.flush()
            span_out.flush()
            return True

        coverage: dict[str, list[dict]] = {
            "claude": [
                extract_claude_root(root.expanduser(), scope, emit)
                for root in claude_roots
            ],
            "omp": [
                extract_omp_root(
                    root.expanduser(),
                    scope,
                    emit,
                    omp_eval_telemetry=omp_eval_telemetry,
                )
                for root in omp_roots
            ],
            "pi": [
                extract_pi_root(root.expanduser(), scope, emit) for root in pi_roots
            ],
            "codex": [],
            "agy": [],
        }
        memories: list[dict] = []
        if include_memories:
            mem_cov = []
            for root in claude_roots:
                cov, found = extract_claude_memories(root.expanduser(), scope)
                mem_cov.append(cov)
                memories.extend(found)
            coverage["claude_memories"] = mem_cov
            codex_mem_cov = []
            for root in codex_roots:
                try:
                    cov, found = extract_codex_memories(root.expanduser(), scope)
                except sqlite3.Error as exc:
                    raise ValueError(f"codex memories: {root}: {exc}") from exc
                codex_mem_cov.append(cov)
                memories.extend(found)
            if codex_mem_cov:
                coverage["codex_memories"] = codex_mem_cov
        for root in codex_roots:
            root = root.expanduser()
            try:
                report = extract_codex_root(
                    root, scope, emit, include_subagents=include_codex_subagents
                )
            except sqlite3.Error as exc:
                raise ValueError(f"codex: {root}: {exc}") from exc
            coverage["codex"].append(report)
        for root in agy_roots:
            root = root.expanduser()
            try:
                report = extract_agy_root(root, scope, emit)
            except sqlite3.Error as exc:
                raise ValueError(f"agy: {root}: {exc}") from exc
            coverage["agy"].append(report)

    if include_memories:
        write_jsonl(out_dir / "memories.jsonl", memories)
    cursor_watermark: datetime | None = None
    if cursor_state is not None:
        cursor_watermark = cursor_state.save(run_started)
    summary = {
        "since": effective_since.isoformat() if effective_since else None,
        "cursor_written": cursor_watermark.isoformat()
        if cursor_watermark is not None
        else None,
        **(
            {"cursor_watermark_held": True}
            if cursor_state is not None and cursor_state.hold_watermark
            else {}
        ),
        **(
            {
                "cursor_version": 2,
                "cursor_last_run_at": codex_db_since.isoformat()
                if codex_db_since
                else None,
            }
            if cursor_state is not None and cursor_state.is_json
            else {}
        ),
        "skeleton_count": skeleton_count,
        "span_count": span_count,
        "pivot_span_count": pivot_span_count,
        "deduped_span_count": deduped_span_count,
        "filtered_session_count": filtered_session_count,
        "memory_count": len(memories),
        **(
            {
                "omp_eval_telemetry": {
                    "omp_sessions": omp_eval_sessions,
                    **finalize_omp_eval_telemetry(omp_eval_totals),
                }
            }
            if omp_eval_totals is not None and omp_eval_sessions > 0
            else {}
        ),
        "coverage": coverage,
    }
    write_json(out_dir / "extract-manifest.json", summary)
    return summary


class SpanNotFound(Exception):
    """The requested ID is not in the supplied spans file."""


def _format_readable_record(
    line: int,
    raw: str,
    *,
    skip_prefixes: Sequence[str] = DEFAULT_READABLE_SKIP_PREFIXES,
) -> list[str]:
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        text = raw.strip()
        return [f"L{line}\t{text}"] if text else []
    if not isinstance(obj, dict):
        return []
    rtype = obj.get("type")
    lines: list[str] = []
    if rtype == "message" and isinstance(msg := obj.get("message"), dict):
        role = msg.get("role")
        content = msg.get("content")
        if role in ("user", "assistant"):
            text = _text_blocks(content)
            if role == "user":
                text = strip_omp_reminders(text).strip()
            if text and not any(text.startswith(prefix) for prefix in skip_prefixes):
                lines.append(f"L{line}\t[{role.upper()}] {text}")
            if role == "assistant":
                stop_reason = str(
                    msg.get("stopReason") or msg.get("stop_reason") or ""
                ).strip()
                err_msg = str(msg.get("errorMessage") or "").strip()
                if err_msg or stop_reason.casefold() in ABNORMAL_STOP_REASONS:
                    detail = f" ({err_msg})" if err_msg else ""
                    lines.append(
                        f"L{line}\t[ASST_STOP stop={stop_reason or 'error'}]{detail}"
                    )
        elif role == "toolResult" and msg.get("isError"):
            text = _text_blocks(content).strip()
            if text:
                lines.append(
                    f"L{line}\t[TOOL_ERR {msg.get('toolName', 'tool')}] {text}"
                )
    elif rtype in ("user", "assistant"):
        msg = obj.get("message") or {}
        content = msg.get("content") if isinstance(msg, dict) else obj.get("content")
        if isinstance(content, str) and content.strip():
            lines.append(f"L{line}\t[{rtype.upper()}] {content.strip()}")
        elif isinstance(content, list):
            for block in (b for b in content if isinstance(b, dict)):
                btype = block.get("type")
                if btype == "text" and (text := str(block.get("text", "")).strip()):
                    lines.append(f"L{line}\t[{rtype.upper()}] {text}")
                elif btype == "tool_result" and block.get("is_error"):
                    text = _text_blocks(block.get("content")).strip()
                    if text:
                        lines.append(f"L{line}\t[TOOL_ERR] {text}")
        if rtype == "assistant":
            stop_reason = (
                str(msg.get("stop_reason") or msg.get("stopReason") or "").strip()
                if isinstance(msg, dict)
                else ""
            )
            raw_err = obj.get("error")
            err_msg = (
                raw_err
                if isinstance(raw_err, str)
                else str(raw_err.get("message") or raw_err.get("type") or "")
                if isinstance(raw_err, dict)
                else str(msg.get("errorMessage") or "")
                if isinstance(msg, dict)
                else ""
            ).strip()
            if err_msg or stop_reason.casefold() in ABNORMAL_STOP_REASONS:
                detail = f" ({err_msg})" if err_msg else ""
                lines.append(
                    f"L{line}\t[ASST_STOP stop={stop_reason or 'error'}]{detail}"
                )
    elif rtype == "event_msg" and isinstance(pl := obj.get("payload"), dict):
        ptype = pl.get("type")
        if ptype == "turn_aborted":
            reason = str(pl.get("reason") or "").strip()
            detail = f" ({reason})" if reason else ""
            lines.append(f"L{line}\t[ASST_STOP stop=aborted]{detail}")
        elif ptype == "error":
            msg_text = str(pl.get("message") or "").strip()
            if msg_text:
                lines.append(f"L{line}\t[ASST_STOP stop=error] ({msg_text})")
    elif rtype == "system":
        errors = obj.get("hookErrors") or []
        if errors:
            lines.append(f"L{line}\t[HOOK_ERROR] {'; '.join(str(e) for e in errors)}")
        elif obj.get("level") in ("error", "warning") or obj.get("subtype") in (
            "api_error",
            "turn_aborted",
        ):
            text = str(obj.get("content") or obj.get("error") or "").strip()
            if text:
                lines.append(f"L{line}\t[SYS:{obj.get('subtype')}] {text}")
    else:
        agy_type = str(rtype or "").upper()
        agy_status = str(obj.get("status") or "").upper()
        if agy_type == "USER_INPUT":
            text = strip_omp_reminders(str(obj.get("content") or "")).strip()
            if text and not any(text.startswith(prefix) for prefix in skip_prefixes):
                lines.append(f"L{line}\t[USER] {text}")
        elif agy_type == "PLANNER_RESPONSE":
            text = str(
                obj.get("content") or obj.get("response") or obj.get("text") or ""
            ).strip()
            if text:
                lines.append(f"L{line}\t[ASSISTANT] {text}")
            tool_calls = obj.get("tool_calls") or []
            if isinstance(tool_calls, list):
                for call in tool_calls:
                    if isinstance(call, dict):
                        cname = str(call.get("name") or "tool")
                        cargs = call.get("args") or call.get("arguments") or {}
                        lines.append(
                            f"L{line}\t[TOOL_CALL] {_summarize_tool(cname, cargs)}"
                        )
            err_msg = str(obj.get("error") or obj.get("error_message") or "").strip()
            if err_msg or agy_status in _ABNORMAL_AGY_STATUSES:
                mapped = (
                    "aborted"
                    if agy_status in ("ABORTED", "CANCELLED", "CANCELED")
                    else "error"
                )
                if agy_status in ("FAILED", "CANCELLED", "CANCELED"):
                    detail_text = (
                        f"{agy_status.lower()}: {err_msg}"
                        if err_msg
                        else agy_status.lower()
                    )
                else:
                    detail_text = err_msg
                detail = f" ({detail_text})" if detail_text else ""
                lines.append(f"L{line}\t[ASST_STOP stop={mapped}]{detail}")
        elif agy_type == "GENERIC":
            exit_code = obj.get("exit_code")
            content = str(obj.get("content") or "").strip()
            tname = str(obj.get("tool_name") or obj.get("name") or "").strip()
            is_err = (
                exit_code not in (0, None)
                or agy_status in _ABNORMAL_AGY_STATUSES
                or bool(EXIT_ERR_RE.search(content))
            )
            if is_err:
                label = f"[TOOL_ERR {tname}]" if tname else "[TOOL_ERR]"
                parts = []
                if exit_code not in (0, None):
                    parts.append(f"exit={exit_code}")
                elif agy_status in _ABNORMAL_AGY_STATUSES:
                    parts.append(f"status={agy_status.lower()}")
                if content:
                    parts.append(content)
                if parts:
                    lines.append(f"L{line}\t{label} {' '.join(parts)}")
            elif content:
                label = f"[TOOL {tname}]" if tname else "[TOOL]"
                lines.append(f"L{line}\t{label} {content}")
        elif agy_type in ("SYSTEM_MESSAGE", "ERROR"):
            text = str(
                obj.get("content") or obj.get("error") or obj.get("error_message") or ""
            ).strip()
            if agy_type == "ERROR" or agy_status in _ABNORMAL_AGY_STATUSES:
                detail = text or agy_status.lower()
                if detail:
                    lines.append(f"L{line}\t[SYS:{agy_type.lower()}] {detail}")
    return lines


def show_evidence(
    spans_path: Path,
    span_ids: Sequence[str],
    *,
    context: int = 0,
    max_line_chars: int = 2000,
    output_format: str = "raw",
) -> Iterator[str]:
    if output_format not in ("raw", "readable"):
        raise ValueError(
            f"unsupported show format {output_format!r}; expected 'raw' or 'readable'"
        )
    wanted = set(span_ids)
    spans = {
        span["id"]: span for span in iter_jsonl(spans_path) if span["id"] in wanted
    }

    def clip(text: str) -> str:
        extra = len(text) - max_line_chars
        return text if extra <= 0 else f"{text[:max_line_chars]} ... [+{extra} chars]"

    for span_id in span_ids:
        span = spans.get(span_id)
        if span is None:
            raise SpanNotFound(f"span id not found in {spans_path}: {span_id}")
        locator = span["path"]
        if "#thread=" in locator:
            db_path, _, thread_id = locator.partition("#thread=")
            start = max(0, span["l_start"] - context)
            end = span["l_end"] + context
            yield f"== {span_id} | {locator} | ordinal{start}-{end}"
            try:
                for ordinal, kind, item in read_codex_evidence(
                    Path(db_path), thread_id, start, end
                ):
                    yield clip(f"{ordinal}\t{kind}\t{item}")
            except sqlite3.Error as exc:
                raise ValueError(f"codex: {db_path}: {exc}") from exc
        elif "#conversation=" in locator:
            db_path, _, conv_id = locator.partition("#conversation=")
            start = max(0, span["l_start"] - context)
            end = span["l_end"] + context
            yield f"== {span_id} | {locator} | ordinal{start}-{end}"
            try:
                for ordinal, kind, item in read_agy_evidence(
                    Path(db_path), conv_id, start, end
                ):
                    yield clip(f"{ordinal}\t{kind}\t{item}")
            except sqlite3.Error as exc:
                raise ValueError(f"agy: {db_path}: {exc}") from exc
        else:
            start = max(1, span["l_start"] - context)
            end = span["l_end"] + context
            yield f"== {span_id} | {locator} | L{start}-{end}"
            with Path(locator).open(encoding="utf-8", errors="replace") as stream:
                for line, raw in enumerate(islice(stream, start - 1, end), start=start):
                    if output_format == "readable":
                        for formatted in _format_readable_record(line, raw):
                            yield clip(formatted)
                    else:
                        yield clip(f"L{line}\t{raw.rstrip()}")
