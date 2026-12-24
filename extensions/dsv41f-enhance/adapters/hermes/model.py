"""Model matcher and profile resolver mirroring core/model.mjs (zero-regex structured matching)."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from .spec import load_rules

DEFAULT_DISABLE_VAR = "HOA_DSV41F_ENHANCE_DISABLE"
DEFAULT_STEER_VAR = "HOA_DSV41F_STEER"
DEFAULT_SYSTEM_PROMPT_VAR = "HOA_DSV41F_SYSTEM_PROMPT"
DEFAULT_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
DEFAULT_FALSY_VALUES = frozenset({"0", "false", "no", "off"})
DEFAULT_EFFORT_SUFFIXES = frozenset(
    {
        "off",
        "none",
        "minimal",
        "low",
        "medium",
        "med",
        "high",
        "xhigh",
        "max",
        "auto",
    }
)
DEFAULT_EFFORT_DELIMITERS = (":", "#")
_ASCII_WHITESPACE = " \t\r\n"
_SEPARATOR_CHARS = frozenset({" ", "\t", ".", "_", "-"})


def _strip_ascii(value: str) -> str:
    return value.strip(_ASCII_WHITESPACE)


def _is_lower_ascii_alnum(ch: str) -> bool:
    code = ord(ch)
    return (0x30 <= code <= 0x39) or (0x61 <= code <= 0x7A)


def _is_ascii_digit(ch: str) -> bool:
    code = ord(ch)
    return 0x30 <= code <= 0x39


def _is_upstream_id_char(ch: str) -> bool:
    return _is_lower_ascii_alnum(ch) or ch in {".", "_", "-"}


def _is_valid_upstream_token(upstream: str) -> bool:
    return bool(upstream) and all(_is_upstream_id_char(ch) for ch in upstream)


def _split_upstream_tag(candidate: str) -> tuple[bool, str, str]:
    first_at = candidate.find("@")
    if first_at == -1:
        return True, candidate, ""
    if first_at == 0 or candidate.find("@", first_at + 1) != -1:
        return False, "", ""
    base = candidate[:first_at]
    upstream = candidate[first_at + 1 :]
    if not _is_valid_upstream_token(upstream):
        return False, "", ""
    return True, base, upstream


def _is_numeric_date_token(token: str) -> bool:
    return len(token) in (4, 6, 8) and all(_is_ascii_digit(ch) for ch in token)


def _contains_boundary_token(text: str, token: str) -> bool:
    if not text or not token:
        return False
    pos = 0
    limit = len(text) - len(token)
    while pos <= limit:
        idx = text.find(token, pos)
        if idx == -1:
            return False
        left_ok = idx == 0 or not _is_lower_ascii_alnum(text[idx - 1])
        right_idx = idx + len(token)
        right_ok = right_idx == len(text) or not _is_lower_ascii_alnum(text[right_idx])
        if left_ok and right_ok:
            return True
        pos = idx + 1
    return False


def _strip_hash_effort_suffixes(
    segment: str,
    effort_suffixes: frozenset[str] | set[str],
    effort_delimiters: Sequence[str],
) -> str:
    if "#" not in effort_delimiters or "#" not in segment:
        return segment
    parts = segment.split("#")
    while len(parts) > 1 and parts[-1] in effort_suffixes:
        parts.pop()
    return "#".join(parts)


def _parse_model_reference(
    raw_model_id: str,
    tag_suffixes: frozenset[str] | set[str],
    effort_suffixes: frozenset[str] | set[str] = DEFAULT_EFFORT_SUFFIXES,
    effort_delimiters: Sequence[str] = DEFAULT_EFFORT_DELIMITERS,
) -> tuple[str, str]:
    """Split a lowercased model string into (slash_prefix, candidate).

    Provider prefixes are delimited strictly by `/`. On `:` and `#`, ONLY known trailing
    route tag suffixes and known trailing effort suffixes are stripped from the right-hand
    side; left-hand model names before `:` (e.g. `llama3:deepseek-v4.1-flash`) are NEVER
    discarded.
    """
    trimmed = _strip_ascii(raw_model_id).lower()
    if not trimmed:
        return "", ""

    slash_parts = [part for part in trimmed.split("/") if part]
    slash_prefix = "/".join(slash_parts[:-1]) if len(slash_parts) > 1 else ""
    raw_tail = slash_parts[-1] if slash_parts else trimmed
    tail = _strip_hash_effort_suffixes(raw_tail, effort_suffixes, effort_delimiters)

    if ":" not in tail:
        return slash_prefix, tail

    colon_parts = tail.split(":")
    allow_colon_effort = ":" in effort_delimiters
    while len(colon_parts) > 1:
        last = _strip_hash_effort_suffixes(colon_parts[-1], effort_suffixes, effort_delimiters)
        if last in tag_suffixes or (allow_colon_effort and last in effort_suffixes):
            colon_parts.pop()
            continue
        break

    candidate = _strip_hash_effort_suffixes(
        ":".join(colon_parts), effort_suffixes, effort_delimiters
    )
    return slash_prefix, candidate


def normalize_model_candidate(
    raw_model_id: str,
    tag_suffixes: set[str] | frozenset[str],
    effort_suffixes: set[str] | frozenset[str] = DEFAULT_EFFORT_SUFFIXES,
) -> str:
    """Normalize a model ID by stripping provider prefixes, route tags, and effort suffixes."""
    return _parse_model_reference(raw_model_id, tag_suffixes, effort_suffixes)[1]


def _tokenize_model_id(value: str) -> list[str]:
    tokens: list[str] = []
    start = -1
    for i, ch in enumerate(value):
        if ch in _SEPARATOR_CHARS:
            if start != -1:
                tokens.append(value[start:i])
                start = -1
        elif start == -1:
            start = i
    if start != -1:
        tokens.append(value[start:])
    return tokens


def _matches_token_targets(
    candidate_tokens: list[str],
    raw_candidate: str,
    target_list: Any,
    *,
    exact_only: bool,
    allowed_variant_tokens: frozenset[str] = frozenset(),
    allow_numeric_date_variants: bool = False,
) -> bool:
    if not isinstance(target_list, list) or not target_list or not candidate_tokens:
        return False

    if not all(_is_lower_ascii_alnum(ch) or ch in _SEPARATOR_CHARS for ch in raw_candidate):
        return False

    for target in target_list:
        if not isinstance(target, str):
            continue
        target_tokens = _tokenize_model_id(target.lower())
        if not target_tokens:
            continue
        if exact_only:
            if len(candidate_tokens) != len(target_tokens):
                continue
        elif len(candidate_tokens) < len(target_tokens):
            continue

        if candidate_tokens[: len(target_tokens)] != target_tokens:
            continue

        if exact_only or len(candidate_tokens) == len(target_tokens):
            return True

        if all(
            (tok in allowed_variant_tokens)
            or (allow_numeric_date_variants and _is_numeric_date_token(tok))
            for tok in candidate_tokens[len(target_tokens) :]
        ):
            return True

    return False


def _resolve_boolean_env(
    env: Mapping[str, str],
    var_name: str,
    default_value: bool,
    truthy_values: frozenset[str] | set[str] = DEFAULT_TRUTHY_VALUES,
    falsy_values: frozenset[str] | set[str] = DEFAULT_FALSY_VALUES,
) -> bool:
    raw = env.get(var_name, "")
    if not isinstance(raw, str):
        return default_value
    normalized = _strip_ascii(raw).lower()
    if not normalized:
        return default_value
    if normalized in falsy_values:
        return False
    if normalized in truthy_values:
        return True
    return default_value


def _is_disabled_by_env(
    env: Mapping[str, str],
    rules: Mapping[str, Any] | None = None,
) -> bool:
    default_disable_raw = env.get(DEFAULT_DISABLE_VAR, "")
    if (
        isinstance(default_disable_raw, str)
        and _strip_ascii(default_disable_raw).lower() in DEFAULT_TRUTHY_VALUES
    ):
        return True
    if rules is None:
        return False
    env_cfg = rules.get("env", {})
    disable_var = env_cfg.get("disableVar", DEFAULT_DISABLE_VAR)
    truthy = set(env_cfg.get("truthyValues", DEFAULT_TRUTHY_VALUES))
    disable_raw = env.get(disable_var, "")
    return isinstance(disable_raw, str) and _strip_ascii(disable_raw).lower() in truthy


def resolve_model_profile(
    model_id: str | None,
    provider_id: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Resolve the allowlisted model profile for (model_id, provider_id), or None."""
    effective_env = os.environ if env is None else env

    # Check default kill-switch BEFORE loading/validating spec/rules.json so a
    # broken or missing spec never blocks the emergency disable switch.
    if _is_disabled_by_env(effective_env):
        return None

    rules = load_rules(spec_dir, effective_env)
    if _is_disabled_by_env(effective_env, rules):
        return None

    extra_var = rules["env"].get("extraModelsVar", "HOA_DSV41F_ENHANCE_EXTRA_MODELS")
    return _match_model_profile(model_id, provider_id, rules["model"], effective_env.get(extra_var))


