"""Model matcher mirroring core/model.mjs for DeepSeek V4.1 Flash."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

from .spec import load_rules

DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE"
DEFAULT_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_ASCII_WHITESPACE = " \t\r\n"


def _strip_ascii(value: str) -> str:
    return value.strip(_ASCII_WHITESPACE)


def _parse_model_reference(raw_model_id: str, tag_suffixes: set[str]) -> tuple[str, str, str]:
    """Split a lowercased model string into (slash_prefix, colon_prefix, candidate)."""
    trimmed = _strip_ascii(raw_model_id).lower()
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
    default_disable_raw = effective_env.get(DEFAULT_DISABLE_VAR, "")
    if (
        isinstance(default_disable_raw, str)
        and _strip_ascii(default_disable_raw).lower() in DEFAULT_TRUTHY_VALUES
    ):
        return False

    rules = load_rules(spec_dir, effective_env)

    disable_raw = effective_env.get(rules["env"]["disableVar"], "")
    if (
        isinstance(disable_raw, str)
        and _strip_ascii(disable_raw).lower() in rules["env"]["truthyValues"]
    ):
        return False

    if not isinstance(model_id, str) or not _strip_ascii(model_id):
        return False

    raw_lower = _strip_ascii(model_id).lower()
    provider_lower = _strip_ascii(provider_id).lower() if isinstance(provider_id, str) else ""
    tag_suffixes = set(rules["model"]["tagSuffixes"])
    slash_prefix, colon_prefix, candidate = _parse_model_reference(raw_lower, tag_suffixes)

    extra_raw = effective_env.get(rules["env"]["extraModelsVar"], "")
    if isinstance(extra_raw, str) and _strip_ascii(extra_raw):
        combined = f"{provider_lower}/{raw_lower}" if provider_lower else raw_lower
        for pattern in (
            _strip_ascii(p).lower() for p in extra_raw.split(",") if _strip_ascii(p)
        ):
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
