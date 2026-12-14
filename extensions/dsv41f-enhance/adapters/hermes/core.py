"""Stdlib Python core for the Hermes dsv41f-enhance adapter.

Reads the canonical `spec/rules.json` and `spec/prompts/` files shared with the
JS/TS core so model matching, dynamic prompt assembly, quote-aware shell lexing,
and guard rules (L27, L28, L34) maintain exact cross-language parity.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_SPEC_CACHE: dict[Path, dict[str, Any]] = {}
_TEXT_CACHE: dict[Path, str] = {}

_START_OPERATORS: tuple[str, ...] = (
    "2>&1",
    "1>&2",
    ">&2",
    ">&1",
    ">&-",
    "<&-",
    "1>>",
    "2>>",
    "<<-",
    "<<<",
    "&>>",
    "&&",
    "||",
    ">>",
    "<<",
    "&>",
    ">&",
    "1>",
    "2>",
    "|",
    ";",
    "&",
    ">",
    "<",
    "\n",
)
_WORD_STOP_CHARS = frozenset({" ", "\t", "\r", "\n", "|", ";", "&", ">", "<"})
_STAGE_BOUNDARY_OPS = frozenset({"|", ";", "&&", "||", "&", "\n"})
_PIPELINE_SPLIT_OPS = frozenset({";", "&&", "||", "&", "\n"})
_STDOUT_REDIRECT_OPS = frozenset({">", ">>", "1>", "1>>", "&>", "&>>"})
_ALL_REDIRECT_OPS = frozenset({">", ">>", "1>", "1>>", "2>", "2>>", "&>", "&>>", "<"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_FLAGS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE"
_DEFAULT_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_LEXER_WRAPPER_COMMANDS = frozenset({"env", "sudo", "command", "nohup", "time", "nice"})
_POWERSHELL_COMMANDS = frozenset({"pwsh", "powershell"})
_SEARCH_VALUE_FLAGS = frozenset(
    {
        "-A",
        "-B",
        "-C",
        "-m",
        "--max-count",
        "-t",
        "--type",
        "-T",
        "--type-not",
        "-g",
        "--glob",
        "--iglob",
        "-j",
        "--threads",
        "--color",
        "--colors",
        "--encoding",
        "-r",
        "--replace",
        "-M",
        "--max-columns",
        "--max-depth",
        "--max-filesize",
        "--context",
        "--sort",
        "--sortr",
        "--ignore-file",
        "--config",
        "--pre",
        "--path-separator",
    }
)
_DEFAULT_TEMP_TEXT_FLAGS: dict[str, list[str]] = {
    "git": ["-m", "--message", "--grep", "-S", "-G"],
    "gh": ["-t", "--title", "-b", "--body", "-n", "--notes"],
}


def resolve_spec_dir(
    spec_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve canonical spec directory (explicit -> env var -> local -> repo)."""
    effective_env = os.environ if env is None else env
    if spec_dir is not None and str(spec_dir).strip():
        return Path(spec_dir).expanduser().resolve()

    from_env = effective_env.get("HOA_DSV41F_ENHANCE_SPEC_DIR", "").strip()
    if from_env:
        return Path(from_env).expanduser().resolve()

    here = Path(__file__).resolve().parent
    local_spec = here / "spec"
    if (local_spec / "rules.json").is_file():
        return local_spec

    repo_spec = here.parent.parent / "spec"
    return repo_spec


