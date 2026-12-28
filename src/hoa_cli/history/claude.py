"""Extract Claude Code sessions and failed workflow subagents."""

from collections.abc import Iterator
from pathlib import Path

from . import claude_log
from .redact import RegexPatterns, _summarize_tool, redact_text
from .sources import (
    EmitSession,
    Scope,
    numbered_records,
    parse_with_cursor,
    project_dirs,
    project_logs,
)
from .steps import (
    split_model_identity,
    assistant_step,
    assistant_stop_step,
    is_read_only_tool_call,
    prepare_user_text,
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
    """Stream a Claude Code session file through the Session Event decoder into mining steps."""
    calls: dict[str, tuple[int, str, bool]] = {}
    steps: list[dict] = []
    raw_lines = user_turns = tool_calls = tool_errors = hook_errors = stop_anomalies = 0
    stdout_lines = 0
    models: set[str] = set()
    providers: set[str] = set()
    model_turns: list[tuple[str | None, str | None]] = []
    last_provider = last_model = ""
    pre_window_brief = ""
    saw_pre_window_user = False
    had_in_window_assistant = False
    pre_window_read_streak = 0
    locator = path.as_posix()

    for raw_lines, record in numbered_records(
        path,
        max_bytes=max_bytes,
        prefetched_lines=prefetched_lines,
        stream_stats=stream_stats,
    ):
        line = raw_lines
        in_window = line >= start_line
        if claude_log.is_stdout_capture(record):
            stdout_lines += 1
            continue
        if record.get("type") == "system" and (errors := record.get("hookErrors")):
            if in_window:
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
            else:
                pre_window_read_streak = 0
            continue
        events = claude_log.decode(record, f"{locator}:{line}", line)
        pending_tool = any(event.kind == "tool_call" for event in events) or any(
            event.kind == "assistant" and event.status == "tool_use" for event in events
        )
        for event in events:
            if event.kind == "user":
                if not in_window:
                    pre_window_read_streak = 0
                    saw_pre_window_user = True
                    if not pre_window_brief:
                        combined = "\n".join(e.text for e in events if e.kind == "user")
                        pre_window_brief = prepare_user_text(
                            combined, extra_redact, strip_prefixes
                        )
                    continue
                step = user_step(
                    line, event.text, extra_redact, strip_prefixes=strip_prefixes
                )
                if step is not None:
                    steps.append(step)
                    user_turns += 1
            elif event.kind == "assistant":
                provider, model = split_model_identity(event.provider, event.model)
                if model:
                    last_provider, last_model = provider, model
                abnormal = event.failed or event.interrupted
                if not in_window:
                    if abnormal:
                        pre_window_read_streak = 0
                    continue
                had_in_window_assistant = True
                if provider:
                    providers.add(provider)
                if model:
                    models.add(model)
                    model_turns.append((provider or None, model))
                error = event.args if isinstance(event.args, str) else ""
                note = stop_note(
                    event.status
                    if event.interrupted
                    else ("error" if abnormal else ""),
                    error,
                    extra_redact,
                )
                stop_anomalies += int(bool(note))
                emitted = False
                for text in event.parts:
                    steps.append(
                        assistant_step(
                            line,
                            text,
                            extra_redact,
                            pivot=bool(note),
                            note=note,
                            pending_tool=pending_tool,
                        )
                    )
                    emitted = True
                if note and not emitted:
                    steps.append(assistant_stop_step(line, note))
            elif event.kind == "error":
                if not in_window:
                    pre_window_read_streak = 0
                    continue
                if event.status in ("api_error", "turn_aborted"):
                    stop_anomalies += 1
                text = redact_text(event.text, extra_redact)[:320]
                steps.append(
                    {
                        "line": line,
                        "pivot": True,
                        "kind": "sys_warn",
                        "text": f"[L{line} SYS:{event.status}] {text}",
                    }
                )
            elif event.kind == "tool_call":
                tool_calls += int(in_window)
                calls[event.call_id] = (
                    line,
                    _summarize_tool(event.name, event.args),
                    is_read_only_tool_call(event.name, event.args),
                )
            elif event.kind == "tool_result":
                call_line, summary, read_only = calls.get(
                    event.call_id, (line, "tool", False)
                )
                if not in_window:
                    pre_window_read_streak = (
                        pre_window_read_streak + 1
                        if read_only and not event.failed
                        else 0
                    )
                    continue
                step = tool_result_step(
                    line,
                    call_line,
                    summary,
                    event.text,
                    event.failed,
                    extra_redact,
                    extra_high_signal,
                    read_only=read_only,
                    text_errors=False,
                )
                tool_errors += int(step["pivot"])
                steps.append(step)

    if start_line > 1 and steps and not had_in_window_assistant and last_model:
        if last_provider:
            providers.add(last_provider)
        models.add(last_model)
        model_turns.append((last_provider or None, last_model))

    return {
        "raw_lines": raw_lines,
        "user_turns": user_turns,
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "hook_errors": hook_errors,
        "parent_session": None,
        **({"unsupported": [claude_log.UNSUPPORTED_STDOUT]} if stdout_lines else {}),
        "models": models,
        "providers": providers,
        "model_turns": model_turns,
        "stop_anomalies": stop_anomalies,
        "saw_pre_window_user": saw_pre_window_user,
        "pre_window_read_streak": pre_window_read_streak,
        **({"brief_excerpt": pre_window_brief} if pre_window_brief else {}),
    }, steps


def subagent_files(session_dir: Path) -> Iterator[Path]:
    """Every ``subagents/**/agent-<id>.jsonl`` under a session's directory."""
    subagents = session_dir / "subagents"
    if subagents.is_dir():
        yield from sorted(subagents.rglob("agent-*.jsonl"))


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
        for session_dir in sorted(p for p in project.iterdir() if p.is_dir()):
            for path in subagent_files(session_dir):
                parsed = parse_with_cursor(
                    path, scope, parse_claude_steps, check_min_lines=False
                )
                if parsed is None:
                    continue
                link = claude_log.subagent_link(path)
                if link is None:
                    continue
                meta, steps = parsed
                session, agent_id, parent_agent = link
                main = f"claude:{project.name}:{session}"
                meta["is_subagent"] = True
                meta["parent_session"] = (
                    f"{main}:agent:{parent_agent}" if parent_agent else main
                )
                emit(
                    f"{main}:agent:{agent_id}",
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
