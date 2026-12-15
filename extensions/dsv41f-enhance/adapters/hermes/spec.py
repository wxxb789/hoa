"""Spec loader and caching for the Hermes dsv41f-enhance adapter."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_SPEC_CACHE: dict[Path, dict[str, Any]] = {}
_TEXT_CACHE: dict[Path, str] = {}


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

    return here.parent.parent / "spec"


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
