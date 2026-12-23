"""Dynamic workspace stack detection, prompt assembly, and ephemeral user-turn suffix injection."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .spec import load_rules, load_spec_text, resolve_spec_dir

_MAX_STACK_CACHE_ENTRIES = 128
_STACK_CACHE: dict[tuple[Path, str], tuple[str, ...]] = {}
_TOOL_RESULT_TYPES = frozenset({"tool_result", "tool-result", "toolResult"})
_TEXT_PART_TYPES = frozenset({"text", "input_text"})


def detect_workspace_stacks(
    cwd: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
    cache: bool = False,
) -> list[str]:
    """Detect stack overlay IDs from marker files in cwd."""
    effective_env = os.environ if env is None else env
    rules = load_rules(spec_dir, effective_env)
    if cwd is None or not str(cwd).strip():
        return []

    cwd_str = str(cwd)
    cache_key: tuple[Path, str] | None = None
    if cache:
        cache_key = (resolve_spec_dir(spec_dir, effective_env), cwd_str)
        cached = _STACK_CACHE.get(cache_key)
        if cached is not None:
            return list(cached)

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

    if cache and cache_key is not None:
        if len(_STACK_CACHE) >= _MAX_STACK_CACHE_ENTRIES and cache_key not in _STACK_CACHE:
            oldest = next(iter(_STACK_CACHE))
            _STACK_CACHE.pop(oldest, None)
        _STACK_CACHE[cache_key] = tuple(matched)

    return matched


def build_prompt_addon(
    cwd: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
    profile: Mapping[str, Any] | None = None,
    cache: bool = False,
) -> str:
    """Build the concise dynamic system prompt addon (opt-in via HOA_DSV41F_SYSTEM_PROMPT=on)."""
    effective_env = os.environ if env is None else env
    rules = load_rules(spec_dir, effective_env)
    core_file = (
        profile.get("systemPromptCoreFile")
        if isinstance(profile, Mapping) and isinstance(profile.get("systemPromptCoreFile"), str)
        else rules["prompt"]["coreFile"]
    )
    sections = [load_spec_text(core_file, spec_dir, effective_env)]

    stack_ids = set(
        detect_workspace_stacks(cwd, env=effective_env, spec_dir=spec_dir, cache=cache)
    )
    for stack in rules["prompt"]["stacks"]:
        if stack["id"] in stack_ids:
            overlay = load_spec_text(stack["file"], spec_dir, effective_env)
            if overlay:
                sections.append(overlay)

    return "\n\n".join(sections)


def get_user_turn_suffix(
    profile: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> str:
    """Load the canonical bilingual ephemeral user-turn steering suffix."""
    effective_env = os.environ if env is None else env
    rules = load_rules(spec_dir, effective_env)
    suffix_file = (
        profile.get("userTurnSuffixFile")
        if isinstance(profile, Mapping) and isinstance(profile.get("userTurnSuffixFile"), str)
        else rules["prompt"].get("userTurnSuffixFile", "")
    )
    if not isinstance(suffix_file, str) or not suffix_file.strip():
        return ""
    return load_spec_text(suffix_file, spec_dir, effective_env)


def get_user_turn_suffix_sentinel(
    profile: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> str:
    """Return the idempotency sentinel substring for user-turn suffix injection."""
    effective_env = os.environ if env is None else env
    rules = load_rules(spec_dir, effective_env)
    sentinel = (
        profile.get("userTurnSuffixSentinel")
        if isinstance(profile, Mapping)
        and isinstance(profile.get("userTurnSuffixSentinel"), str)
        else rules["prompt"].get("userTurnSuffixSentinel", "")
    )
    if isinstance(sentinel, str) and sentinel.strip():
        return sentinel.strip()
    return get_user_turn_suffix(profile, env=effective_env, spec_dir=spec_dir)


def _text_already_has_suffix(text: str, suffix: str, sentinel: str) -> bool:
    if suffix and suffix in text:
        return True
    if sentinel and sentinel in text:
        return True
    return False


def _append_suffix_to_text(text: str, suffix: str, sentinel: str) -> tuple[bool, str]:
    if _text_already_has_suffix(text, suffix, sentinel):
        return False, text
    if not text:
        return True, suffix
    if text.endswith("\n\n"):
        sep = ""
    elif text.endswith("\n"):
        sep = "\n"
    else:
        sep = "\n\n"
    return True, f"{text}{sep}{suffix}"


def _is_text_part(part: Any) -> bool:
    if not isinstance(part, Mapping):
        return False
    if not isinstance(part.get("text"), str):
        return False
    part_type = part.get("type")
    return part_type is None or part_type in _TEXT_PART_TYPES


def _is_tool_result_part(part: Any) -> bool:
    return isinstance(part, Mapping) and part.get("type") in _TOOL_RESULT_TYPES


def _is_real_user_message(message: Any) -> bool:
    if not isinstance(message, Mapping):
        return False
    if message.get("role") != "user":
        return False
    source = message.get("source")
    if isinstance(source, Mapping):
        source_kind = source.get("kind")
        if isinstance(source_kind, str) and source_kind != "user":
            return False

    content = message.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(
            not _is_tool_result_part(part)
            and _is_text_part(part)
            and bool(part["text"].strip())
            for part in content
        )
    return False


def _append_suffix_to_parts(
    parts: Sequence[Any],
    suffix: str,
    sentinel: str,
) -> tuple[bool, list[Any]]:
    for part in parts:
        if _is_text_part(part) and _text_already_has_suffix(part["text"], suffix, sentinel):
            return False, list(parts)

    target_idx = -1
    for i in range(len(parts) - 1, -1, -1):
        part = parts[i]
        if not _is_text_part(part) or _is_tool_result_part(part):
            continue
        if part["text"].strip():
            target_idx = i
            break

    if target_idx == -1:
        return False, list(parts)

    original_part = parts[target_idx]
    changed, new_text = _append_suffix_to_text(original_part["text"], suffix, sentinel)
    if not changed:
        return False, list(parts)

    cloned = list(parts)
    cloned[target_idx] = {**dict(original_part), "text": new_text}
    return True, cloned


def inject_user_turn_suffix(
    messages: Sequence[Any] | None,
    suffix: str,
    *,
    sentinel: str | None = None,
) -> tuple[bool, list[Any]]:
    """Ephemerally append suffix to the latest real user message without mutating inputs."""
    if not isinstance(messages, (list, tuple)) or len(messages) == 0:
        return False, list(messages) if isinstance(messages, (list, tuple)) else []

    clean_suffix = suffix.strip() if isinstance(suffix, str) else ""
    if not clean_suffix:
        return False, list(messages)

    effective_sentinel = (
        sentinel.strip()
        if isinstance(sentinel, str) and sentinel.strip()
        else clean_suffix
    )

    target_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if _is_real_user_message(messages[i]):
            target_idx = i
            break

    if target_idx == -1:
        return False, list(messages)

    target_msg = messages[target_idx]
    content = target_msg.get("content")

    if isinstance(content, str):
        changed, new_text = _append_suffix_to_text(content, clean_suffix, effective_sentinel)
        if not changed:
            return False, list(messages)
        next_messages = list(messages)
        next_messages[target_idx] = {**dict(target_msg), "content": new_text}
        return True, next_messages

    if isinstance(content, list):
        changed, new_parts = _append_suffix_to_parts(
            content, clean_suffix, effective_sentinel
        )
        if not changed:
            return False, list(messages)
        next_messages = list(messages)
        next_messages[target_idx] = {**dict(target_msg), "content": new_parts}
        return True, next_messages

    return False, list(messages)


def _append_addon_to_text(text: str, addon: str) -> tuple[bool, str]:
    if addon in text:
        return False, text
    if not text:
        return True, addon
    if text.endswith("\n\n"):
        sep = ""
    elif text.endswith("\n"):
        sep = "\n"
    else:
        sep = "\n\n"
    return True, f"{text}{sep}{addon}"


def _append_addon_to_system_field(system_val: Any, addon: str) -> tuple[bool, Any]:
    """Ephemerally append opt-in system addon to Anthropic `system` / Responses `instructions`."""
    if isinstance(system_val, str):
        return _append_addon_to_text(system_val, addon)
    if isinstance(system_val, list):
        for part in system_val:
            if isinstance(part, str) and addon in part:
                return False, system_val
            if (
                isinstance(part, Mapping)
                and isinstance(part.get("text"), str)
                and addon in part["text"]
            ):
                return False, system_val
        cloned = list(system_val)
        if any(isinstance(part, Mapping) for part in system_val):
            cloned.append({"type": "text", "text": addon})
        else:
            cloned.append(addon)
        return True, cloned
    return False, system_val


def _append_addon_to_system_messages(
    messages: list[Any],
    addon: str,
) -> tuple[bool, list[Any]]:
    """Ephemerally append opt-in system addon to outbound OpenAI-style messages list."""
    for idx, msg in enumerate(messages):
        if not isinstance(msg, Mapping) or msg.get("role") not in ("system", "developer"):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            changed, new_text = _append_addon_to_text(content, addon)
            if not changed:
                return False, messages
            next_msgs = list(messages)
            next_msgs[idx] = {**dict(msg), "content": new_text}
            return True, next_msgs
        if isinstance(content, list):
            changed, new_parts = _append_addon_to_system_field(content, addon)
            if not changed:
                return False, messages
            next_msgs = list(messages)
            next_msgs[idx] = {**dict(msg), "content": new_parts}
            return True, next_msgs
    return True, [{"role": "system", "content": addon}, *messages]


def apply_ephemeral_system_prompt(
    payload: dict[str, Any],
    addon: str,
) -> tuple[bool, dict[str, Any]]:
    """Attach opt-in system addon ephemerally onto a cloned outbound provider request dict."""
    if "system" in payload and payload.get("system") is not None:
        changed, next_sys = _append_addon_to_system_field(payload["system"], addon)
        if not changed:
            return False, payload
        return True, {**payload, "system": next_sys}
    if "instructions" in payload:
        raw_instructions = payload.get("instructions")
        if raw_instructions is None:
            return True, {**payload, "instructions": addon}
        if isinstance(raw_instructions, str):
            changed, next_inst = _append_addon_to_text(raw_instructions, addon)
            if not changed:
                return False, payload
            return True, {**payload, "instructions": next_inst}
    msgs = payload.get("messages")
    if isinstance(msgs, list):
        changed, next_msgs = _append_addon_to_system_messages(msgs, addon)
        if not changed:
            return False, payload
        return True, {**payload, "messages": next_msgs}
    if "input" in payload and isinstance(payload.get("input"), list):
        return True, {**payload, "instructions": addon}
    return False, payload
