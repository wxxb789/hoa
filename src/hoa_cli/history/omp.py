"""Extract OMP and Pi sessions, retaining parent links, models, and stop anomalies."""

import ast
import json
import re
import tokenize
from collections.abc import Mapping
from io import StringIO
from pathlib import Path

from .redact import (
    EXIT_ERR_RE,
    RegexPatterns,
    _summarize_tool,
    _text_blocks,
    strip_omp_reminders,
)
from .sources import EmitSession, Scope, numbered_records, project_dirs, project_logs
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

OMP_NON_SESSION_FILES = frozenset({"changes.jsonl"})

_BASH_TOOL_NAMES = frozenset({"bash", "exec", "shell"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SHELL_KEYWORDS = frozenset({"then", "do", "else", "elif", "if", "!", "time"})
_PYTHON_BINS = frozenset({"python", "python3", "python.exe", "python3.exe"})
_JS_INLINE_BINS = frozenset({"bun", "node", "bun.exe", "node.exe"})


def _split_shell_commands(cmd: str) -> list[list[str]]:
    """Split a shell snippet into command token lists, ignoring comments and quoted literal args."""
    commands: list[list[str]] = []
    current: list[str] = []
    buf: list[str] = []
    in_single = in_double = False
    pending_heredocs: list[tuple[str, bool]] = []
    i, n = 0, len(cmd)

    def flush_tok() -> None:
        if buf:
            current.append("".join(buf))
            buf.clear()

    def flush_cmd() -> None:
        flush_tok()
        if current:
            commands.append(current.copy())
            current.clear()

    def _read_heredoc_delim(pos: int) -> tuple[str, int]:
        while pos < n and cmd[pos] in " \t":
            pos += 1
        chars: list[str] = []
        q: str | None = None
        while pos < n:
            c = cmd[pos]
            if q is not None:
                if c == q:
                    q = None
                else:
                    chars.append(c)
                pos += 1
                continue
            if c in ("'", '"'):
                q = c
                pos += 1
                continue
            if c == "\\" and pos + 1 < n and cmd[pos + 1] != "\n":
                chars.append(cmd[pos + 1])
                pos += 2
                continue
            if c in " \t\r\n;|&()<>#":
                break
            chars.append(c)
            pos += 1
        return "".join(chars), pos

    while i < n:
        ch = cmd[i]
        if in_single:
            if ch == "'":
                in_single = False
            else:
                buf.append(ch)
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n and cmd[i + 1] in ('"', "\\", "$", "`", "\n"):
                buf.append(cmd[i + 1])
                i += 2
                continue
            if ch == '"':
                in_double = False
            else:
                buf.append(ch)
            i += 1
            continue
        # Unquoted context
        if ch == "#" and not buf:
            while i < n and cmd[i] != "\n":
                i += 1
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch in " \t\r":
            flush_tok()
            i += 1
            continue
        if ch == "\n":
            flush_cmd()
            i += 1
            # Skip any queued heredoc bodies so lines inside `<<EOF ... EOF` are not parsed as shell commands.
            while pending_heredocs and i < n:
                delim, strip_tabs = pending_heredocs.pop(0)
                while i < n:
                    nl = cmd.find("\n", i)
                    line_end = n if nl == -1 else nl
                    raw_line = cmd[i:line_end].rstrip("\r")
                    candidate = raw_line.lstrip("\t") if strip_tabs else raw_line
                    i = n if nl == -1 else nl + 1
                    if candidate == delim:
                        break
            continue
        if ch in ";|&()":
            flush_cmd()
            if i + 1 < n and cmd[i : i + 2] in ("&&", "||", "|&", ";;"):
                i += 2
            else:
                i += 1
            continue
        if ch == "<" and i + 1 < n and cmd[i + 1] == "<":
            flush_tok()
            if i + 2 < n and cmd[i + 2] == "<":
                current.append("<<<")
                i += 3
                continue
            current.append("<<")
            i += 2
            strip_tabs = False
            if i < n and cmd[i] == "-":
                strip_tabs = True
                i += 1
            delim, i = _read_heredoc_delim(i)
            if delim:
                pending_heredocs.append((delim, strip_tabs))
            continue
        if (
            ch == "\\"
            and i + 1 < n
            and cmd[i + 1] in (" ", "\t", "\n", ";", "|", "&", "'", '"', "#")
        ):
            if cmd[i + 1] != "\n":
                buf.append(cmd[i + 1])
            i += 2
            continue
        buf.append(ch)
        i += 1
    flush_cmd()
    return commands


def _is_bash_inline_script(cmd: str) -> bool:
    """Return True when a shell snippet actually executes an inline python/bun/node script."""
    for tokens in _split_shell_commands(cmd):
        idx = 0
        # Skip leading shell keywords, env assignments (`FOO=1`), and `env` / `command` prefixes.
        while idx < len(tokens):
            tok = tokens[idx]
            low = tok.lower()
            if low in _SHELL_KEYWORDS or _ENV_ASSIGN_RE.match(tok):
                idx += 1
                continue
            if low in ("env", "command", "nohup"):
                idx += 1
                while idx < len(tokens) and tokens[idx].startswith("-"):
                    idx += 1
                continue
            break
        if idx >= len(tokens):
            continue
        exe = re.split(r"[\\/]", tokens[idx])[-1].lower()
        args = tokens[idx + 1 :]
        if exe in _PYTHON_BINS:
            j = 0
            while j < len(args):
                arg = args[j]
                if arg == "-c":
                    return True
                if arg == "-" and "<<" in args[j + 1 :]:
                    return True
                if arg == "-" and "<<<" in args[j + 1 :]:
                    return True
                if arg == "-m":
                    break
                if arg.startswith("-"):
                    if arg in ("-W", "-X") and j + 1 < len(args):
                        j += 2
                        continue
                    j += 1
                    continue
                break
        elif exe in _JS_INLINE_BINS:
            j = 0
            while j < len(args):
                arg = args[j]
                if arg in ("-e", "--eval"):
                    return True
                if arg.startswith("-"):
                    j += 1
                    continue
                break
    return False


_EVAL_PTC_CALL_NAMES = frozenset(
    {
        "read",
        "write",
        "sh",
        "judge",
        "judge_batch",
        "judgeBatch",
        "completion",
        "agent",
        "workpool",
    }
)
# JS/fallback regex: strip string literals & comments first (preserving tagged template `sh\`...\``
# calls), and exclude attribute access (`obj.read(`) or function declarations (`function read(`).
_JS_NOISE_RE = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|`(?:\\.|[^`\\])*`|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
)
_EVAL_PTC_JS_RE = re.compile(
    r"(?<![.\w$])(?:tool\s*\.\s*[A-Za-z_$][A-Za-z0-9_$]*|"
    r"(?<!function\s)(?:read|write|sh|judge|judge_batch|judgeBatch|completion|agent|workpool)\s*\()"
)
_EVAL_PTC_JS_TAGGED_SH_RE = re.compile(r"(?<![.\w$])sh\s*`")
_EVAL_COMMIT_JS_RE = re.compile(r"(?<![.\w$])commit\s*\.\s*[A-Za-z_$][A-Za-z0-9_$]*")


