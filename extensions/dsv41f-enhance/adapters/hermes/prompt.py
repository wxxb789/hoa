"""Dynamic workspace stack detection and prompt assembly mirroring core/prompt.mjs."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from .spec import load_rules, load_spec_text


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
