"""Normalize Codex thread items and both generations of rollout events."""

import re
from collections.abc import Iterable
from pathlib import Path

from .redact import (
    EXIT_ERR_RE,
    RegexPatterns,
    matches_high_signal,
    redact_text,
    strip_codex_frames,
)
from .sources import Scope, json_object, numbered_records, parse_with_cursor
from .steps import (
    assistant_step,
    assistant_stop_step,
    is_read_only_tool,
    prepare_user_text,
    split_model_identity,
    stop_note,
    user_step,
)


def _codex_project(cwd: str | None, scope: Scope) -> str | None:
    cwd = (cwd or "").removeprefix("\\\\?\\")
    project = re.sub(r"[\\/:]+", "-", cwd).strip("-") or "unknown"
    return project if scope.allows(cwd, project) else None


def _codex_clean_thread(source: object, role: object) -> bool:
    return source in ("user", None, "") or role in ("worker", "default")


def _codex_message(content: object, *, user: bool) -> str:
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        parts = [
            block if isinstance(block, str) else str(block.get("text") or "")
            for block in content
            if isinstance(block, str)
            or (
                isinstance(block, dict)
                and str(block.get("type", "text")).lower()
                in ("text", "input_text", "output_text")
            )
        ]
    else:
        return ""
    if user:
        parts = [strip_codex_frames(part).strip() for part in parts]
    return "\n".join(part for part in parts if part).strip()