def _detect_eval_features_py(code: str) -> tuple[bool, bool]:
    """Detect OMP PTC host-bridge and `commit.*` usage in Python eval code via AST / tokenizer."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        # Top-level `await` or `%` magics may fail bare `ast.parse`; wrap in `async def` first.
        indented = "\n".join(f"    {line}" for line in code.splitlines())
        try:
            tree = ast.parse(f"async def _omp_eval():\n{indented or '    pass'}\n")
        except SyntaxError:
            tree = None
    if tree is not None:
        has_ptc = has_commit = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in _EVAL_PTC_CALL_NAMES:
                    has_ptc = True
                elif isinstance(func, ast.Attribute) and isinstance(
                    func.value, ast.Name
                ):
                    if func.value.id == "tool":
                        has_ptc = True
                    elif func.value.id == "commit":
                        has_commit = True
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "tool":
                    has_ptc = True
                elif node.value.id == "commit":
                    has_commit = True
            if has_ptc and has_commit:
                break
        return has_ptc, has_commit

    # Fallback for unparseable Python snippets (e.g. `%pip` / `!cmd` magics): scan real NAME tokens only.
    tokens: list[tuple[int, str]] = []
    try:
        for tok in tokenize.generate_tokens(StringIO(code).readline):
            if tok.type not in (
                tokenize.COMMENT,
                tokenize.STRING,
                tokenize.NL,
                tokenize.NEWLINE,
                tokenize.INDENT,
                tokenize.DEDENT,
                tokenize.ENCODING,
                tokenize.ENDMARKER,
            ):
                tokens.append((tok.type, tok.string))
    except (tokenize.TokenError, IndentationError):
        pass
    has_ptc = has_commit = False
    for i, (ttype, tstr) in enumerate(tokens):
        if ttype != tokenize.NAME:
            continue
        prev = tokens[i - 1][1] if i > 0 else ""
        nxt = tokens[i + 1][1] if i + 1 < len(tokens) else ""
        if prev == ".":
            continue
        if (
            tstr == "tool"
            and nxt == "."
            and i + 2 < len(tokens)
            and tokens[i + 2][0] == tokenize.NAME
        ):
            has_ptc = True
        elif (
            tstr == "commit"
            and nxt == "."
            and i + 2 < len(tokens)
            and tokens[i + 2][0] == tokenize.NAME
        ):
            has_commit = True
        elif tstr in _EVAL_PTC_CALL_NAMES and nxt == "(" and prev != "def":
            has_ptc = True
    return has_ptc, has_commit


def _detect_eval_features(code: str, language: str) -> tuple[bool, bool]:
    """Return `(has_ptc, has_commit)` for an OMP `eval` tool call."""
    lang = language.strip().lower()
    if lang in ("", "py", "python"):
        return _detect_eval_features_py(code)
    # Strip string literals and comments for JS/TS before matching standalone bridge expressions.
    stripped = _JS_NOISE_RE.sub(
        lambda m: "` `" if m.group(0).startswith("`") else " ", code
    )
    has_ptc = bool(
        _EVAL_PTC_JS_RE.search(stripped) or _EVAL_PTC_JS_TAGGED_SH_RE.search(stripped)
    )
    return has_ptc, bool(_EVAL_COMMIT_JS_RE.search(stripped))


def empty_omp_eval_counts() -> dict[str, int]:
    """Return zeroed raw counters for OMP eval/PTC adoption and bash-bypass telemetry."""
    return {
        "eval_calls": 0,
        "eval_ptc_calls": 0,
        "eval_commit_calls": 0,
        "bash_inline_bypass_calls": 0,
        "total_tool_calls": 0,
    }


def finalize_omp_eval_telemetry(
    counts: Mapping[str, int],
) -> dict[str, int | float | None]:
    """Compute OMP eval/PTC adoption ratios and raw counts from accumulated counters."""
    eval_calls = int(counts.get("eval_calls", 0))
    eval_ptc_calls = int(counts.get("eval_ptc_calls", 0))
    eval_commit_calls = int(counts.get("eval_commit_calls", 0))
    bash_inline_bypass_calls = int(counts.get("bash_inline_bypass_calls", 0))
    total_tool_calls = int(counts.get("total_tool_calls", 0))
    bypass_denom = eval_calls + bash_inline_bypass_calls
    eval_bypass_ratio = (
        round(bash_inline_bypass_calls / bypass_denom, 4) if bypass_denom > 0 else None
    )
    ptc_adoption = (
        round(eval_ptc_calls / total_tool_calls, 4) if total_tool_calls > 0 else None
    )
    ptc_eval_share = round(eval_ptc_calls / eval_calls, 4) if eval_calls > 0 else None
    return {
        "eval_bypass_ratio": eval_bypass_ratio,
        "ptc_adoption": ptc_adoption,
        "ptc_eval_share": ptc_eval_share,
        "eval_calls": eval_calls,
        "eval_ptc_calls": eval_ptc_calls,
        "eval_commit_calls": eval_commit_calls,
        "bash_inline_bypass_calls": bash_inline_bypass_calls,
        "total_tool_calls": total_tool_calls,
    }


def _classify_omp_tool_call(name: str, args: object, counts: dict[str, int]) -> None:
    """Update OMP eval/PTC/bash-bypass counters for one in-window assistant toolCall."""
    counts["total_tool_calls"] += 1
    low = name.strip().lower()
    if low == "eval":
        counts["eval_calls"] += 1
        code = str(args.get("code") or "") if isinstance(args, Mapping) else ""
        language = str(args.get("language") or "") if isinstance(args, Mapping) else ""
        if code:
            has_ptc, has_commit = _detect_eval_features(code, language)
            if has_ptc:
                counts["eval_ptc_calls"] += 1
            if has_commit:
                counts["eval_commit_calls"] += 1
    elif low in _BASH_TOOL_NAMES and isinstance(args, Mapping):
        cmd = str(args.get("command") or args.get("cmd") or "")
        if cmd and _is_bash_inline_script(cmd):
            counts["bash_inline_bypass_calls"] += 1


def _model_change_identity(record: dict) -> tuple[str, str]:
    """Read both harness shapes: Pi ``provider`` + ``modelId``, OMP ``model: "provider/id"``."""
    provider = str(record.get("provider") or "")
    model = str(record.get("modelId") or record.get("model") or "")
    return split_model_identity(provider, model)


def parse_omp_steps(
    path: Path,
    extra_redact: RegexPatterns | None = None,
    extra_high_signal: RegexPatterns = (),
    *,
    strip_prefixes: RegexPatterns = (),
    start_line: int = 1,
    max_bytes: int | None = None,
    prefetched_lines: list[bytes] | None = None,
    stream_stats: dict[str, object] | None = None,
    collect_eval_telemetry: bool = False,
) -> tuple[dict, list[dict]]:
    tool_calls: dict[str, tuple[int, str, bool]] = {}
    steps: list[dict] = []
    raw_lines = user_turns = tool_errors = stop_anomalies = 0
    eval_counts = empty_omp_eval_counts() if collect_eval_telemetry else None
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

    for raw_lines, record in numbered_records(
        path,
        max_bytes=max_bytes,
        prefetched_lines=prefetched_lines,
        stream_stats=stream_stats,
    ):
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
        if record_type != "message" or not isinstance(
            message := record.get("message"), dict
        ):
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "user":
            text = strip_omp_reminders(_text_blocks(content)).strip()
            if (
                text.startswith("<chat-history-summary>")
                and "</chat-history-summary>" in text
            ):
                text = text.split("</chat-history-summary>", 1)[1].strip()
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
        elif role == "assistant":
            msg_provider, msg_model = split_model_identity(
                str(message.get("provider") or ""),
                str(message.get("model") or message.get("modelId") or ""),
            )
            provider = msg_provider or (
                changed_provider if not msg_model or msg_model == changed_model else ""
            )
            model = msg_model or (
                changed_model
                if not msg_provider or msg_provider == changed_provider
                else ""
            )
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
                    str(message.get("stopReason") or ""),
                    str(message.get("errorMessage") or ""),
                    extra_redact,
                )
                anomalous = bool(note)
                stop_anomalies += int(anomalous)
            else:
                # Track last active model/provider across resumed turns when no new model_change occurred.
                if provider:
                    changed_provider = provider
                if model:
                    changed_model = model
                if is_abnormal_stop(
                    str(message.get("stopReason") or ""),
                    str(message.get("errorMessage") or ""),
                ):
                    pre_window_read_streak = 0
                note = ""
                anomalous = False
            stop_reason_low = (
                str(message.get("stopReason") or message.get("stop_reason") or "")
                .strip()
                .casefold()
            )
            text_emitted = False
            emitted_indices: list[int] = []
            saw_tool_call = stop_reason_low in ("tooluse", "tool_use", "tool_calls")
            if isinstance(content, str):
                if in_window and (text := content.strip()):
                    steps.append(
                        assistant_step(
                            line,
                            text,
                            extra_redact,
                            pivot=anomalous,
                            note=note,
                            pending_tool=saw_tool_call,
                        )
                    )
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
                        if in_window and eval_counts is not None:
                            _classify_omp_tool_call(name, raw_args, eval_counts)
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
                if saw_tool_call and emitted_indices:
                    for idx in emitted_indices:
                        steps[idx]["pending_tool"] = True
            if in_window and anomalous and not text_emitted:
                steps.append(assistant_stop_step(line, note))
        elif role == "toolResult":
            if not in_window:
                call_id = str(message.get("toolCallId") or "")
                name = str(message.get("toolName") or "tool")
                _, _, read_only = tool_calls.get(
                    call_id, (line, name, is_read_only_tool_call(name, {}))
                )
                is_err = bool(message.get("isError"))
                if (
                    read_only
                    and not is_err
                    and not EXIT_ERR_RE.search(_text_blocks(content).strip())
                ):
                    pre_window_read_streak += 1
                else:
                    pre_window_read_streak = 0
                continue
            call_id = str(message.get("toolCallId") or "")
            name = str(message.get("toolName") or "tool")
            call_line, summary, read_only = tool_calls.get(
                call_id, (line, name, is_read_only_tool_call(name, {}))
            )
            step = tool_result_step(
                line,
                call_line,
                summary,
                content,
                bool(message.get("isError")),
                extra_redact,
                extra_high_signal,
                read_only=read_only,
            )
            tool_errors += int(step["pivot"])
            steps.append(step)

    # If an incremental slice contains only resumed user/toolResult lines (no assistant message yet),
    # retain the active pre-window model/provider so --model-regex/--provider-regex remain accurate.
    if (
        start_line > 1
        and steps
        and not had_in_window_assistant
        and (changed_provider or changed_model)
    ):
        if changed_provider:
            providers.add(changed_provider)
        if changed_model:
            models.add(changed_model)
        model_turns.append((changed_provider or None, changed_model or None))

    return {
        "raw_lines": raw_lines,
        "user_turns": user_turns,
        "tool_errors": tool_errors,
        "hook_errors": 0,
        "parent_session": parent_session,
        "models": models,
        "providers": providers,
        "thinking_levels": thinking_levels,
        "model_turns": model_turns,
        "stop_anomalies": stop_anomalies,
        "saw_pre_window_user": saw_pre_window_user,
        "pre_window_read_streak": pre_window_read_streak,
        **({"brief_excerpt": pre_window_brief} if pre_window_brief else {}),
        **(
            {"omp_eval_telemetry": finalize_omp_eval_telemetry(eval_counts)}
            if eval_counts is not None
            else {}
        ),
    }, steps


def _extract_agent_root(
    root: Path,
    scope: Scope,
    emit: EmitSession,
    *,
    runtime: str,
    prefix: str,
    nested: bool,
    exclude: frozenset[str],
    collect_eval_telemetry: bool = False,
) -> dict:
    coverage, projects = project_dirs(root, scope)
    parse_fn = (
        (
            lambda *args, **kwargs: parse_omp_steps(
                *args, **kwargs, collect_eval_telemetry=True
            )
        )
        if collect_eval_telemetry and runtime == "omp"
        else parse_omp_steps
    )
    for project in projects:
        for path, meta, steps in project_logs(
            project,
            scope,
            parse_fn,
            nested=nested,
            exclude=exclude,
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


def extract_omp_root(
    root: Path,
    scope: Scope,
    emit: EmitSession,
    *,
    omp_eval_telemetry: bool = False,
) -> dict:
    return _extract_agent_root(
        root,
        scope,
        emit,
        runtime="omp",
        prefix="omp",
        nested=True,
        exclude=OMP_NON_SESSION_FILES,
        collect_eval_telemetry=omp_eval_telemetry,
    )


def extract_pi_root(root: Path, scope: Scope, emit: EmitSession) -> dict:
    return _extract_agent_root(
        root,
        scope,
        emit,
        runtime="pi",
        prefix="pi",
        nested=False,
        exclude=frozenset(),
    )
