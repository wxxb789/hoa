"""Deterministic pre-tool shell guard mirroring core/guard.mjs (L27, L28, L34)."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .guard_helpers import (
    DEFAULT_TEMP_TEXT_FLAGS,
    analyze_stage,
    contains_hardcoded_temp_path,
    extract_command_string,
    extract_inline_scripts,
    is_null_target,
    normalize_tool_name,
    split_pipelines,
    stage_has_disallowed_temp_path,
    strip_ascii,
)
from .guard_scripts import (
    DEFAULT_BUILD_TEST_SUBCOMMANDS,
    PYTHON_RUNNERS,
    has_executable_write_call,
    is_build_test_producer,
)
from .lexer import parse_shell_quotes
from .model import DEFAULT_DISABLE_VAR, DEFAULT_TRUTHY_VALUES
from .spec import load_rules

_POWERSHELL_TOOLS = frozenset({"pwsh", "powershell"})
_CMD_TOOLS = frozenset({"cmd"})
_DEFAULT_CMD_NULL_TARGETS = ("nul",)
_DEFAULT_POWERSHELL_NULL_TARGETS = ("nul",)
_DEFAULT_POWERSHELL_UNQUOTED_NULL_TARGETS = ("$null",)


def inspect_tool_call(
    tool_name: str,
    args: Any,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Deterministically inspect a shell tool call for L27, L28, and L34 violations."""
    if not isinstance(tool_name, str) or not strip_ascii(tool_name):
        return {"action": "allow"}

    effective_env = os.environ if env is None else env
    default_disable_raw = effective_env.get(DEFAULT_DISABLE_VAR, "")
    if (
        isinstance(default_disable_raw, str)
        and strip_ascii(default_disable_raw).lower() in DEFAULT_TRUTHY_VALUES
    ):
        return {"action": "allow"}

    rules = load_rules(spec_dir, effective_env)
    disable_raw = effective_env.get(rules["env"]["disableVar"], "")
    if (
        isinstance(disable_raw, str)
        and strip_ascii(disable_raw).lower() in rules["env"]["truthyValues"]
    ):
        return {"action": "allow"}

    guard_cfg = rules["guard"]
    normalized_tool = normalize_tool_name(tool_name)
    shell_tools = set(guard_cfg["shellTools"])
    if normalized_tool not in shell_tools:
        return {"action": "allow"}

    command = extract_command_string(args, guard_cfg["commandArgKeys"])
    if not command or not strip_ascii(command):
        return {"action": "allow"}

    is_powershell_tool = normalized_tool in _POWERSHELL_TOOLS
    is_cmd_tool = normalized_tool in _CMD_TOOLS
    tokens = parse_shell_quotes(command, powershell=is_powershell_tool)
    pipelines = split_pipelines(tokens)

    null_targets: set[str] = set()
    unquoted_null_targets: set[str] = set()
    if is_powershell_tool:
        null_targets.update(
            guard_cfg.get("powershellNullTargets", _DEFAULT_POWERSHELL_NULL_TARGETS)
        )
        unquoted_null_targets.update(
            guard_cfg.get(
                "powershellUnquotedNullTargets",
                _DEFAULT_POWERSHELL_UNQUOTED_NULL_TARGETS,
            )
        )
    else:
        null_targets.update(guard_cfg["nullTargets"])
        if is_cmd_tool:
            null_targets.update(guard_cfg.get("cmdNullTargets", _DEFAULT_CMD_NULL_TARGETS))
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
    temp_text_flags = l28.get("tempPathTextFlags", DEFAULT_TEMP_TEXT_FLAGS)
    pipe_consumers = set(l28["pipeTruncationConsumers"])
    build_test_cmds = set(l28["buildTestCommands"])
    build_test_subcmds = l28.get("buildTestSubcommands", DEFAULT_BUILD_TEST_SUBCOMMANDS)

    l34 = guard_cfg["rules"]["L34"]
    cli_commands = set(l34["cliCommands"])
    cli_subcommands = l34["cliSubcommands"]

    analyzed_pipelines = [
        [analyze_stage(stage, wrapper_commands) for stage in pipeline]
        for pipeline in pipelines
    ]

    # Rule L27: Heredoc / redirection file writes & inline script file writers.
    for stages in analyzed_pipelines:
        for s_idx, stage in enumerate(stages):
            if stage["cmdName"] in file_write_commands:
                if any(
                    not is_null_target(target, null_targets, unquoted_null_targets)
                    for target in stage["stdoutRedirectTargets"]
                ):
                    return {"action": "block", "ruleId": "L27", "reason": l27["message"]}

                if stage["cmdName"] == "cat" and stage["hasHeredoc"]:
                    for downstream in stages[s_idx + 1 :]:
                        if downstream["cmdName"] in tee_commands:
                            tee_targets = [
                                w
                                for w in downstream["words"][downstream["argStart"] :]
                                if not w["value"].startswith("-")
                            ]
                            if any(
                                not is_null_target(t, null_targets, unquoted_null_targets)
                                for t in tee_targets
                            ):
                                return {
                                    "action": "block",
                                    "ruleId": "L27",
                                    "reason": l27["message"],
                                }

            if stage["cmdName"] in script_runners:
                has_inline_flag, payloads = extract_inline_scripts(stage, script_inline_flags)
                if stage["hasHeredoc"] or has_inline_flag:
                    is_python = stage["cmdName"] in PYTHON_RUNNERS
                    writes_via_code = any(
                        has_executable_write_call(code, script_write_res, is_python)
                        for code in payloads
                    )
                    writes_via_redirect = any(
                        not is_null_target(target, null_targets, unquoted_null_targets)
                        for target in stage["stdoutRedirectTargets"]
                    )
                    if writes_via_code or writes_via_redirect:
                        return {"action": "block", "ruleId": "L27", "reason": l27["message"]}

    # Rule L28: Hardcoded /tmp/ paths & exit-code-hiding pipes.
    for stages in analyzed_pipelines:
        for stage in stages:
            if any(
                contains_hardcoded_temp_path(t, temp_prefix)
                for t in stage["allRedirectTargets"]
            ):
                return {"action": "block", "ruleId": "L28", "reason": l28["tempPathMessage"]}

            if stage_has_disallowed_temp_path(
                stage, temp_prefix, temp_exempt_cmds, temp_exempt_sub, temp_text_flags
            ):
                return {
                    "action": "block",
                    "ruleId": "L28",
                    "reason": l28["tempPathMessage"],
                }

            if stage["cmdName"] in script_runners:
                _, payloads = extract_inline_scripts(stage, script_inline_flags)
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
                    if is_build_test_producer(stages[i], build_test_cmds, build_test_subcmds):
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
