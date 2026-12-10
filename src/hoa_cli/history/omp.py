"""Extract OMP and Pi sessions, retaining parent links, models, and stop anomalies."""

import json
from pathlib import Path

from .redact import RegexPatterns, _summarize_tool, _text_blocks, strip_omp_reminders
from .sources import EmitSession, Scope, numbered_records, project_dirs, project_logs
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

OMP_NON_SESSION_FILES = frozenset({"changes.jsonl"})


def _model_change_identity(record: dict) -> tuple[str, str]:
    """Read both harness shapes: Pi ``provider`` + ``modelId``, OMP ``model: "provider/id"``."""
    provider = str(record.get("provider") or "")
    model = str(record.get("modelId") or record.get("model") or "")
    return split_model_identity(provider, model)


def parse_omp_steps(
    path: Path, extra_redact: RegexPatterns | None = None, extra_high_signal: RegexPatterns = (),
    *, strip_prefixes: RegexPatterns = (), start_line: int = 1, max_bytes: int | None = None,
    prefetched_lines: list[bytes] | None = None,
) -> tuple[dict, list[dict]]:
    tool_calls: dict[str, tuple[int, str, bool]] = {}
    steps: list[dict] = []
    raw_lines = user_turns = tool_errors = stop_anomalies = 0
    parent_session = None
    models: set[str] = set()
    providers: set[str] = set()
    thinking_levels: set[str] = set()
    model_turns: list[tuple[str | None, str | None]] = []
    changed_provider = changed_model = ""
    last_thinking_level = ""
    pre_window_brief = ""
    saw_pre_window_user = False
    had_in_window_assistant = False
    pre_window_read_streak = 0

    for raw_lines, record in numbered_records(path, max_bytes=max_bytes, prefetched_lines=prefetched_lines):
        line = raw_lines
        in_window = line >= start_line
        record_type = record.get("type")
        if record_type == "session":
            if parent := record.get("parentSession"):
                parent_session = str(parent)
            continue
        if record_type == "model_change":
            changed_provider, changed_model = _model_change_identity(record)
            if in_window and changed_provider:
                providers.add(changed_provider)
            if in_window and changed_model:
                models.add(changed_model)
            continue
        if record_type == "thinking_level_change":
            if level := str(record.get("thinkingLevel") or "").strip():
                last_thinking_level = level
                if in_window:
                    thinking_levels.add(level)
            continue
        if record_type != "message" or not isinstance(message := record.get("message"), dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "user":
            text = strip_omp_reminders(_text_blocks(content)).strip()
            if text.startswith("<chat-history-summary>") and "</chat-history-summary>" in text:
                text = text.split("</chat-history-summary>", 1)[1].strip()
            if not in_window:
                if text:
                    pre_window_read_streak = 0
                    saw_pre_window_user = True
                    if not pre_window_brief:
                        pre_window_brief = prepare_user_text(text, extra_redact, strip_prefixes)
                continue
            if text:
                step = user_step(line, text, extra_redact, strip_prefixes=strip_prefixes)
                if step is not None:
                    steps.append(step)
                    user_turns += 1
        elif role == "assistant":
            msg_provider, msg_model = split_model_identity(
                str(message.get("provider") or ""),
                str(message.get("model") or message.get("modelId") or ""),
            )
            provider = msg_provider or (changed_provider if not msg_model or msg_model == changed_model else "")
            model = msg_model or (changed_model if not msg_provider or msg_provider == changed_provider else "")
            if level := str(message.get("thinkingLevel") or "").strip():
                last_thinking_level = level
            if in_window:
                had_in_window_assistant = True
                if provider:
                    providers.add(provider)
                if model:
                    models.add(model)
                if last_thinking_level:
                    thinking_levels.add(last_thinking_level)
                if provider or model:
                    model_turns.append((provider or None, model or None))
                note = stop_note(
                    str(message.get("stopReason") or ""), str(message.get("errorMessage") or ""), extra_redact,
                )
                anomalous = bool(note)
                stop_anomalies += int(anomalous)
            else:
                # Track last active model/provider across resumed turns when no new model_change occurred.
                if provider:
                    changed_provider = provider
                if model:
                    changed_model = model
                if stop_note(str(message.get("stopReason") or ""), str(message.get("errorMessage") or ""), extra_redact):
                    pre_window_read_streak = 0
                note = ""
                anomalous = False
            stop_reason_low = str(message.get("stopReason") or message.get("stop_reason") or "").strip().casefold()
            text_emitted = False
            emitted_indices: list[int] = []
            saw_tool_call = stop_reason_low in ("tooluse", "tool_use", "tool_calls")
            if isinstance(content, str):
                if in_window and (text := content.strip()):
                    steps.append(assistant_step(line, text, extra_redact, pivot=anomalous, note=note, pending_tool=saw_tool_call))
                    text_emitted = True
            elif isinstance(content, list):
                for block in (block for block in content if isinstance(block, dict)):
                    kind = block.get("type")
                    if kind == "toolCall" and (call_id := str(block.get("id") or "")):
                        saw_tool_call = True
                        name = str(block.get("name") or "tool")
                        args = block.get("arguments")
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        raw_args = args or {}
                        tool_calls[call_id] = (
                            line,
                            _summarize_tool(name, raw_args),
                            is_read_only_tool_call(name, raw_args),
                        )
                    elif in_window and kind == "text" and (text := str(block.get("text", "")).strip()):
                        emitted_indices.append(len(steps))
                        steps.append(assistant_step(line, text, extra_redact, pivot=anomalous, note=note))
                        text_emitted = True
                if saw_tool_call and emitted_indices:
                    for idx in emitted_indices:
                        steps[idx]["pending_tool"] = True
            if in_window and anomalous and not text_emitted:
                steps.append(assistant_stop_step(line, note))
        elif role == "toolResult":
            if not in_window:
                call_id = str(message.get("toolCallId") or "")
                name = str(message.get("toolName") or "tool")
                call_line, summary, read_only = tool_calls.get(call_id, (line, name, is_read_only_tool_call(name, {})))
                step = tool_result_step(line, call_line, summary, content, bool(message.get("isError")),
                                        extra_redact, extra_high_signal, read_only=read_only)
                if step.get("kind") in ("tool_ok", "tool_special") and step.get("read_only"):
                    pre_window_read_streak += 1
                else:
                    pre_window_read_streak = 0
                continue
            call_id = str(message.get("toolCallId") or "")
            name = str(message.get("toolName") or "tool")
            call_line, summary, read_only = tool_calls.get(call_id, (line, name, is_read_only_tool_call(name, {})))
            step = tool_result_step(line, call_line, summary, content, bool(message.get("isError")),
                                    extra_redact, extra_high_signal, read_only=read_only)
            tool_errors += int(step["pivot"])
            steps.append(step)

    # If an incremental slice contains only resumed user/toolResult lines (no assistant message yet),
    # retain the active pre-window model/provider so --model-regex/--provider-regex remain accurate.
    if start_line > 1 and steps and not had_in_window_assistant and (changed_provider or changed_model):
        if changed_provider:
            providers.add(changed_provider)
        if changed_model:
            models.add(changed_model)
        model_turns.append((changed_provider or None, changed_model or None))

    return {
        "raw_lines": raw_lines, "user_turns": user_turns, "tool_errors": tool_errors,
        "hook_errors": 0, "parent_session": parent_session, "models": models,
        "providers": providers, "thinking_levels": thinking_levels,
        "model_turns": model_turns, "stop_anomalies": stop_anomalies,
        "saw_pre_window_user": saw_pre_window_user,
        "pre_window_read_streak": pre_window_read_streak,
        **({"brief_excerpt": pre_window_brief} if pre_window_brief else {}),
    }, steps


def _extract_agent_root(
    root: Path, scope: Scope, emit: EmitSession, *, runtime: str, prefix: str,
    nested: bool, exclude: frozenset[str],
) -> dict:
    coverage, projects = project_dirs(root, scope)
    for project in projects:
        for path, meta, steps in project_logs(
            project, scope, parse_omp_steps, nested=nested, exclude=exclude,
        ):
            relative = path.relative_to(project).with_suffix("")
            meta["is_subagent"] = len(relative.parts) > 1
            if meta["is_subagent"] and not meta.get("parent_session"):
                candidate_parent = path.parent.with_name(f"{path.parent.name}.jsonl")
                if candidate_parent.is_file():
                    meta["parent_session"] = str(candidate_parent)
            session_id = ":".join((prefix, project.name, *relative.parts))
            emit(session_id, runtime, project.name, str(path), meta, steps)
    return coverage


def extract_omp_root(root: Path, scope: Scope, emit: EmitSession) -> dict:
    return _extract_agent_root(
        root, scope, emit, runtime="omp", prefix="omp", nested=True, exclude=OMP_NON_SESSION_FILES,
    )


def extract_pi_root(root: Path, scope: Scope, emit: EmitSession) -> dict:
    return _extract_agent_root(
        root, scope, emit, runtime="pi", prefix="pi", nested=False, exclude=frozenset(),
    )