def _codex_steps(
    rows: Iterable[tuple[int, str, object]],
    extra_redact: RegexPatterns | None,
    extra_high_signal: RegexPatterns = (),
    *,
    models: Iterable[str] = (),
    providers: Iterable[str] = (),
    strip_prefixes: RegexPatterns = (),
    start_line: int = 1,
) -> tuple[dict, list[dict]]:
    meta = {
        "raw_lines": 0,
        "user_turns": 0,
        "tool_errors": 0,
        "hook_errors": 0,
        "stop_anomalies": 0,
    }
    observed_models = {m for raw in models if (m := str(raw or "").strip())}
    observed_providers = {p for raw in providers if (p := str(raw or "").strip())}
    current_model = next(iter(observed_models), "") if len(observed_models) == 1 else ""
    current_provider = (
        next(iter(observed_providers), "") if len(observed_providers) == 1 else ""
    )
    model_turns: list[tuple[str | None, str | None]] = []
    steps = []
    pre_window_brief = ""
    saw_pre_window_user = False
    had_in_window_assistant = False
    pre_window_read_streak = 0

    def record_turn(raw_provider: object = None, raw_model: object = None) -> None:
        nonlocal current_provider, current_model
        msg_provider, msg_model = split_model_identity(
            str(raw_provider or ""), str(raw_model or "")
        )
        turn_provider = msg_provider or (
            current_provider if not msg_model or msg_model == current_model else ""
        )
        turn_model = msg_model or (
            current_model
            if not msg_provider or msg_provider == current_provider
            else ""
        )
        if turn_provider:
            current_provider = turn_provider
            observed_providers.add(turn_provider)
        if turn_model:
            current_model = turn_model
            observed_models.add(turn_model)
        if turn_provider or turn_model:
            model_turns.append((turn_provider or None, turn_model or None))

    for line, kind, raw in rows:
        meta["raw_lines"] += 1
        in_window = line >= start_line
        item = json_object(raw)
        if not item or not isinstance(kind, str):
            continue
        kind = kind.casefold()
        if kind in ("turncontext", "tokenusagerecord"):
            provider_s, model = split_model_identity(
                str(item.get("model_provider") or item.get("provider") or ""),
                str(item.get("model") or ""),
            )
            if model:
                current_model = model
                if in_window:
                    observed_models.add(model)
            if provider_s:
                current_provider = provider_s
                if in_window:
                    observed_providers.add(provider_s)
            continue
        if kind in ("sessionmeta", "threadsettingsapplied"):
            settings = json_object(item.get("thread_settings"))
            provider_s, model = split_model_identity(
                str(
                    item.get("model_provider")
                    or item.get("model_provider_id")
                    or item.get("provider")
                    or settings.get("model_provider")
                    or settings.get("model_provider_id")
                    or ""
                ),
                str(item.get("model") or settings.get("model") or ""),
            )
            if provider_s:
                current_provider = provider_s
                if in_window:
                    observed_providers.add(provider_s)
            if model:
                current_model = model
                if in_window:
                    observed_models.add(model)
            continue
        if not in_window:
            if kind == "usermessage":
                text = _codex_message(
                    item.get("text") or item.get("content"), user=True
                )
                if text:
                    pre_window_read_streak = 0
                    saw_pre_window_user = True
                    if not pre_window_brief:
                        pre_window_brief = prepare_user_text(
                            text, extra_redact, strip_prefixes
                        )
            elif kind == "agentmessage":
                msg_provider, msg_model = split_model_identity(
                    str(item.get("model_provider") or item.get("provider") or ""),
                    str(item.get("model") or ""),
                )
                if msg_provider:
                    current_provider = msg_provider
                if msg_model:
                    current_model = msg_model
            elif kind == "commandexecution":
                command = item.get("command") or ""
                command = (
                    " ".join(map(str, command))
                    if isinstance(command, list)
                    else str(command)
                )
                output = str(
                    item.get("aggregatedOutput", item.get("aggregated_output")) or ""
                )
                exit_code = item.get("exitCode", item.get("exit_code"))
                is_error = exit_code not in (0, None) or bool(
                    EXIT_ERR_RE.search(output)
                )
                if not is_error and is_read_only_tool(
                    f"exec({command.replace(chr(10), ' ; ')})"
                ):
                    pre_window_read_streak += 1
                else:
                    pre_window_read_streak = 0
            elif kind in ("mcptoolcall", "error", "turnaborted", "turnfailed"):
                pre_window_read_streak = 0
            continue
        if kind in ("usermessage", "agentmessage"):
            user = kind == "usermessage"
            if not user:
                had_in_window_assistant = True
                record_turn(
                    item.get("model_provider") or item.get("provider"),
                    item.get("model"),
                )
            text = _codex_message(item.get("text") or item.get("content"), user=user)
            if text:
                if user:
                    step = user_step(
                        line, text, extra_redact, strip_prefixes=strip_prefixes
                    )
                    if step is not None:
                        meta["user_turns"] += 1
                        steps.append(step)
                else:
                    steps.append(assistant_step(line, text, extra_redact))
            continue
        if kind == "turnaborted":
            record_turn(
                item.get("model_provider") or item.get("provider"), item.get("model")
            )
            err_obj = json_object(item.get("error"))
            reason = str(
                item.get("reason")
                or err_obj.get("message")
                or item.get("message")
                or ""
            )
            note = stop_note("aborted", reason, extra_redact)
            meta["stop_anomalies"] += 1
            steps.append(assistant_stop_step(line, note))
            continue
        if kind == "turnfailed":
            record_turn(
                item.get("model_provider") or item.get("provider"), item.get("model")
            )
            err_obj = json_object(item.get("error"))
            reason = str(
                err_obj.get("message") or item.get("message") or item.get("error") or ""
            )
            note = stop_note("error", reason, extra_redact)
            meta["stop_anomalies"] += 1
            steps.append(assistant_stop_step(line, note))
            continue

        if kind == "commandexecution":
            command = item.get("command") or ""
            command = (
                " ".join(map(str, command))
                if isinstance(command, list)
                else str(command)
            )
            raw_summary = f"exec({command.replace(chr(10), ' ; ')})"
            read_only = is_read_only_tool(raw_summary)
            summary = (
                "exec("
                + redact_text(command, extra_redact).replace("\n", " ; ")[:130]
                + ")"
            )
            output = str(
                item.get("aggregatedOutput", item.get("aggregated_output")) or ""
            )
            exit_code = item.get("exitCode", item.get("exit_code"))
            is_error = exit_code not in (0, None) or bool(EXIT_ERR_RE.search(output))
            if exit_code not in (0, None):
                output = f"exit={exit_code} {output}"
            special = matches_high_signal(command, extra_high_signal)
        elif kind == "mcptoolcall":
            summary = redact_text(
                f"{item.get('server') or 'mcp'}.{item.get('tool') or 'tool'}",
                extra_redact,
            )[:130]
            read_only = is_read_only_tool(summary)
            result = item.get("result")
            status = item.get("status")
            fields = json_object(result)
            payload = json_object(fields.get("Ok", fields))
            structured = json_object(
                payload.get("structuredContent", payload.get("structured_content"))
            )
            is_error = (
                status != "completed"
                or bool(item.get("error"))
                or "Err" in fields
                or any(
                    obj.get("ok") is False
                    or obj.get("isError") is True
                    or obj.get("is_error") is True
                    or obj.get("error")
                    for obj in (fields, payload, structured)
                )
            )
            output = str(item.get("error") or result or status or "")
            if result and status and status != "completed":
                output = f"status={status} {output}"
            special = False
        elif kind == "error":
            record_turn(
                item.get("model_provider") or item.get("provider"), item.get("model")
            )
            summary, output, is_error, special, read_only = (
                "codex",
                str(item.get("message") or ""),
                True,
                False,
                False,
            )
            meta["stop_anomalies"] += 1
        else:
            continue

        meta["tool_errors"] += int(is_error)
        label = "TOOL_ERR" if is_error else "TOOL_OK"
        step = {"line": line, "pivot": is_error, "text": f"[L{line} {label} {summary}]"}
        if is_error or special:
            step["kind"] = "tool_error" if is_error else "tool_special"
            if not is_error:
                step["read_only"] = read_only
            if output:
                step["text"] += (
                    " " + redact_text(output, extra_redact)[: 500 if is_error else 200]
                )
        else:
            step.update(kind="tool_ok", compact_ok=True, read_only=read_only)
        steps.append(step)
    if (
        start_line > 1
        and steps
        and not had_in_window_assistant
        and (current_provider or current_model)
    ):
        if current_provider:
            observed_providers.add(current_provider)
        if current_model:
            observed_models.add(current_model)
        model_turns.append((current_provider or None, current_model or None))
    meta["models"] = observed_models
    meta["providers"] = observed_providers
    meta["model_turns"] = model_turns
    meta["saw_pre_window_user"] = saw_pre_window_user
    meta["pre_window_read_streak"] = pre_window_read_streak
    if pre_window_brief:
        meta["brief_excerpt"] = pre_window_brief
    return meta, steps