def load_rules(
    spec_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load and cache canonical spec/rules.json."""
    resolved = resolve_spec_dir(spec_dir, env)
    cached = _SPEC_CACHE.get(resolved)
    if cached is not None:
        return cached
    rules_path = resolved / "rules.json"
    parsed: dict[str, Any] = json.loads(rules_path.read_text(encoding="utf-8"))
    _SPEC_CACHE[resolved] = parsed
    return parsed


def load_spec_text(
    rel_path: str,
    spec_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Load and cache a UTF-8 prompt fragment relative to the spec directory."""
    resolved = resolve_spec_dir(spec_dir, env)
    full_path = (resolved / rel_path).resolve()
    cached = _TEXT_CACHE.get(full_path)
    if cached is not None:
        return cached
    text = full_path.read_text(encoding="utf-8").strip()
    _TEXT_CACHE[full_path] = text
    return text


def _parse_model_reference(raw_model_id: str, tag_suffixes: set[str]) -> tuple[str, str, str]:
    """Split a lowercased model string into (slash_prefix, colon_prefix, candidate)."""
    trimmed = raw_model_id.strip().lower()
    if not trimmed:
        return "", "", ""

    slash_parts = [part for part in trimmed.split("/") if part]
    slash_prefix = "/".join(slash_parts[:-1]) if len(slash_parts) > 1 else ""
    tail = slash_parts[-1] if slash_parts else trimmed

    if ":" not in tail:
        return slash_prefix, "", tail

    colon_parts = [part for part in tail.split(":") if part]
    if not colon_parts:
        return slash_prefix, "", ""

    while len(colon_parts) > 1 and colon_parts[-1] in tag_suffixes:
        colon_parts.pop()
    candidate = colon_parts[-1]
    colon_prefix = ":".join(colon_parts[:-1]) if len(colon_parts) > 1 else ""
    return slash_prefix, colon_prefix, candidate


def normalize_model_candidate(raw_model_id: str, tag_suffixes: set[str]) -> str:
    """Normalize a model ID by stripping provider prefixes and route tag suffixes."""
    return _parse_model_reference(raw_model_id, tag_suffixes)[2]


def is_dsv41f_model(
    model_id: str | None,
    provider_id: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> bool:
    """Return True iff the active model matches DeepSeek V4.1 Flash."""
    effective_env = os.environ if env is None else env

    # Check default kill-switch BEFORE loading/validating spec/rules.json so a
    # broken or missing spec never blocks the emergency disable switch.
    default_disable_raw = effective_env.get(_DEFAULT_DISABLE_VAR, "")
    if (
        isinstance(default_disable_raw, str)
        and default_disable_raw.strip().lower() in _DEFAULT_TRUTHY_VALUES
    ):
        return False

    rules = load_rules(spec_dir, effective_env)

    disable_raw = effective_env.get(rules["env"]["disableVar"], "")
    if isinstance(disable_raw, str) and disable_raw.strip().lower() in rules["env"]["truthyValues"]:
        return False

    if not isinstance(model_id, str) or not model_id.strip():
        return False

    raw_lower = model_id.strip().lower()
    provider_lower = provider_id.strip().lower() if isinstance(provider_id, str) else ""
    tag_suffixes = set(rules["model"]["tagSuffixes"])
    slash_prefix, colon_prefix, candidate = _parse_model_reference(raw_lower, tag_suffixes)

    extra_raw = effective_env.get(rules["env"]["extraModelsVar"], "")
    if isinstance(extra_raw, str) and extra_raw.strip():
        combined = f"{provider_lower}/{raw_lower}" if provider_lower else raw_lower
        for pattern in (p.strip().lower() for p in extra_raw.split(",") if p.strip()):
            if pattern in raw_lower or pattern in candidate or pattern in combined:
                return True

    if not candidate:
        return False

    if re.search(rules["model"]["primaryPattern"], candidate, flags=re.ASCII):
        return True

    provider_re = re.compile(rules["model"]["providerPattern"], flags=re.ASCII)
    has_deepseek_provider = (
        (bool(provider_lower) and bool(provider_re.search(provider_lower)))
        or (bool(slash_prefix) and bool(provider_re.search(slash_prefix)))
        or (bool(colon_prefix) and bool(provider_re.search(colon_prefix)))
    )

    if has_deepseek_provider and re.search(
        rules["model"]["providerScopedPattern"], candidate, flags=re.ASCII
    ):
        return True

    return False


def detect_workspace_stacks(
    cwd: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> list[str]:
    """Detect stack overlay IDs from marker files in cwd."""
    effective_env = os.environ if env is None else env
    rules = load_rules(spec_dir, effective_env)
    if cwd is None or not str(cwd).strip():
        return []

    try:
        entries = os.listdir(cwd)
    except OSError:
        return []

    entry_set = set(entries)
    lower_entries = [name.lower() for name in entries]
    matched: list[str] = []

    for stack in rules["prompt"]["stacks"]:
        has_marker = any(marker in entry_set for marker in stack.get("markers", []))
        has_glob_suffix = not has_marker and any(
            entry.endswith(suffix.lower())
            for suffix in stack.get("globSuffixes", [])
            for entry in lower_entries
        )
        if has_marker or has_glob_suffix:
            matched.append(stack["id"])

    return matched


def build_prompt_addon(
    cwd: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> str:
    """Build the concise dynamic system prompt addon for DSv4.1F sessions."""
    effective_env = os.environ if env is None else env
    rules = load_rules(spec_dir, effective_env)
    sections = [load_spec_text(rules["prompt"]["coreFile"], spec_dir, effective_env)]

    stack_ids = set(detect_workspace_stacks(cwd, env=effective_env, spec_dir=spec_dir))
    for stack in rules["prompt"]["stacks"]:
        if stack["id"] in stack_ids:
            overlay = load_spec_text(stack["file"], spec_dir, effective_env)
            if overlay:
                sections.append(overlay)

    return "\n\n".join(sections)


def _match_operator(command: str, pos: int) -> str | None:
    for op in _START_OPERATORS:
        if command.startswith(op, pos):
            return op
    return None


def parse_shell_quotes(command: str, *, powershell: bool = False) -> list[dict[str, Any]]:
    """Quote-aware POSIX-like shell lexer / state machine mirroring core/lexer.mjs."""
    if not isinstance(command, str) or not command:
        return []

    force_powershell = bool(powershell)
    length = len(command)
    tokens: list[dict[str, Any]] = []
    pending_heredocs: list[tuple[str, bool, dict[str, Any]]] = []
    expect_heredoc_delim: bool | None = None
    stage_is_powershell = force_powershell
    stage_command_seen = False
    i = 0

    while i < length:
        ch = command[i]

        if ch in (" ", "\t", "\r"):
            i += 1
            continue

        # Skip top-level POSIX backslash line continuations (`\` + LF or CRLF).
        if not force_powershell and ch == "\\" and i + 1 < length:
            if command[i + 1] == "\n":
                i += 2
                continue
            if command[i + 1] == "\r" and i + 2 < length and command[i + 2] == "\n":
                i += 3
                continue

        if ch == "#":
            while i < length and command[i] != "\n":
                i += 1
            continue

        if ch == "\n":
            nl_start = i
            i += 1
            expect_heredoc_delim = None
            stage_is_powershell = force_powershell
            stage_command_seen = False
            if pending_heredocs:
                queued = pending_heredocs[:]
                pending_heredocs.clear()
                for delim, strip_tabs, placeholder in queued:
                    body_start = i
                    body_lines: list[str] = []
                    while i < length:
                        line_start = i
                        nl = command.find("\n", i)
                        if nl == -1:
                            nl = length
                        raw_line = command[line_start:nl].rstrip("\r")
                        i = nl + 1 if nl < length else length
                        cmp_line = raw_line.lstrip("\t") if strip_tabs else raw_line
                        if cmp_line == delim:
                            break
                        body_lines.append(raw_line)
                    body = "\n".join(body_lines)
                    placeholder["text"] = body
                    placeholder["value"] = body
                    placeholder["start"] = body_start
                    placeholder["end"] = i
            tokens.append(
                {
                    "kind": "operator",
                    "text": "\n",
                    "value": "\n",
                    "start": nl_start,
                    "end": nl_start + 1,
                    "spans": [],
                }
            )
            continue

        op = _match_operator(command, i)
        if op is not None:
            tokens.append(
                {
                    "kind": "operator",
                    "text": op,
                    "value": op,
                    "start": i,
                    "end": i + len(op),
                    "spans": [],
                }
            )
            if op in ("<<", "<<-"):
                expect_heredoc_delim = op == "<<-"
            else:
                expect_heredoc_delim = None
            if op in _STAGE_BOUNDARY_OPS:
                stage_is_powershell = force_powershell
                stage_command_seen = False
            i += len(op)
            continue

        word_start = i
        spans: list[dict[str, Any]] = []
        word_parts: list[str] = []

        while i < length:
            c = command[i]
            if c in _WORD_STOP_CHARS:
                break

            if c == "'":
                span_start = i
                i += 1
                inner_start = i
                while i < length and command[i] != "'":
                    i += 1
                raw = command[inner_start:i]
                if i < length and command[i] == "'":
                    i += 1
                spans.append(
                    {
                        "quote": "single",
                        "raw": raw,
                        "value": raw,
                        "start": span_start,
                        "end": i,
                        "hasUnescapedBacktick": False,
                        "hasUnescapedCommandSub": False,
                    }
                )
                word_parts.append(raw)
                continue

            if c == '"':
                span_start = i
                i += 1
                inner_start = i
                span_chars: list[str] = []
                has_backtick = False
                has_command_sub = False

                while i < length and command[i] != '"':
                    cur = command[i]
                    if force_powershell:
                        if cur == "`":
                            if i + 1 < length:
                                span_chars.append(command[i + 1])
                                i += 2
                            else:
                                span_chars.append(cur)
                                i += 1
                            continue
                        if cur == "$" and i + 1 < length and command[i + 1] == "(":
                            if i + 2 < length and command[i + 2] == "(":
                                span_chars.append("$((")
                                i += 3
                                continue
                            has_command_sub = True
                            span_chars.append(cur)
                            i += 1
                            continue
                        span_chars.append(cur)
                        i += 1
                        continue

                    if cur == "\\" and i + 1 < length:
                        nxt = command[i + 1]
                        if nxt in ('"', "\\", "`", "$"):
                            span_chars.append(nxt)
                            i += 2
                            continue
                        if nxt == "\n":
                            i += 2
                            continue
                        if nxt == "\r" and i + 2 < length and command[i + 2] == "\n":
                            i += 3
                            continue
                        span_chars.append(cur + nxt)
                        i += 2
                        continue
                    if cur == "`":
                        if stage_is_powershell:
                            if i + 1 < length and command[i + 1] == "$":
                                span_chars.append("`$")
                                i += 2
                                continue
                            span_chars.append(cur)
                            i += 1
                            continue
                        has_backtick = True
                        span_chars.append(cur)
                        i += 1
                        continue
                    if cur == "$" and i + 1 < length and command[i + 1] == "(":
                        if i + 2 < length and command[i + 2] == "(":
                            span_chars.append("$((")
                            i += 3
                            continue
                        has_command_sub = True
                        span_chars.append(cur)
                        i += 1
                        continue
                    span_chars.append(cur)
                    i += 1

                raw = command[inner_start:i]
                if i < length and command[i] == '"':
                    i += 1
                span_val = "".join(span_chars)
                spans.append(
                    {
                        "quote": "double",
                        "raw": raw,
                        "value": span_val,
                        "start": span_start,
                        "end": i,
                        "hasUnescapedBacktick": has_backtick,
                        "hasUnescapedCommandSub": has_command_sub,
                    }
                )
                word_parts.append(span_val)
                continue

            span_start = i
            span_chars = []
            has_backtick = False
            has_command_sub = False

            while i < length:
                cur = command[i]
                if cur in _WORD_STOP_CHARS or cur in ("'", '"'):
                    break
                if force_powershell:
                    if cur == "`" and i + 1 < length:
                        span_chars.append(command[i + 1])
                        i += 2
                        continue
                    if cur == "$" and i + 1 < length and command[i + 1] == "(":
                        if i + 2 < length and command[i + 2] == "(":
                            span_chars.append("$((")
                            i += 3
                            continue
                        has_command_sub = True
                    span_chars.append(cur)
                    i += 1
                    continue
                if cur == "\\" and i + 1 < length:
                    nxt = command[i + 1]
                    if nxt == "\n":
                        i += 2
                        continue
                    if nxt == "\r" and i + 2 < length and command[i + 2] == "\n":
                        i += 3
                        continue
                    span_chars.append(nxt)
                    i += 2
                    continue
                if cur == "`":
                    if not stage_is_powershell:
                        has_backtick = True
                elif cur == "$" and i + 1 < length and command[i + 1] == "(":
                    if i + 2 < length and command[i + 2] == "(":
                        span_chars.append("$((")
                        i += 3
                        continue
                    has_command_sub = True
                span_chars.append(cur)
                i += 1

            raw = command[span_start:i]
            if raw:
                span_val = "".join(span_chars)
                spans.append(
                    {
                        "quote": "none",
                        "raw": raw,
                        "value": span_val,
                        "start": span_start,
                        "end": i,
                        "hasUnescapedBacktick": has_backtick,
                        "hasUnescapedCommandSub": has_command_sub,
                    }
                )
                word_parts.append(span_val)

        if not spans:
            continue

        word_value = "".join(word_parts)
        tokens.append(
            {
                "kind": "word",
                "text": command[word_start:i],
                "value": word_value,
                "start": word_start,
                "end": i,
                "spans": spans,
            }
        )

        if expect_heredoc_delim is not None:
            placeholder: dict[str, Any] = {
                "kind": "heredoc",
                "text": "",
                "value": "",
                "start": i,
                "end": i,
                "spans": [],
            }
            tokens.append(placeholder)
            pending_heredocs.append((word_value, expect_heredoc_delim, placeholder))
            expect_heredoc_delim = None
        elif (
            not stage_command_seen
            and not force_powershell
            and not _ENV_ASSIGN_RE.match(word_value)
        ):
            base = _command_basename(word_value)
            if base not in _LEXER_WRAPPER_COMMANDS:
                stage_command_seen = True
                if base in _POWERSHELL_COMMANDS:
                    stage_is_powershell = True

    if pending_heredocs:
        unfilled_ids = {id(item[2]) for item in pending_heredocs}
        return [tok for tok in tokens if id(tok) not in unfilled_ids]

    return tokens


def _normalize_tool_name(tool_name: str) -> str:
    trimmed = tool_name.strip().lower()
    last_sep = max(trimmed.rfind(":"), trimmed.rfind("/"))
    return trimmed[last_sep + 1 :] if last_sep >= 0 else trimmed


def _command_basename(raw: str) -> str:
    normalized = raw.replace("\\", "/")
    base = normalized[normalized.rfind("/") + 1 :].lower()
    return base[:-4] if base.endswith(".exe") else base


def _extract_command_string(args: Any, command_arg_keys: list[str]) -> str:
    if isinstance(args, str):
        trimmed = args.strip()
        if trimmed.startswith("{"):
            try:
                parsed = json.loads(trimmed)
                if isinstance(parsed, dict):
                    return _extract_command_string(parsed, command_arg_keys)
            except json.JSONDecodeError:
                pass
        return args

    if isinstance(args, Mapping):
        for key in command_arg_keys:
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                return val

    return ""


def _split_pipelines(tokens: list[dict[str, Any]]) -> list[list[list[dict[str, Any]]]]:
    pipelines: list[list[list[dict[str, Any]]]] = []
    current_pipeline: list[list[dict[str, Any]]] = []
    current_stage: list[dict[str, Any]] = []
    expect_pipe_stage = False

    for tok in tokens:
        if tok["kind"] == "operator" and tok["text"] == "\n":
            if expect_pipe_stage:
                continue
            if current_stage:
                current_pipeline.append(current_stage)
                current_stage = []
            if current_pipeline:
                pipelines.append(current_pipeline)
                current_pipeline = []
            continue

        if tok["kind"] == "operator" and tok["text"] in _PIPELINE_SPLIT_OPS:
            expect_pipe_stage = False
            if current_stage:
                current_pipeline.append(current_stage)
                current_stage = []
            if current_pipeline:
                pipelines.append(current_pipeline)
                current_pipeline = []
            continue

        if tok["kind"] == "operator" and tok["text"] == "|":
            if current_stage:
                current_pipeline.append(current_stage)
                current_stage = []
            expect_pipe_stage = True
            continue

        expect_pipe_stage = False
        current_stage.append(tok)

    if current_stage:
        current_pipeline.append(current_stage)
    if current_pipeline:
        pipelines.append(current_pipeline)
    return pipelines


def _analyze_stage(
    stage_tokens: list[dict[str, Any]],
    wrapper_commands: set[str],
) -> dict[str, Any]:
    words: list[dict[str, Any]] = []
    stdout_redirect_targets: list[str] = []
    all_redirect_targets: list[str] = []
    heredoc_bodies: list[str] = []
    has_stderr_to_stdout = False
    has_heredoc = False

    idx = 0
    while idx < len(stage_tokens):
        tok = stage_tokens[idx]
        if tok["kind"] == "heredoc":
            heredoc_bodies.append(tok["value"])
            idx += 1
            continue
        if tok["kind"] == "operator":
            text = tok["text"]
            if text in ("2>&1", "&>", "&>>"):
                has_stderr_to_stdout = True
            if text in ("<<", "<<-"):
                has_heredoc = True
                if idx + 1 < len(stage_tokens) and stage_tokens[idx + 1]["kind"] == "word":
                    idx += 2
                    continue
            elif text in _ALL_REDIRECT_OPS:
                if idx + 1 < len(stage_tokens) and stage_tokens[idx + 1]["kind"] == "word":
                    target = stage_tokens[idx + 1]["value"]
                    all_redirect_targets.append(target)
                    if text in _STDOUT_REDIRECT_OPS:
                        stdout_redirect_targets.append(target)
                    idx += 2
                    continue
            idx += 1
            continue
        words.append(tok)
        idx += 1

    cmd_index = 0
    while cmd_index < len(words):
        w = words[cmd_index]["value"]
        if _ENV_ASSIGN_RE.match(w):
            cmd_index += 1
            continue
        base = _command_basename(w)
        if base in wrapper_commands:
            cmd_index += 1
            while cmd_index < len(words) and words[cmd_index]["value"].startswith("-"):
                cmd_index += 1
            continue
        break

    raw_cmd = _command_basename(words[cmd_index]["value"]) if cmd_index < len(words) else ""
    effective_cmd = raw_cmd
    arg_start = cmd_index + 1

    if raw_cmd == "uv" and arg_start < len(words) and words[arg_start]["value"] == "run":
        probe = arg_start + 1
        while probe < len(words) and words[probe]["value"].startswith("-"):
            flag = words[probe]["value"]
            probe += 1
            if flag in ("--project", "--with", "--python", "--directory") and probe < len(words):
                probe += 1
        if probe < len(words):
            effective_cmd = _command_basename(words[probe]["value"])
            arg_start = probe + 1

    subcommand = ""
    subcommand_index = -1
    sub_idx = arg_start
    while sub_idx < len(words):
        val = words[sub_idx]["value"]
        if val.startswith("-"):
            if (
                effective_cmd == "git"
                and val in _GIT_FLAGS_WITH_VALUE
                and sub_idx + 1 < len(words)
            ):
                sub_idx += 2
                continue
            sub_idx += 1
            continue
        subcommand = val.lower()
        subcommand_index = sub_idx
        break

    return {
        "words": words,
        "rawCmd": raw_cmd,
        "cmdName": effective_cmd,
        "argStart": arg_start,
        "subcommand": subcommand,
        "subcommandIndex": subcommand_index,
        "stdoutRedirectTargets": stdout_redirect_targets,
        "allRedirectTargets": all_redirect_targets,
        "heredocBodies": heredoc_bodies,
        "hasStderrToStdout": has_stderr_to_stdout,
        "hasHeredoc": has_heredoc,
    }


def _is_null_target(target: str, null_targets: set[str]) -> bool:
    return target.strip().lower() in null_targets


def _contains_hardcoded_temp_path(value: str, prefix: str) -> bool:
    clean = value.strip()
    bare = prefix[:-1] if prefix.endswith("/") else prefix
    if clean == bare or clean.startswith(prefix):
        return True
    if f"={prefix}" in clean or clean.endswith(f"={bare}"):
        return True
    return False


def _extract_inline_scripts(
    stage: dict[str, Any],
    inline_flags: set[str],
) -> tuple[bool, list[str]]:
    payloads = list(stage["heredocBodies"])
    has_inline_flag = False
    words = stage["words"]
    idx = stage["argStart"]
    while idx < len(words):
        val = words[idx]["value"]
        if val in inline_flags:
            has_inline_flag = True
            if idx + 1 < len(words):
                payloads.append(words[idx + 1]["value"])
                idx += 2
                continue
        else:
            for flag in inline_flags:
                if val.startswith(f"{flag}="):
                    has_inline_flag = True
                    payloads.append(val[len(flag) + 1 :])
        idx += 1
    return has_inline_flag, payloads


def _search_args_have_temp_path(
    words: list[dict[str, Any]],
    start_idx: int,
    temp_prefix: str,
) -> bool:
    saw_explicit_pattern = False
    consumed_positional_pattern = False
    after_double_dash = False

    idx = start_idx
    while idx < len(words):
        val = words[idx]["value"]
        if not after_double_dash:
            if val == "--":
                after_double_dash = True
                idx += 1
                continue
            if val in ("-e", "--regexp"):
                saw_explicit_pattern = True
                idx += 2
                continue
            if val.startswith("--regexp=") or (val.startswith("-e") and len(val) > 2):
                saw_explicit_pattern = True
                idx += 1
                continue
            if val in ("-f", "--file"):
                saw_explicit_pattern = True
                if idx + 1 < len(words):
                    if _contains_hardcoded_temp_path(words[idx + 1]["value"], temp_prefix):
                        return True
                    idx += 2
                    continue
                idx += 1
                continue
            if val.startswith("--file="):
                saw_explicit_pattern = True
                if _contains_hardcoded_temp_path(val, temp_prefix):
                    return True
                idx += 1
                continue
            if val.startswith("-f") and len(val) > 2:
                saw_explicit_pattern = True
                if _contains_hardcoded_temp_path(val[2:], temp_prefix):
                    return True
                idx += 1
                continue
            if val.startswith("-"):
                if _contains_hardcoded_temp_path(val, temp_prefix):
                    return True
                if val in _SEARCH_VALUE_FLAGS and idx + 1 < len(words):
                    if _contains_hardcoded_temp_path(words[idx + 1]["value"], temp_prefix):
                        return True
                    idx += 2
                    continue
                idx += 1
                continue

        if not saw_explicit_pattern and not consumed_positional_pattern:
            consumed_positional_pattern = True
            idx += 1
            continue
        if _contains_hardcoded_temp_path(val, temp_prefix):
            return True
        idx += 1

    return False


def _stage_has_disallowed_temp_path(
    stage: dict[str, Any],
    temp_prefix: str,
    temp_exempt_cmds: set[str],
    temp_exempt_sub: Mapping[str, list[str]],
    temp_text_flags: Mapping[str, list[str]],
) -> bool:
    words = stage["words"]
    arg_start = stage["argStart"]

    for idx in range(min(arg_start, len(words))):
        if _contains_hardcoded_temp_path(words[idx]["value"], temp_prefix):
            return True

    cmd_name = stage["cmdName"]
    if cmd_name in temp_exempt_cmds:
        return _search_args_have_temp_path(words, arg_start, temp_prefix)

    exempt_subs = temp_exempt_sub.get(cmd_name, [])
    sub_idx = stage["subcommandIndex"]
    if stage["subcommand"] in exempt_subs and sub_idx >= 0:
        for idx in range(arg_start, sub_idx):
            if _contains_hardcoded_temp_path(words[idx]["value"], temp_prefix):
                return True
        if cmd_name == "git" and stage["subcommand"] == "grep":
            return _search_args_have_temp_path(words, sub_idx + 1, temp_prefix)

        flag_list = temp_text_flags.get(cmd_name, _DEFAULT_TEMP_TEXT_FLAGS.get(cmd_name, []))
        flag_set = set(flag_list)
        short_flags = [f for f in flag_list if len(f) == 2 and f.startswith("-")]
        long_flags = [f for f in flag_list if f.startswith("--")]

        idx = sub_idx + 1
        while idx < len(words):
            val = words[idx]["value"]
            if val in flag_set:
                idx += 2
                continue
            if any(val.startswith(f"{flag}=") for flag in long_flags):
                idx += 1
                continue
            if any(val.startswith(flag) and len(val) > 2 for flag in short_flags):
                idx += 1
                continue
            if _contains_hardcoded_temp_path(val, temp_prefix):
                return True
            idx += 1
        return False

    for idx in range(arg_start, len(words)):
        if _contains_hardcoded_temp_path(words[idx]["value"], temp_prefix):
            return True
    return False


def inspect_tool_call(
    tool_name: str,
    args: Any,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Deterministically inspect a shell tool call for L27, L28, and L34 violations."""
    if not isinstance(tool_name, str) or not tool_name.strip():
        return {"action": "allow"}

    effective_env = os.environ if env is None else env
    default_disable_raw = effective_env.get(_DEFAULT_DISABLE_VAR, "")
    if (
        isinstance(default_disable_raw, str)
        and default_disable_raw.strip().lower() in _DEFAULT_TRUTHY_VALUES
    ):
        return {"action": "allow"}

    rules = load_rules(spec_dir, effective_env)
    disable_raw = effective_env.get(rules["env"]["disableVar"], "")
    if isinstance(disable_raw, str) and disable_raw.strip().lower() in rules["env"]["truthyValues"]:
        return {"action": "allow"}

    guard_cfg = rules["guard"]
    normalized_tool = _normalize_tool_name(tool_name)
    shell_tools = set(guard_cfg["shellTools"])
    if normalized_tool not in shell_tools:
        return {"action": "allow"}

    command = _extract_command_string(args, guard_cfg["commandArgKeys"])
    if not command or not command.strip():
        return {"action": "allow"}

    is_powershell_tool = normalized_tool in _POWERSHELL_COMMANDS
    tokens = parse_shell_quotes(command, powershell=is_powershell_tool)
    pipelines = _split_pipelines(tokens)

    null_targets = set(guard_cfg["nullTargets"])
    wrapper_commands = set(guard_cfg["wrapperCommands"])

    l27 = guard_cfg["rules"]["L27"]
    file_write_commands = set(l27["fileWriteCommands"])
    tee_commands = set(l27["teeCommands"])
    script_runners = set(l27["scriptRunners"])
    script_inline_flags = set(l27["scriptInlineFlags"])
    script_write_res = [
        re.compile(p, re.IGNORECASE | re.ASCII) for p in l27["scriptWritePatterns"]
    ]

    l28 = guard_cfg["rules"]["L28"]
    temp_prefix = l28["tempPathPrefix"]
    temp_exempt_cmds = set(l28["tempPathExemptCommands"])
    temp_exempt_sub = l28["tempPathExemptSubcommands"]
    temp_text_flags = l28.get("tempPathTextFlags", _DEFAULT_TEMP_TEXT_FLAGS)
    pipe_consumers = set(l28["pipeTruncationConsumers"])
    build_test_cmds = set(l28["buildTestCommands"])

    l34 = guard_cfg["rules"]["L34"]
    cli_commands = set(l34["cliCommands"])
    cli_subcommands = l34["cliSubcommands"]

    analyzed_pipelines = [
        [_analyze_stage(stage, wrapper_commands) for stage in pipeline]
        for pipeline in pipelines
    ]

    # Rule L27: Heredoc / redirection file writes & inline script file writers.
    for stages in analyzed_pipelines:
        for s_idx, stage in enumerate(stages):
            if stage["cmdName"] in file_write_commands:
                if any(
                    not _is_null_target(target, null_targets)
                    for target in stage["stdoutRedirectTargets"]
                ):
                    return {"action": "block", "ruleId": "L27", "reason": l27["message"]}

                if stage["cmdName"] == "cat" and stage["hasHeredoc"]:
                    for downstream in stages[s_idx + 1 :]:
                        if downstream["cmdName"] in tee_commands:
                            tee_targets = [
                                w["value"]
                                for w in downstream["words"][downstream["argStart"] :]
                                if not w["value"].startswith("-")
                            ]
                            if any(not _is_null_target(t, null_targets) for t in tee_targets):
                                return {
                                    "action": "block",
                                    "ruleId": "L27",
                                    "reason": l27["message"],
                                }

            if stage["cmdName"] in script_runners:
                has_inline_flag, payloads = _extract_inline_scripts(stage, script_inline_flags)
                if stage["hasHeredoc"] or has_inline_flag:
                    writes_via_code = any(
                        rx.search(code) for code in payloads for rx in script_write_res
                    )
                    writes_via_redirect = any(
                        not _is_null_target(target, null_targets)
                        for target in stage["stdoutRedirectTargets"]
                    )
                    if writes_via_code or writes_via_redirect:
                        return {"action": "block", "ruleId": "L27", "reason": l27["message"]}

    # Rule L28: Hardcoded /tmp/ paths & exit-code-hiding pipes.
    for stages in analyzed_pipelines:
        for stage in stages:
            if any(
                _contains_hardcoded_temp_path(t, temp_prefix)
                for t in stage["allRedirectTargets"]
            ):
                return {"action": "block", "ruleId": "L28", "reason": l28["tempPathMessage"]}

            if _stage_has_disallowed_temp_path(
                stage, temp_prefix, temp_exempt_cmds, temp_exempt_sub, temp_text_flags
            ):
                return {
                    "action": "block",
                    "ruleId": "L28",
                    "reason": l28["tempPathMessage"],
                }

            if stage["cmdName"] in script_runners:
                _, payloads = _extract_inline_scripts(stage, script_inline_flags)
                if any(
                    f"'{temp_prefix}" in code or f'"{temp_prefix}' in code
                    for code in payloads
                ):
                    return {
                        "action": "block",
                        "ruleId": "L28",
                        "reason": l28["tempPathMessage"],
                    }

        if len(stages) >= 2:
            for j in range(1, len(stages)):
                if stages[j]["cmdName"] not in pipe_consumers:
                    continue
                for i in range(j):
                    producer = stages[i]
                    if (
                        producer["hasStderrToStdout"]
                        or producer["cmdName"] in build_test_cmds
                        or producer["rawCmd"] in build_test_cmds
                    ):
                        return {
                            "action": "block",
                            "ruleId": "L28",
                            "reason": l28["pipeTruncationMessage"],
                        }

    # Rule L34: Double-quoted unescaped backticks or $(...) in CLI arguments.
    for stages in analyzed_pipelines:
        for stage in stages:
            allowed_subs = cli_subcommands.get(stage["cmdName"], [])
            matches_cli = (
                stage["cmdName"] in cli_commands or stage["subcommand"] in allowed_subs
            )
            if not matches_cli:
                continue
            for word in stage["words"]:
                for span in word["spans"]:
                    if span["quote"] == "double" and (
                        span["hasUnescapedBacktick"] or span["hasUnescapedCommandSub"]
                    ):
                        return {"action": "block", "ruleId": "L34", "reason": l34["message"]}

    return {"action": "allow"}
