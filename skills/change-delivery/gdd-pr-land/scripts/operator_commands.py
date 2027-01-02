"""Operator-configured commands (gates, generators, hooks) for the landing tools.

Commands come from flags, the environment or the user `hoa/skills.*`, never from a repository.
They use POSIX quoting and forward slashes on every OS and run without a shell.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import skill_config


def configured_list(
    key: str, flags: list[str] | None, *, repo: str | Path | None = None
) -> list[str]:
    """Repeated flags, else the operator's JSON array under `key`, else nothing."""
    if flags:
        return [value for value in flags if value.strip()]
    raw = skill_config.resolve("gdd", key, default=None, repo_root=repo, allow_repo=False)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be a JSON array of strings: {exc}") from exc
    if not isinstance(parsed, list) or not all(isinstance(x, str) and x.strip() for x in parsed):
        raise ValueError(f"{key} must be a JSON array of non-empty strings")
    return list(parsed)


def split_command(command: str) -> list[str]:
    """One command line as an argv."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"command {command!r}: {exc}") from exc
    if not argv:
        raise ValueError(f"command {command!r} is empty")
    return argv