def _codex_response_item(
    payload: dict, calls: dict[str, tuple[str, dict]]
) -> tuple[str, dict]:
    kind, call_id = payload.get("type"), payload.get("call_id")
    if kind == "message" and payload.get("role") in ("user", "assistant"):
        return ("UserMessage" if payload["role"] == "user" else "AgentMessage"), payload
    if kind == "function_call" and isinstance(call_id, str):
        name = str(payload.get("name") or "")
        if name in ("exec_command", "shell_command", "shell", "write_stdin"):
            args = json_object(payload.get("arguments"))
            calls[call_id] = (
                "CommandExecution",
                {"command": args.get("cmd") or args.get("command") or name},
            )
        elif name.startswith("mcp__"):
            server, _, tool = name[5:].partition("__")
            calls[call_id] = ("McpToolCall", {"server": server, "tool": tool})
    elif (
        kind == "function_call_output" and isinstance(call_id, str) and call_id in calls
    ):
        item_kind, item = calls.pop(call_id)
        output = payload.get("output")
        if item_kind == "CommandExecution":
            item["aggregated_output"] = output
        else:
            item.update(status="completed", result=output)
        return item_kind, item
    return "", {}


def _read_codex_rollout(
    path: Path,
    extra_redact: RegexPatterns | None,
    extra_high_signal: RegexPatterns = (),
    *,
    scope: Scope | None = None,
    models: Iterable[str] = (),
    providers: Iterable[str] = (),
    strip_prefixes: RegexPatterns = (),
    start_line: int = 1,
    max_bytes: int | None = None,
    prefetched_lines: list[bytes] | None = None,
    stream_stats: dict[str, object] | None = None,
) -> tuple[dict, list[dict]]:
    session = {}
    project = None
    rows, failures = [], []
    calls: dict[str, tuple[str, dict]] = {}
    has_completed = False
    raw_lines = 0
    for raw_lines, row in numbered_records(
        path,
        max_bytes=max_bytes,
        prefetched_lines=prefetched_lines,
        stream_stats=stream_stats,
    ):
        record_type = row.get("type")
        payload = json_object(row.get("payload"))
        if record_type == "session_meta" and payload and not session:
            session = payload
            rows.append((raw_lines, "sessionMeta", payload))
            if scope is not None:
                project = _codex_project(session.get("cwd"), scope)
                if project is None:
                    break  # Do not parse transcript contents for excluded projects.
            continue
        if scope is not None and not session:
            continue
        if record_type in ("turn_context", "token_usage_record"):
            rows.append((raw_lines, "turnContext", payload))
            continue
        if record_type == "event_msg" and payload.get("type") == "item_completed":
            if not has_completed:
                has_completed = True
                rows = [
                    r
                    for r in rows
                    if r[1] in ("sessionMeta", "turnContext", "threadSettingsApplied")
                ]
                calls.clear()
            item = json_object(payload.get("item"))
            if isinstance(item.get("type"), str):
                rows.append((raw_lines, item["type"], item))
        elif (
            record_type == "event_msg"
            and payload.get("type") == "thread_settings_applied"
        ):
            rows.append((raw_lines, "threadSettingsApplied", payload))
        elif record_type == "event_msg" and payload.get("type") == "error":
            failures.append((raw_lines, "error", payload))
        elif record_type == "event_msg" and payload.get("type") == "turn_aborted":
            failures.append((raw_lines, "turnAborted", payload))
        elif (
            record_type == "event_msg"
            and payload.get("type") in ("task_complete", "turn_complete")
            and payload.get("error")
        ):
            failures.append((raw_lines, "turnFailed", payload))
        elif record_type == "response_item" and not has_completed:
            kind, item = _codex_response_item(payload, calls)
            if kind:
                rows.append((raw_lines, kind, item))

    if failures:
        rows.extend(failures)
        rows.sort(key=lambda row: row[0])
    meta, steps = _codex_steps(
        rows,
        extra_redact,
        extra_high_signal,
        models=models,
        providers=providers,
        strip_prefixes=strip_prefixes,
        start_line=start_line,
    )
    if calls and steps and steps[-1].get("kind") == "assistant":
        steps[-1]["pending_tool"] = True
    source = session.get("thread_source")
    if not source and (
        session.get("source") == "subagent"
        or "subagent" in json_object(session.get("source"))
    ):
        source = "subagent"
    meta.update(
        raw_lines=raw_lines,
        tid=session.get("id") or path.stem,
        project=project,
        is_subagent=(source == "subagent"),
        include_clean=_codex_clean_thread(source, session.get("agent_role")),
    )
    return meta, steps


def _read_codex_rollout_with_cursor(
    path: Path,
    scope: Scope,
    *,
    check_project: bool = False,
    check_mtime: bool = True,
    models: Iterable[str] = (),
    providers: Iterable[str] = (),
) -> tuple[dict, list[dict]] | None:
    def _parse(
        file_path: Path,
        extra_redact: RegexPatterns | None,
        extra_high_signal: RegexPatterns,
        *,
        strip_prefixes: RegexPatterns = (),
        start_line: int = 1,
        max_bytes: int | None = None,
        prefetched_lines: list[bytes] | None = None,
        stream_stats: dict[str, object] | None = None,
    ) -> tuple[dict, list[dict]]:
        return _read_codex_rollout(
            file_path,
            extra_redact,
            extra_high_signal,
            scope=scope if check_project else None,
            models=models,
            providers=providers,
            strip_prefixes=strip_prefixes,
            start_line=start_line,
            max_bytes=max_bytes,
            prefetched_lines=prefetched_lines,
            stream_stats=stream_stats,
        )

    return parse_with_cursor(
        path, scope, _parse, check_min_lines=False, check_mtime=check_mtime
    )
