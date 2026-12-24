"""Hermes adapter for ephemeral DeepSeek Flash steering and pre-tool shell checks."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from .guard import inspect_tool_call
from .model import create_model_lookup, steering_enabled
from .prompt import inject_user_turn_suffix
from .spec import load_spec_for_registration

logger = logging.getLogger("hermes.plugins.dsv41f_enhance")

__version__ = "0.2.0"

_DEFAULT_SESSION_KEY = "__default__"
_MAX_TRACKED_SESSIONS = 256
_CANDIDATE_PROMPT_HOOKS = ("pre_llm_call",)
_CANDIDATE_API_REQUEST_HOOKS = ("pre_api_request",)
_CANDIDATE_TOOL_HOOKS = ("pre_tool_call",)
_CANDIDATE_SESSION_CLEANUP_HOOKS = ("on_session_finalize", "on_session_delete")
_LLM_REQUEST_MIDDLEWARE = "llm_request"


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


def _register_middleware_if_supported(
    ctx: Any,
    kind: str,
    callback: Any,
) -> bool:
    register_mw = getattr(ctx, "register_middleware", None)
    if not callable(register_mw):
        return False
    try:
        register_mw(kind, callback)
        return True
    except (KeyError, ValueError, TypeError):
        logger.debug("dsv41f-enhance: middleware %s unavailable on this Hermes build", kind)
        return False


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

    loaded = load_spec_for_registration(logger)
    if loaded is None:
        return
    models, guard, suffix = loaded
    lookup = create_model_lookup(models)
    raw_supported = getattr(ctx, "supported_hooks", None)
    supported_hooks = (
        {str(h) for h in raw_supported}
        if isinstance(raw_supported, (set, frozenset, list, tuple))
        else None
    )

    session_models: dict[str, tuple[str | None, str | None]] = {}

    def _make_block_response(rule_id: str, reason: str) -> dict[str, Any]:
        """Return native Hermes `pre_tool_call` block payload (`message` required by plugins.py)."""
        return {
            "block": True,
            "allow": False,
            "action": "block",
            "rule_id": rule_id,
            "message": reason,
            "reason": reason,
        }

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

    def _on_llm_request_middleware(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        """Ephemerally steer allowlisted outbound requests via native Hermes `llm_request`.

        Supports both native Hermes envelope invocation (`request={...}, model=..., session_id=...`,
        returning `{"request": next_request, "source": "dsv41f-enhance"}`) and direct provider-kwargs
        invocation (`handler(api_kwargs)`, returning cloned `next_request`). Never mutates caller
        request dicts, message lists, or message/part dicts in place.
        """
        fields = _hook_fields(args, kwargs)
        envelope_mode = isinstance(fields.get("request"), Mapping)
        raw_request = fields["request"] if envelope_mode else fields
        if not isinstance(raw_request, Mapping):
            return None

        session_key, _ = _session_key_from(fields)
        # Prefer the outbound request payload's model over context/tracked session model so
        # primary -> SOTA fallback attempts never inherit Flash steering.
        req_model_id, req_provider_id = _extract_model(raw_request)
        if req_model_id is not None:
            model_id, provider_id = req_model_id, req_provider_id or _extract_model(fields)[1]
            _remember(session_key, (model_id, provider_id))
        else:
            model_id, provider_id = _resolve_active_model(fields, remember=True)

        if not lookup(model_id) or not steering_enabled():
            return None if envelope_mode else dict(raw_request)
        for key in ("messages", "input"):
            items = raw_request.get(key)
            if isinstance(items, list):
                next_messages = inject_user_turn_suffix(items, suffix)
                if next_messages is not None:
                    next_request = {**raw_request, key: next_messages}
                    if envelope_mode:
                        return {"request": next_request, "source": "dsv41f-enhance"}
                    return next_request
                break
        return None if envelope_mode else dict(raw_request)

    def _observe_model(*args: Any, **kwargs: Any) -> None:
        _resolve_active_model(_hook_fields(args, kwargs), remember=True)
        return None

    def _on_pre_tool_call(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        fields = _hook_fields(args, kwargs)
        model_id, _ = _resolve_active_model(fields, remember=False)
        if not lookup(model_id):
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
        verdict = inspect_tool_call(tool_name, tool_args, guard)
        if verdict["action"] == "block":
            return _make_block_response(verdict["ruleId"], verdict["reason"])
        return None

    def _on_session_cleanup(*args: Any, **kwargs: Any) -> None:
        """Clear tracked models on true session finalize/delete boundaries."""
        fields = _hook_fields(args, kwargs)
        session_key, has_explicit_sid = _session_key_from(fields)
        if has_explicit_sid:
            session_models.pop(session_key, None)
        deleted_ids = fields.get("deleted_ids")
        if isinstance(deleted_ids, Iterable) and not isinstance(deleted_ids, (str, bytes)):
            for raw_id in deleted_ids:
                if isinstance(raw_id, str) and raw_id.strip():
                    session_models.pop(raw_id.strip(), None)
        return None

    registered: list[str] = []
    if _register_middleware_if_supported(ctx, _LLM_REQUEST_MIDDLEWARE, _on_llm_request_middleware):
        registered.append(f"middleware:{_LLM_REQUEST_MIDDLEWARE}")
    for hook in _CANDIDATE_PROMPT_HOOKS:
        if _register_if_supported(ctx, hook, _observe_model, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_API_REQUEST_HOOKS:
        if _register_if_supported(ctx, hook, _observe_model, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_TOOL_HOOKS:
        if _register_if_supported(ctx, hook, _on_pre_tool_call, supported_hooks):
            registered.append(hook)
    for hook in _CANDIDATE_SESSION_CLEANUP_HOOKS:
        if _register_if_supported(ctx, hook, _on_session_cleanup, supported_hooks):
            registered.append(hook)

    logger.info("dsv41f-enhance v%s armed (%s)", __version__, ", ".join(registered))
