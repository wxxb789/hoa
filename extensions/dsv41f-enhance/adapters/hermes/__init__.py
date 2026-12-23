"""Hermes plugin adapter for dsv41f-enhance.

Registers allowlist-gated ephemeral user-turn suffix injection, optional legacy system-prompt
enhancement (HOA_DSV41F_SYSTEM_PROMPT=on), and deterministic pre-tool shell guards while
adding zero prompt tokens or tool overhead to unlisted models.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from .core import (
    EditLoopBreaker,
    build_prompt_addon,
    detect_workspace_stacks,
    emit_debug_log,
    get_user_turn_suffix,
    get_user_turn_suffix_sentinel,
    inject_user_turn_suffix,
    inspect_tool_call,
    inspect_worktree_relative_path,
    is_debug_enabled,
    is_dsv41f_model,
    is_linked_git_worktree,
    is_system_prompt_enabled,
    is_user_turn_steer_enabled,
    load_rules,
    parse_shell_quotes,
    resolve_model_profile,
)

logger = logging.getLogger("hermes.plugins.dsv41f_enhance")

__version__ = "0.2.0"

_DEFAULT_SESSION_KEY = "__default__"
_MAX_TRACKED_SESSIONS = 256
_CANDIDATE_PROMPT_HOOKS = ("pre_llm_call",)
_CANDIDATE_API_REQUEST_HOOKS = ("pre_api_request",)
_CANDIDATE_TOOL_HOOKS = ("pre_tool_call",)
_CANDIDATE_POST_TOOL_HOOKS = ("post_tool_call",)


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


def _extract_messages(fields: Mapping[str, Any]) -> tuple[list[Any] | None, str | None]:
    """Locate outbound messages either directly at fields['messages'] or under fields['request']."""
    direct = fields.get("messages")
    if isinstance(direct, list):
        return direct, "direct"
    req = fields.get("request")
    if isinstance(req, Mapping):
        req_messages = req.get("messages")
        if isinstance(req_messages, list):
            return req_messages, "request"
    return None, None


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
    session_cwds: dict[str, str] = {}
    loop_breaker = EditLoopBreaker()
    emit_debug_log("hermes", "loaded")

    def _remember(session_key: str, model_pair: tuple[str | None, str | None]) -> None:
        if len(session_models) >= _MAX_TRACKED_SESSIONS and session_key not in session_models:
            oldest = next(iter(session_models))
            session_models.pop(oldest, None)
        session_models[session_key] = model_pair

    def _remember_cwd(session_key: str, cwd: str | None) -> None:
        if cwd is None:
            return
        if len(session_cwds) >= _MAX_TRACKED_SESSIONS and session_key not in session_cwds:
            oldest = next(iter(session_cwds))
            session_cwds.pop(oldest, None)
        session_cwds[session_key] = cwd

    def _session_key_from(fields: Mapping[str, Any]) -> tuple[str, bool]:
        raw_sid = fields.get("session_id")
        if isinstance(raw_sid, str) and raw_sid.strip():
            return raw_sid.strip(), True
        return _DEFAULT_SESSION_KEY, False

    def _resolve_active_model(
        fields: Mapping[str, Any],
        *,
        remember: bool,
    ) -> tuple[str | None, str | None]:
        session_key, has_explicit_sid = _session_key_from(fields)
        model_id, provider_id = _extract_model(fields)
        if model_id is not None:
            if remember:
                _remember(session_key, (model_id, provider_id))
            return model_id, provider_id
        if has_explicit_sid:
            return session_models.get(session_key, (None, None))
        return session_models.get(_DEFAULT_SESSION_KEY, (None, None))

    def _maybe_inject_messages(
        fields: Mapping[str, Any],
        profile: Mapping[str, Any],
        hook_name: str,
        model_id: str | None,
    ) -> dict[str, Any] | None:
        if not is_user_turn_steer_enabled(profile):
            return None
        messages, loc = _extract_messages(fields)
        if messages is None or loc is None:
            return None
        suffix = get_user_turn_suffix(profile)
        if not suffix:
            return None
        changed, next_messages = inject_user_turn_suffix(
            messages,
            suffix,
            sentinel=get_user_turn_suffix_sentinel(profile),
        )
        if not changed:
            return None
        emit_debug_log(
            "hermes",
            "user_suffix_injected",
            {"hook": hook_name, "profile": profile.get("id"), "model": model_id},
        )
        if loc == "request":
            req = fields["request"]
            return {"request": {**dict(req), "messages": next_messages}}
        return {"messages": next_messages}

    def _on_pre_llm_call(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        cwd = _extract_cwd(fields)
        _remember_cwd(session_key, cwd)
        model_id, provider_id = _resolve_active_model(fields, remember=True)

        profile = resolve_model_profile(model_id, provider_id)
        if profile is None:
            return None

        result: dict[str, Any] = {}

        if is_system_prompt_enabled(profile):
            addon = build_prompt_addon(cwd, profile=profile, cache=True)
            if addon:
                existing_context = fields.get("context")
                existing_prompt = fields.get("system_prompt")
                already_present = (
                    isinstance(existing_context, str) and addon in existing_context
                ) or (isinstance(existing_prompt, str) and addon in existing_prompt)
                if not already_present:
                    result["context"] = addon

        msg_patch = _maybe_inject_messages(fields, profile, "pre_llm_call", model_id)
        if msg_patch is not None:
            result.update(msg_patch)

        return result or None

    def _on_pre_api_request(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        """Track active model per session and ephemerally append user-turn suffix if messages present."""
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        _remember_cwd(session_key, _extract_cwd(fields))
        model_id, provider_id = _resolve_active_model(fields, remember=True)

        profile = resolve_model_profile(model_id, provider_id)
        if profile is None:
            return None

        return _maybe_inject_messages(fields, profile, "pre_api_request", model_id)

    def _on_pre_tool_call(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        model_id, provider_id = _resolve_active_model(fields, remember=False)

        profile = resolve_model_profile(model_id, provider_id)
        if profile is None or profile.get("shellGuard") is False:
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
        cwd = _extract_cwd(fields) or session_cwds.get(session_key)

        loop_verdict = loop_breaker.before_tool_call(session_key, tool_name, tool_args, cwd)
        if loop_verdict["action"] == "block":
            emit_debug_log(
                "hermes",
                "tool_blocked",
                {"ruleId": loop_verdict["ruleId"], "tool": tool_name},
            )
            return {
                "block": True,
                "allow": False,
                "action": "block",
                "rule_id": loop_verdict["ruleId"],
                "reason": loop_verdict["reason"],
            }

        wt_verdict = inspect_worktree_relative_path(tool_name, tool_args, cwd)
        if wt_verdict["action"] == "block":
            loop_breaker.record_outcome(session_key, tool_name, tool_args, failed=True, cwd=cwd)
            emit_debug_log(
                "hermes",
                "tool_blocked",
                {"ruleId": wt_verdict["ruleId"], "tool": tool_name},
            )
            return {
                "block": True,
                "allow": False,
                "action": "block",
                "rule_id": wt_verdict["ruleId"],
                "reason": wt_verdict["reason"],
            }

        verdict = inspect_tool_call(tool_name, tool_args)
        if verdict["action"] == "block":
            emit_debug_log(
                "hermes",
                "tool_blocked",
                {"ruleId": verdict["ruleId"], "tool": tool_name},
            )
            return {
                "block": True,
                "allow": False,
                "action": "block",
                "rule_id": verdict["ruleId"],
                "reason": verdict["reason"],
            }
        return None

    def _on_post_tool_call(*args: Any, **kwargs: Any) -> None:
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        model_id, provider_id = _resolve_active_model(fields, remember=False)
        profile = resolve_model_profile(model_id, provider_id)
        if profile is None or profile.get("shellGuard") is False:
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
        cwd = _extract_cwd(fields) or session_cwds.get(session_key)
        failed = bool(fields.get("is_error") or fields.get("isError") or fields.get("error"))
        loop_breaker.record_outcome(session_key, tool_name, tool_args, failed=failed, cwd=cwd)
        return None

    registered: list[str] = []
    for hook in _CANDIDATE_PROMPT_HOOKS:
        if _register_if_supported(ctx, hook, _on_pre_llm_call, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_API_REQUEST_HOOKS:
        if _register_if_supported(ctx, hook, _on_pre_api_request, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_TOOL_HOOKS:
        if _register_if_supported(ctx, hook, _on_pre_tool_call, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_POST_TOOL_HOOKS:
        if _register_if_supported(ctx, hook, _on_post_tool_call, supported_hooks):
            registered.append(hook)

    logger.info("dsv41f-enhance v%s armed (%s)", __version__, ", ".join(registered))


__all__ = [
    "EditLoopBreaker",
    "__version__",
    "build_prompt_addon",
    "detect_workspace_stacks",
    "emit_debug_log",
    "get_user_turn_suffix",
    "get_user_turn_suffix_sentinel",
    "inject_user_turn_suffix",
    "inspect_tool_call",
    "inspect_worktree_relative_path",
    "is_debug_enabled",
    "is_dsv41f_model",
    "is_linked_git_worktree",
    "is_system_prompt_enabled",
    "is_user_turn_steer_enabled",
    "load_rules",
    "parse_shell_quotes",
    "register",
    "resolve_model_profile",
]
