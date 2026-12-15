"""Pipeline/stage analysis and script/argument inspection helpers for Hermes guard.py."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from .lexer import command_basename

_PIPELINE_SPLIT_OPS = frozenset({";", "&&", "||", "&", "\n"})
_STDOUT_REDIRECT_OPS = frozenset({">", ">>", "1>", "1>>", "&>", "&>>"})
_ALL_REDIRECT_OPS = frozenset({">", ">>", "1>", "1>>", "2>", "2>>", "&>", "&>>", "<"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_FLAGS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_GO_FLAGS_WITH_VALUE = frozenset({"-C"})
ASCII_WHITESPACE = " \t\r\n"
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
DEFAULT_TEMP_TEXT_FLAGS: dict[str, list[str]] = {
    "git": ["-m", "--message", "--grep", "-S", "-G"],
    "gh": ["-t", "--title", "-b", "--body", "-n", "--notes"],
}


def strip_ascii(value: str) -> str:
    return value.strip(ASCII_WHITESPACE)


def normalize_tool_name(tool_name: str) -> str:
    trimmed = strip_ascii(tool_name).lower()
    last_sep = max(trimmed.rfind(":"), trimmed.rfind("/"))
    return trimmed[last_sep + 1 :] if last_sep >= 0 else trimmed


def extract_command_string(args: Any, command_arg_keys: list[str]) -> str:
    if isinstance(args, str):
        trimmed = strip_ascii(args)
        if trimmed.startswith("{"):
            try:
                parsed = json.loads(trimmed)
                if isinstance(parsed, dict):
                    return extract_command_string(parsed, command_arg_keys)
            except json.JSONDecodeError:
                pass
        return args

    if isinstance(args, Mapping):
        for key in command_arg_keys:
            val = args.get(key)
            if isinstance(val, str) and strip_ascii(val):
                return val

    return ""


def split_pipelines(tokens: list[dict[str, Any]]) -> list[list[list[dict[str, Any]]]]:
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


def analyze_stage(
    stage_tokens: list[dict[str, Any]],
    wrapper_commands: set[str],
) -> dict[str, Any]:
    words: list[dict[str, Any]] = []
    stdout_redirect_targets: list[dict[str, Any]] = []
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
                    target_token = stage_tokens[idx + 1]
                    all_redirect_targets.append(target_token["value"])
                    if text in _STDOUT_REDIRECT_OPS:
                        stdout_redirect_targets.append(target_token)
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
        base = command_basename(w)
        if base in wrapper_commands:
            cmd_index += 1
            while cmd_index < len(words) and words[cmd_index]["value"].startswith("-"):
                cmd_index += 1
            continue
        break

    raw_cmd = command_basename(words[cmd_index]["value"]) if cmd_index < len(words) else ""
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
            effective_cmd = command_basename(words[probe]["value"])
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
            if (
                effective_cmd == "go"
                and val in _GO_FLAGS_WITH_VALUE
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


def _is_unquoted_null_target_token(target: Any) -> bool:
    if not isinstance(target, Mapping):
        return False
    spans = target.get("spans")
    if not isinstance(spans, list) or not spans:
        return False
    return all(
        span.get("quote") == "none" and span.get("raw") == span.get("value")
        for span in spans
    )


def is_null_target(
    target: str | Mapping[str, Any],
    null_targets: set[str],
    unquoted_null_targets: set[str] | None = None,
) -> bool:
    value = target if isinstance(target, str) else target["value"]
    normalized = strip_ascii(value).lower()
    if normalized in null_targets:
        return True
    if unquoted_null_targets and normalized in unquoted_null_targets:
        return _is_unquoted_null_target_token(target)
    return False


def contains_hardcoded_temp_path(value: str, prefix: str) -> bool:
    clean = strip_ascii(value)
    bare = prefix[:-1] if prefix.endswith("/") else prefix
    if clean == bare or clean.startswith(prefix):
        return True
    if f"={prefix}" in clean or clean.endswith(f"={bare}"):
        return True
    return False


def extract_inline_scripts(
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


def search_args_have_temp_path(
    words: list[dict[str, Any]],
    start_idx: int,
    temp_prefix: str,
) -> bool:
    saw_explicit_pattern = False
    consumed_positional_pattern = False
    after_double_dash = False

    scan_idx = start_idx
    while scan_idx < len(words):
        val = words[scan_idx]["value"]
        if val == "--":
            break
        if val == "--files":
            saw_explicit_pattern = True
            break
        if val in ("-e", "--regexp", "-f", "--file"):
            saw_explicit_pattern = True
            scan_idx += 2
            continue
        if (
            val.startswith("--regexp=")
            or (val.startswith("-e") and len(val) > 2)
            or val.startswith("--file=")
            or (val.startswith("-f") and len(val) > 2)
        ):
            saw_explicit_pattern = True
            scan_idx += 1
            continue
        if val in _SEARCH_VALUE_FLAGS:
            scan_idx += 2
            continue
        scan_idx += 1

    idx = start_idx
    while idx < len(words):
        val = words[idx]["value"]
        if not after_double_dash:
            if val == "--":
                after_double_dash = True
                idx += 1
                continue
            if val == "--files":
                saw_explicit_pattern = True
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
                    if contains_hardcoded_temp_path(words[idx + 1]["value"], temp_prefix):
                        return True
                    idx += 2
                    continue
                idx += 1
                continue
            if val.startswith("--file="):
                saw_explicit_pattern = True
                if contains_hardcoded_temp_path(val, temp_prefix):
                    return True
                idx += 1
                continue
            if val.startswith("-f") and len(val) > 2:
                saw_explicit_pattern = True
                if contains_hardcoded_temp_path(val[2:], temp_prefix):
                    return True
                idx += 1
                continue
            if val.startswith("-"):
                if contains_hardcoded_temp_path(val, temp_prefix):
                    return True
                if val in _SEARCH_VALUE_FLAGS and idx + 1 < len(words):
                    if contains_hardcoded_temp_path(words[idx + 1]["value"], temp_prefix):
                        return True
                    idx += 2
                    continue
                idx += 1
                continue

        if not saw_explicit_pattern and not consumed_positional_pattern:
            consumed_positional_pattern = True
            idx += 1
            continue
        if contains_hardcoded_temp_path(val, temp_prefix):
            return True
        idx += 1

    return False


def stage_has_disallowed_temp_path(
    stage: dict[str, Any],
    temp_prefix: str,
    temp_exempt_cmds: set[str],
    temp_exempt_sub: Mapping[str, list[str]],
    temp_text_flags: Mapping[str, list[str]],
) -> bool:
    words = stage["words"]
    arg_start = stage["argStart"]

    for idx in range(min(arg_start, len(words))):
        if contains_hardcoded_temp_path(words[idx]["value"], temp_prefix):
            return True

    cmd_name = stage["cmdName"]
    if cmd_name in temp_exempt_cmds:
        return search_args_have_temp_path(words, arg_start, temp_prefix)

    exempt_subs = temp_exempt_sub.get(cmd_name, [])
    sub_idx = stage["subcommandIndex"]
    if stage["subcommand"] in exempt_subs and sub_idx >= 0:
        for idx in range(arg_start, sub_idx):
            if contains_hardcoded_temp_path(words[idx]["value"], temp_prefix):
                return True
        if cmd_name == "git" and stage["subcommand"] == "grep":
            return search_args_have_temp_path(words, sub_idx + 1, temp_prefix)

        flag_list = temp_text_flags.get(cmd_name, DEFAULT_TEMP_TEXT_FLAGS.get(cmd_name, []))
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
            if contains_hardcoded_temp_path(val, temp_prefix):
                return True
            idx += 1
        return False

    for idx in range(arg_start, len(words)):
        if contains_hardcoded_temp_path(words[idx]["value"], temp_prefix):
            return True
    return False
