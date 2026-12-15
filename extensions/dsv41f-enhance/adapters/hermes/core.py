"""Backwards-compatible core barrel re-exporting modular Hermes core primitives."""

from __future__ import annotations

from .guard import inspect_tool_call
from .lexer import parse_shell_quotes
from .model import is_dsv41f_model, normalize_model_candidate
from .prompt import build_prompt_addon, detect_workspace_stacks
from .spec import load_rules, load_spec_text, resolve_spec_dir

__all__ = [
    "build_prompt_addon",
    "detect_workspace_stacks",
    "inspect_tool_call",
    "is_dsv41f_model",
    "load_rules",
    "load_spec_text",
    "normalize_model_candidate",
    "parse_shell_quotes",
    "resolve_spec_dir",
]
