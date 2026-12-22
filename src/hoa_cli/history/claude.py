"""Extract Claude Code sessions and failed workflow subagents."""

from collections.abc import Iterator
from pathlib import Path

from .redact import (
    EXIT_ERR_RE,
    RegexPatterns,
    _summarize_tool,
    _text_blocks,
    redact_text,
)
from .sources import (
    EmitSession,
    Scope,
    json_object,
    numbered_records,
    parse_with_cursor,
    project_dirs,
    project_logs,
)
from .steps import (
    assistant_step,
    assistant_stop_step,
    is_abnormal_stop,
    is_read_only_tool_call,
    prepare_user_text,
    split_model_identity,
    stop_note,
    tool_result_step,
    user_step,
)


def parse_claude_steps(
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
    tool_uses: dict[str, tuple[int, str, bool]] = {}
    steps: list[dict] = []
    raw_lines = user_turns = tool_errors = hook_errors = stop_anomalies = 0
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
        record_type = record.get("type")
        if record_type == "system":
            if not in_window:
                if (
                    record.get("hookErrors")
                    or record.get("level") in ("error", "warning")
                    or record.get("subtype") in ("api_error", "turn_aborted")
                ):
                    pre_window_read_streak = 0
                continue
            errors = record.get("hookErrors") or []
            subtype = record.get("subtype")
            if errors:
                hook_errors += len(errors)
                text = "; ".join(
                    redact_text(str(error), extra_redact)[:360] for error in errors
                )
                steps.append(
                    {
                        "line": line,
                        "pivot": True,
                        "kind": "hook_error",
                        "text": f"[L{line} HOOK_ERROR] {text}",
                    }
                )
            elif record.get("level") in ("error", "warning") or subtype in (
                "api_error",
                "turn_aborted",
            ):
                if subtype in ("api_error", "turn_aborted"):
                    stop_anomalies += 1
                text = redact_text(
                    str(record.get("content") or record.get("error") or ""),
                    extra_redact,
                )[:320]
                steps.append(
                    {
                        "line": line,
                        "pivot": True,
                        "kind": "sys_warn",
                        "text": f"[L{line} SYS:{subtype}] {text}",
                    }
                )
            continue
        if record_type not in ("assistant", "user"):
            continue

        message = record.get("message") or {}
        content = (
            message.get("content")
            if isinstance(message, dict)
            else record.get("content")
        )
        if record_type == "assistant":
            msg_provider, msg_model = split_model_identity(
                str(message.get("provider") or "") if isinstance(message, dict) else "",
                str(message.get("model") or "") if isinstance(message, dict) else "",
            )
            provider = msg_provider or (
                last_provider if not msg_model or msg_model == last_model else ""
            )
            model = msg_model or (
                last_model if not msg_provider or msg_provider == last_provider else ""
            )
            if in_window:
                had_in_window_assistant = True
                if provider:
                    providers.add(provider)
                if model:
                    models.add(model)
                if provider or model:
                    model_turns.append((provider or None, model or None))
                stop_reason = (
                    str(message.get("stop_reason") or message.get("stopReason") or "")
                    if isinstance(message, dict)
                    else ""
                )
                raw_error = record.get("error")
                if isinstance(raw_error, str):
                    error = raw_error
                elif isinstance(raw_error, dict):
                    error = str(
                        raw_error.get("message") or raw_error.get("type") or raw_error
                    )
                elif isinstance(message, dict) and isinstance(
                    message.get("errorMessage"), str
                ):
                    error = message["errorMessage"]
                else:
                    error = ""
                note = stop_note(stop_reason, error, extra_redact)
                anomalous = bool(note)
                stop_anomalies += int(anomalous)
            else:
                if provider:
                    last_provider = provider
                if model:
                    last_model = model
                stop_reason = (
                    str(message.get("stop_reason") or message.get("stopReason") or "")
                    if isinstance(message, dict)
                    else ""
                )
                raw_error = record.get("error")
                raw_error_text = (
                    raw_error
                    if isinstance(raw_error, str)
                    else str(raw_error.get("message") or raw_error.get("type") or "")
                    if isinstance(raw_error, dict)
                    else str(message.get("errorMessage") or "")
                    if isinstance(message, dict)
                    else ""
                )
                if is_abnormal_stop(stop_reason, raw_error_text):
                    pre_window_read_streak = 0
                note = ""
                anomalous = False
            stop_reason_low = (
                str(message.get("stop_reason") or message.get("stopReason") or "")
                .strip()
                .casefold()
                if isinstance(message, dict)
                else ""
            )
            saw_tool_use = stop_reason_low in ("tool_use", "tooluse", "tool_calls")
            if isinstance(content, str):
                if in_window:
                    if text := content.strip():
                        steps.append(
                            assistant_step(
                                line,
                                text,
                                extra_redact,
                                pivot=anomalous,
                                note=note,
                                pending_tool=saw_tool_use,
                            )
                        )
                    elif anomalous:
                        steps.append(assistant_stop_step(line, note))
                continue
            if not isinstance(content, list):
                if in_window and anomalous:
                    steps.append(assistant_stop_step(line, note))
                continue
            text_emitted = False
            emitted_indices: list[int] = []
            for block in (block for block in content if isinstance(block, dict)):
                kind = block.get("type")
                if kind == "tool_use" and (tool_id := block.get("id")):
                    saw_tool_use = True
                    name = str(block.get("name", "tool"))
                    raw_input = block.get("input") or {}
                    tool_uses[str(tool_id)] = (
                        line,
                        _summarize_tool(name, raw_input),
                        is_read_only_tool_call(name, raw_input),
                    )
                elif (
                    in_window
                    and kind == "text"
                    and (text := str(block.get("text", "")).strip())
                ):
                    emitted_indices.append(len(steps))
                    steps.append(
                        assistant_step(
                            line, text, extra_redact, pivot=anomalous, note=note
                        )
                    )
                    text_emitted = True
            if saw_tool_use and emitted_indices:
                for idx in emitted_indices:
                    steps[idx]["pending_tool"] = True
            if in_window and anomalous and not text_emitted:
                steps.append(assistant_stop_step(line, note))
            continue

        if not in_window:
            is_meta = bool(record.get("isMeta"))
            blocks = (
                [{"type": "text", "text": content}]
                if isinstance(content, str)
                else content
            )
            if isinstance(blocks, list):
                user_parts: list[str] = []
                for block in (b for b in blocks if isinstance(b, dict)):
                    kind = block.get("type")
                    if kind == "tool_result":
                        tool_id = str(block.get("tool_use_id") or "")
                        _, _, read_only = tool_uses.get(tool_id, (line, "tool", False))
                        is_err = bool(block.get("is_error"))
                        if (
                            read_only
                            and not is_err
                            and not EXIT_ERR_RE.search(
                                _text_blocks(block.get("content")).strip()
                            )
                        ):
                            pre_window_read_streak += 1
                        else:
                            pre_window_read_streak = 0
                    elif kind == "text" and not is_meta:
                        text = str(block.get("text", "")).strip()
                        if text and not text.startswith("<local-command"):
                            pre_window_read_streak = 0
                            user_parts.append(text)
                if user_parts:
                    saw_pre_window_user = True
                    if not pre_window_brief:
                        combined = "\n".join(user_parts)
                        pre_window_brief = prepare_user_text(
                            combined, extra_redact, strip_prefixes
                        )
            continue
        is_meta = bool(record.get("isMeta"))
        blocks = (
            [{"type": "text", "text": content}] if isinstance(content, str) else content
        )
        if not isinstance(blocks, list):
            continue
        for block in (block for block in blocks if isinstance(block, dict)):
            kind = block.get("type")
            if kind == "tool_result":
                tool_id = str(block.get("tool_use_id") or "")
                call_line, summary, read_only = tool_uses.get(
                    tool_id, (line, "tool", False)
                )
                step = tool_result_step(
                    line,
                    call_line,
                    summary,
                    block.get("content"),
                    bool(block.get("is_error")),
                    extra_redact,
                    extra_high_signal,
                    read_only=read_only,
                )
                tool_errors += int(step["pivot"])
                steps.append(step)
            elif kind == "text" and not is_meta:
                text = str(block.get("text", "")).strip()
                if text and not text.startswith("<local-command"):
                    step = user_step(
                        line, text, extra_redact, strip_prefixes=strip_prefixes
                    )
                    if step is not None:
                        steps.append(step)
                        user_turns += 1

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
        "hook_errors": hook_errors,
        "parent_session": None,
        "models": models,
        "providers": providers,
        "model_turns": model_turns,
        "stop_anomalies": stop_anomalies,
        "saw_pre_window_user": saw_pre_window_user,
        "pre_window_read_streak": pre_window_read_streak,
        **({"brief_excerpt": pre_window_brief} if pre_window_brief else {}),
    }, steps


