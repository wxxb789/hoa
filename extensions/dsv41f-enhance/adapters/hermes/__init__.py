"""Hermes plugin adapter for dsv41f-enhance.

Registers model-gated prompt enhancement and deterministic pre-tool shell guards
for DeepSeek V4.1 Flash sessions while adding zero overhead to all other models.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from .core import (
    build_prompt_addon,
    detect_workspace_stacks,
    inspect_tool_call,
    is_dsv41f_model,
    load_rules,
    parse_shell_quotes,
)

logger = logging.getLogger("hermes.plugins.dsv41f_enhance")

__version__ = "0.1.0"

_DEFAULT_SESSION_KEY = "__default__"
_MAX_TRACKED_SESSIONS = 256
_CANDIDATE_PROMPT_HOOKS = ("pre_llm_call",)
_CANDIDATE_MODEL_TRACK_HOOKS = ("pre_api_request",)
_CANDIDATE_TOOL_HOOKS = ("pre_tool_call",)


def _hook_fields(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    """Merge positional dict payloads and keyword arguments across Hermes hook variants."""
    fields: dict[str, Any] = {}
    for arg in args:
        if isinstance(arg, Mapping):
            fields.update(arg)
    fields.update(kwargs)
    return fields


def _extract_model(fields: Mapping[str, Any]) -> tuple[str | None, str | None]:
    model_val = fields.get("model") or fields.get("model_id") or fields.get("model_name")
    provider_val = fields.get("provider") or fields.get("provider_id")

    if model_val is None and isinstance(fields.get("request"), Mapping):
        req = fields["request"]
        model_val = req.get("model") or req.get("model_id")
        if provider_val is None:
            provider_val = req.get("provider") or req.get("provider_id")

    if isinstance(model_val, Mapping):
        provider_val = (
            provider_val
            or model_val.get("provider")
            or model_val.get("provider_id")
            or model_val.get("providerID")
        )
        model_val = model_val.get("id") or model_val.get("model_id") or model_val.get("model")

    model_str = str(model_val) if isinstance(model_val, str) and model_val.strip() else None
    provider_str = (
        str(provider_val) if isinstance(provider_val, str) and provider_val.strip() else None
    )
    return model_str, provider_str


def _extract_cwd(fields: Mapping[str, Any]) -> str | None:
    for key in ("cwd", "working_dir", "workspace", "directory"):
        val = fields.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return None


def _register_if_supported(
    ctx: Any,
    hook_name: str,
    callback: Any,
    supported_hooks: set[str] | None,
) -> bool:
    if supported_hooks is not None and hook_name not in supported_hooks:
        return False
    try:
        ctx.register_hook(hook_name, callback)
        return True
    except (KeyError, ValueError, TypeError):
        logger.debug("dsv41f-enhance: hook %s unavailable on this Hermes build", hook_name)
        return False


def register(ctx: Any) -> None:
    """Register dsv41f-enhance hooks with a Hermes plugin context."""
    if not hasattr(ctx, "register_hook"):
        logger.warning("dsv41f-enhance: plugin context has no register_hook(); skipping")
        return

    raw_supported = getattr(ctx, "supported_hooks", None)
    supported_hooks = (
        {str(h) for h in raw_supported}
        if isinstance(raw_supported, (set, frozenset, list, tuple))
        else None
    )

    session_models: dict[str, tuple[str | None, str | None]] = {}

    def _remember(session_key: str, model_pair: tuple[str | None, str | None]) -> None:
        if len(session_models) >= _MAX_TRACKED_SESSIONS and session_key not in session_models:
            oldest = next(iter(session_models))
            session_models.pop(oldest, None)
        session_models[session_key] = model_pair

    def _session_key_from(fields: Mapping[str, Any]) -> tuple[str, bool]:
        raw_sid = fields.get("session_id")
        if isinstance(raw_sid, str) and raw_sid.strip():
            return raw_sid.strip(), True
        return _DEFAULT_SESSION_KEY, False

    def _on_pre_llm_call(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        model_id, provider_id = _extract_model(fields)
        if model_id is not None:
            _remember(session_key, (model_id, provider_id))
        else:
            model_id, provider_id = session_models.get(session_key, (None, None))

        if not is_dsv41f_model(model_id, provider_id):
            return None

        addon = build_prompt_addon(_extract_cwd(fields))
        if not addon:
            return None

        existing_context = fields.get("context")
        if isinstance(existing_context, str) and addon in existing_context:
            return None
        existing_prompt = fields.get("system_prompt")
        if isinstance(existing_prompt, str) and addon in existing_prompt:
            return None

        return {"context": addon}

    def _on_pre_api_request(*args: Any, **kwargs: Any) -> None:
        """Track active model per session without returning unsupported prompt fields."""
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        model_id, provider_id = _extract_model(fields)
        if model_id is not None:
            _remember(session_key, (model_id, provider_id))
        return None

    def _on_pre_tool_call(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        fields = _hook_fields(args, kwargs)
        session_key, has_explicit_sid = _session_key_from(fields)
        model_id, provider_id = _extract_model(fields)
        if model_id is None:
            if has_explicit_sid:
                model_id, provider_id = session_models.get(session_key, (None, None))
            else:
                model_id, provider_id = session_models.get(_DEFAULT_SESSION_KEY, (None, None))

        if not is_dsv41f_model(model_id, provider_id):
            return None

        tool_name = str(
            fields.get("tool_name") or fields.get("name") or fields.get("tool") or ""
        )
        tool_args = (
            fields.get("tool_args")
            if "tool_args" in fields
            else fields.get("args")
            if "args" in fields
            else fields.get("arguments")
            if "arguments" in fields
            else fields.get("input")
        )
        verdict = inspect_tool_call(tool_name, tool_args)
        if verdict["action"] == "block":
            return {
                "block": True,
                "allow": False,
                "action": "block",
                "rule_id": verdict["ruleId"],
                "reason": verdict["reason"],
            }
        return None

    registered: list[str] = []
    for hook in _CANDIDATE_PROMPT_HOOKS:
        if _register_if_supported(ctx, hook, _on_pre_llm_call, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_MODEL_TRACK_HOOKS:
        if _register_if_supported(ctx, hook, _on_pre_api_request, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_TOOL_HOOKS:
        if _register_if_supported(ctx, hook, _on_pre_tool_call, supported_hooks):
            registered.append(hook)

    logger.info("dsv41f-enhance v%s armed (%s)", __version__, ", ".join(registered))


__all__ = [
    "__version__",
    "build_prompt_addon",
    "detect_workspace_stacks",
    "inspect_tool_call",
    "is_dsv41f_model",
    "load_rules",
    "parse_shell_quotes",
    "register",
]