def _match_model_profile(
    model_id: str | None,
    provider_id: str | None,
    model_spec: dict[str, Any],
    extra_raw: str | None,
) -> dict[str, Any] | None:
    if not isinstance(model_id, str) or not _strip_ascii(model_id):
        return None

    allowlist = model_spec["allowlist"]
    profiles = model_spec["profiles"]

    raw_lower = _strip_ascii(model_id).lower()
    provider_lower = _strip_ascii(provider_id).lower() if isinstance(provider_id, str) else ""
    tag_suffixes = frozenset(model_spec.get("tagSuffixes", ()))
    effort_suffixes = frozenset(model_spec.get("effortSuffixes", DEFAULT_EFFORT_SUFFIXES))
    effort_delimiters = tuple(model_spec.get("effortDelimiters", DEFAULT_EFFORT_DELIMITERS))

    slash_prefix, candidate = _parse_model_reference(
        raw_lower,
        tag_suffixes,
        effort_suffixes,
        effort_delimiters,
    )

    default_profile = (
        profiles.get(allowlist[0])
        if allowlist and isinstance(allowlist[0], str)
        else None
    )

    if isinstance(extra_raw, str) and _strip_ascii(extra_raw):
        split_valid, split_base, _ = _split_upstream_tag(candidate)
        base_candidate_extra = split_base if split_valid else candidate
        effective_provider = provider_lower or slash_prefix
        combined_base = (
            f"{effective_provider}/{base_candidate_extra}"
            if effective_provider
            else base_candidate_extra
        )
        combined_raw = f"{provider_lower}/{raw_lower}" if provider_lower else raw_lower
        for pattern in (
            _strip_ascii(p).lower() for p in extra_raw.split(",") if _strip_ascii(p)
        ):
            p_slash, p_cand = _parse_model_reference(
                pattern, tag_suffixes, effort_suffixes, effort_delimiters
            )
            p_valid, p_base_split, _ = _split_upstream_tag(p_cand)
            p_base = p_base_split if p_valid else p_cand
            p_provider = p_slash
            if (
                pattern in (raw_lower, combined_raw, candidate, base_candidate_extra, combined_base)
                or (
                    p_provider == effective_provider and base_candidate_extra == p_base
                    if p_provider
                    else base_candidate_extra == p_base
                )
            ):
                if isinstance(default_profile, dict):
                    return default_profile
                return {
                    "id": "extra-allowlist",
                    "steerDefault": True,
                    "systemPromptDefault": False,
                    "shellGuard": True,
                }

    if not candidate:
        return None

    upstream_valid, base_candidate, _ = _split_upstream_tag(candidate)
    if not upstream_valid or not base_candidate:
        return None

    base_tokens = _tokenize_model_id(base_candidate)

    for profile_id in allowlist:
        profile = profiles.get(profile_id)
        if not isinstance(profile, dict):
            continue

        raw_variants = profile.get("allowedVariantTokens")
        allowed_variants = (
            frozenset(str(t).lower() for t in raw_variants)
            if isinstance(raw_variants, list)
            else frozenset()
        )
        allow_date_variants = profile.get("allowNumericDateVariants") is True

        if (
            _matches_token_targets(
                base_tokens,
                base_candidate,
                profile.get("canonicalPrefixes"),
                exact_only=False,
                allowed_variant_tokens=allowed_variants,
                allow_numeric_date_variants=allow_date_variants,
            )
            or _matches_token_targets(
                base_tokens, base_candidate, profile.get("exactAliases"), exact_only=True
            )
        ):
            return profile

        provider_token = profile.get("providerToken", "")
        provider_token_lower = provider_token.lower() if isinstance(provider_token, str) else ""
        has_scoped_provider = bool(provider_token_lower) and (
            _contains_boundary_token(provider_lower, provider_token_lower)
            or _contains_boundary_token(slash_prefix, provider_token_lower)
        )

        if has_scoped_provider and (
            _matches_token_targets(
                base_tokens,
                base_candidate,
                profile.get("providerScopedPrefixes"),
                exact_only=False,
                allowed_variant_tokens=allowed_variants,
                allow_numeric_date_variants=allow_date_variants,
            )
            or _matches_token_targets(
                base_tokens,
                base_candidate,
                profile.get("providerScopedExactAliases"),
                exact_only=True,
            )
        ):
            return profile

    return None


