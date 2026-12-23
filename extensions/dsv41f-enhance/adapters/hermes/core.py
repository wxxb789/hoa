"""Backwards-compatible core barrel re-exporting modular Hermes core primitives."""

from __future__ import annotations

from .guard import inspect_tool_call
from .lexer import parse_shell_quotes
from .model import (
    is_dsv41f_model,
    is_system_prompt_enabled,
    is_user_turn_steer_enabled,
    normalize_model_candidate,
    resolve_model_profile,
)
from .prompt import (
    build_prompt_addon,
    detect_workspace_stacks,
    get_user_turn_suffix,
    get_user_turn_suffix_sentinel,
    inject_user_turn_suffix,
)
from .runtime_guards import (
    EditLoopBreaker,
    emit_debug_log,
    extract_file_tool_paths,
    inspect_worktree_relative_path,
    is_debug_enabled,
    is_linked_git_worktree,
    strip_read_path_selector,
)
from .spec import load_rules, load_spec_text, resolve_spec_dir

__all__ = [
    "EditLoopBreaker",
    "build_prompt_addon",
    "detect_workspace_stacks",
    "emit_debug_log",
    "extract_file_tool_paths",
    "get_user_turn_suffix",
    "get_user_turn_suffix_sentinel",
    "inject_user_turn_suffix",
    "inspect_tool_call",
    "inspect_worktree_relative_path",
    "is_debug_enabled",
    "is_dsv41f_model",
    "is_linked_git_worktree",
    "strip_read_path_selector",
    "is_system_prompt_enabled",
    "is_user_turn_steer_enabled",
    "load_rules",
    "load_spec_text",
    "normalize_model_candidate",
    "parse_shell_quotes",
    "resolve_model_profile",
    "resolve_spec_dir",
]