def _failed_agents(project: Path, scope: Scope) -> Iterator[Path]:
    use_json_cursor = scope.cursor is not None and scope.cursor.is_json
    for journal in sorted(project.rglob("journal.jsonl")):
        if not journal.is_file():
            continue
        with journal.open(encoding="utf-8", errors="replace") as stream:
            for raw in stream:
                if any(token in raw for token in ('"failed"', '"error"', '"aborted"')):
                    if agent_id := json_object(raw).get("agentId"):
                        path = journal.parent / f"agent-{agent_id}.jsonl"
                        if path.is_file() and (
                            use_json_cursor or scope.modified_since(path)
                        ):
                            yield path


def extract_claude_root(root: Path, scope: Scope, emit: EmitSession) -> dict:
    coverage, projects = project_dirs(root, scope)
    for project in projects:
        for path, meta, steps in project_logs(project, scope, parse_claude_steps):
            emit(
                f"claude:{project.name}:{path.stem}",
                "claude-code",
                project.name,
                str(path),
                meta,
                steps,
            )
        for path in _failed_agents(project, scope):
            parsed = parse_with_cursor(
                path, scope, parse_claude_steps, check_min_lines=False
            )
            if parsed is not None:
                meta, steps = parsed
                meta["is_subagent"] = True
                emit(
                    f"claude-sub:{project.name}:{path.stem}",
                    "claude-subagent",
                    project.name,
                    str(path),
                    meta,
                    steps,
                )
    return coverage


def extract_claude_memories(root: Path, scope: Scope) -> tuple[dict, list[dict]]:
    coverage, projects = project_dirs(root, scope)
    memories: list[dict] = []
    mem_since = scope.db_since if scope.db_since is not None else scope.since
    for project in projects:
        mem_dir = project / "memory"
        if not mem_dir.is_dir():
            continue
        for path in sorted(mem_dir.glob("*.md")):
            if path.name.lower() == "memory.md" or not path.is_file():
                continue
            if mem_since is not None and path.stat().st_mtime < mem_since.timestamp():
                continue
            raw = path.read_text(encoding="utf-8", errors="replace").strip()
            if not raw:
                continue
            redacted = redact_text(raw, scope.redact)
            memories.append(
                {
                    "id": f"claude-memory:{project.name}:{path.name}",
                    "runtime": "claude-memory",
                    "project": project.name,
                    "path": str(path),
                    "filename": path.name,
                    "chars": len(redacted),
                    "text": f"MEMORY claude-memory:{project.name}:{path.name}\n{redacted}",
                }
            )
    return {**coverage, "memory_count": len(memories)}, memories