def create_model_lookup(
    rules: dict[str, Any],
) -> Callable[[str | None, str | None], dict[str, Any] | None]:
    """Memoize yes/no model decisions over the validated spec for this registration."""
    config = rules["env"]
    model = rules["model"]
    disable_var = config["disableVar"]
    truthy_values = frozenset(config["truthyValues"])
    extra_var = config.get("extraModelsVar", "HOA_DSV41F_ENHANCE_EXTRA_MODELS")

    @lru_cache(maxsize=256)
    def match(model_id: str, provider_id: str | None, extra: str | None) -> dict[str, Any] | None:
        return _match_model_profile(model_id, provider_id, model, extra)

    def lookup(model_id: str | None, provider_id: str | None) -> dict[str, Any] | None:
        if (
            not model_id
            or _is_disabled_by_env(os.environ)
            or _strip_ascii(os.environ.get(disable_var, "")).lower() in truthy_values
        ):
            return None
        return match(model_id, provider_id, os.environ.get(extra_var))

    return lookup


def is_dsv41f_model(
    model_id: str | None,
    provider_id: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> bool:
    """Return True iff the active model matches an allowlisted profile."""
    return (
        resolve_model_profile(model_id, provider_id, env=env, spec_dir=spec_dir)
        is not None
    )


def is_user_turn_steer_enabled(
    profile: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> bool:
    """Return whether ephemeral user-turn steering suffix injection is enabled."""
    effective_env = os.environ if env is None else env
    if _is_disabled_by_env(effective_env):
        return False
    rules = load_rules(spec_dir, effective_env)
    if _is_disabled_by_env(effective_env, rules):
        return False
    env_cfg = rules.get("env", {})
    steer_var = env_cfg.get("steerVar", DEFAULT_STEER_VAR)
    truthy = set(env_cfg.get("truthyValues", DEFAULT_TRUTHY_VALUES))
    falsy = set(env_cfg.get("falsyValues", DEFAULT_FALSY_VALUES))
    raw_default = profile.get("steerDefault") if isinstance(profile, Mapping) else None
    default_val = raw_default if isinstance(raw_default, bool) else True
    return _resolve_boolean_env(effective_env, steer_var, default_val, truthy, falsy)


def is_system_prompt_enabled(
    profile: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> bool:
    """Return whether legacy opt-in system-prompt appending is enabled."""
    effective_env = os.environ if env is None else env
    if _is_disabled_by_env(effective_env):
        return False
    rules = load_rules(spec_dir, effective_env)
    if _is_disabled_by_env(effective_env, rules):
        return False
    env_cfg = rules.get("env", {})
    sys_var = env_cfg.get("systemPromptVar", DEFAULT_SYSTEM_PROMPT_VAR)
    truthy = set(env_cfg.get("truthyValues", DEFAULT_TRUTHY_VALUES))
    falsy = set(env_cfg.get("falsyValues", DEFAULT_FALSY_VALUES))
    raw_default = profile.get("systemPromptDefault") if isinstance(profile, Mapping) else None
    default_val = raw_default if isinstance(raw_default, bool) else False
    return _resolve_boolean_env(effective_env, sys_var, default_val, truthy, falsy)
