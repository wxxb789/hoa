"""Hermes plugin adapter for dsv41f-enhance.

Registers allowlist-gated ephemeral per-turn user-message steering via native Hermes
`PluginContext.register_middleware("llm_request", ...)` (default ON) and deterministic pre-tool
runtime guards (L27/L28/L34/WT1/LP1), while adding zero prompt tokens, zero message mutations,
and zero tool overhead to unlisted models.

Ephemeral projection guarantee:
Native Hermes `llm_request` middleware (`hermes_cli/middleware.py:apply_llm_request_middleware`
called from `agent/turn_api_request.py`) operates on a copied per-attempt provider request payload
right before dispatch. Rewriting cloned outbound messages/system inside `llm_request` never
mutates persisted session history, never writes durable `pre_llm_call` replay sidecars, never
leaks onto SOTA fallback turns, and honors `HOA_DSV41F_STEER=off` immediately.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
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
from .model import create_model_lookup
from .prompt import apply_ephemeral_system_prompt
from .spec import load_rules_for_registration

logger = logging.getLogger("hermes.plugins.dsv41f_enhance")

__version__ = "0.2.0"

_DEFAULT_SESSION_KEY = "__default__"
_MAX_TRACKED_SESSIONS = 256
_MAX_BLOCKED_CALLS = 512
_CANDIDATE_PROMPT_HOOKS = ("pre_llm_call",)
_CANDIDATE_API_REQUEST_HOOKS = ("pre_api_request",)
_CANDIDATE_TOOL_HOOKS = ("pre_tool_call",)
_CANDIDATE_POST_TOOL_HOOKS = ("post_tool_call",)
_CANDIDATE_SESSION_CLEANUP_HOOKS = ("on_session_finalize", "on_session_delete")
_LLM_REQUEST_MIDDLEWARE = "llm_request"
_ERROR_STATUS_VALUES = frozenset({"error", "failed", "failure", "denied"})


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
            return val.strip()
    return None


def _read_context_cwd(ctx: Any) -> str | None:
    """Resolve native Hermes session CWD via `ctx.session_cwd()` / `ctx.get_cwd()` when exposed."""
    for attr in ("session_cwd", "get_cwd"):
        member = getattr(ctx, attr, None)
        if member is None:
            continue
        try:
            val = member() if callable(member) else member
        except Exception:
            continue
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _read_task_scoped_cwd(ctx: Any, fields: Mapping[str, Any]) -> str | None:
    """Resolve Hermes task-scoped file-tool CWD (where terminal `cd` and relative file tools land).

    Precedence:
    1. Context task-cwd accessor if exposed (`ctx.task_cwd(task_id)` / `ctx.tool_session_cwd(task_id)`).
    2. Native Hermes `tools.terminal_tool.tool_session_cwd(task_id)` (same single source used by
       `terminal_backends/workspace_paths.py:_authoritative_workspace_root` for relative file/patch
       tools after a terminal `cd` into a linked worktree).
    """
    raw_task_id = fields.get("task_id") or fields.get("session_id")
    task_id = str(raw_task_id).strip() if isinstance(raw_task_id, str) and raw_task_id.strip() else None
    if task_id is None:
        return None

    for attr in ("task_cwd", "tool_session_cwd"):
        member = getattr(ctx, attr, None)
        if not callable(member):
            continue
        try:
            val = member(task_id)
        except Exception:
            continue
        if isinstance(val, str) and val.strip():
            return val.strip()

    try:
        from tools.terminal_tool import tool_session_cwd  # type: ignore[import-not-found]

        recorded = tool_session_cwd(task_id)
        if isinstance(recorded, str) and recorded.strip():
            return recorded.strip()
    except Exception:
        pass
    return None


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


def _extract_call_key(session_key: str, fields: Mapping[str, Any]) -> str | None:
    for key in ("call_id", "callId", "tool_call_id", "toolCallId", "id"):
        val = fields.get(key)
        if isinstance(val, str) and val.strip():
            return f"{session_key}:{val.strip()}"
    return None


def _is_blocked_status(fields: Mapping[str, Any]) -> bool:
    status = fields.get("status")
    if isinstance(status, str) and status.strip().lower() == "blocked":
        return True
    result = fields.get("result")
    if isinstance(result, Mapping):
        res_status = result.get("status")
        if isinstance(res_status, str) and res_status.strip().lower() == "blocked":
            return True
    return False


def _is_tool_call_error(fields: Mapping[str, Any]) -> bool:
    """Detect failed tool outcomes across Hermes post_tool_call payload shapes."""
    if fields.get("is_error") is True or fields.get("isError") is True:
        return True
    if fields.get("success") is False or fields.get("ok") is False:
        return True
    if fields.get("error"):
        return True
    status = fields.get("status")
    if isinstance(status, str) and status.strip().lower() in _ERROR_STATUS_VALUES:
        return True
    result = fields.get("result")
    if isinstance(result, Mapping):
        if result.get("is_error") is True or result.get("isError") is True:
            return True
        if result.get("success") is False or result.get("ok") is False:
            return True
        if result.get("error"):
            return True
        res_status = result.get("status")
        if isinstance(res_status, str) and res_status.strip().lower() in _ERROR_STATUS_VALUES:
            return True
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

    loaded = load_rules_for_registration(logger)
    if loaded is None:
        return
    spec_dir, rules = loaded
    lookup = create_model_lookup(rules)
    raw_supported = getattr(ctx, "supported_hooks", None)
    supported_hooks = (
        {str(h) for h in raw_supported}
        if isinstance(raw_supported, (set, frozenset, list, tuple))
        else None
    )

    session_models: dict[str, tuple[str | None, str | None]] = {}
    session_cwds: dict[str, str] = {}
    pre_blocked_calls: dict[str, None] = {}
    loop_breaker = EditLoopBreaker(spec_dir=spec_dir)
    emit_debug_log("hermes", "loaded")

    def _mark_pre_blocked(call_key: str | None) -> None:
        if call_key is None:
            return
        if len(pre_blocked_calls) >= _MAX_BLOCKED_CALLS and call_key not in pre_blocked_calls:
            oldest = next(iter(pre_blocked_calls))
            pre_blocked_calls.pop(oldest, None)
        pre_blocked_calls[call_key] = None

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

    def _resolve_effective_cwd(session_key: str, fields: Mapping[str, Any]) -> str | None:
        """Resolve CWD: explicit tool arg -> task-scoped file-tool CWD -> `ctx.session_cwd()` -> tracked."""
        direct = _extract_cwd(fields)
        if direct is not None:
            _remember_cwd(session_key, direct)
            return direct
        task_cwd = _read_task_scoped_cwd(ctx, fields)
        if task_cwd is not None:
            _remember_cwd(session_key, task_cwd)
            return task_cwd
        ctx_cwd = _read_context_cwd(ctx)
        if ctx_cwd is not None:
            _remember_cwd(session_key, ctx_cwd)
            return ctx_cwd
        return session_cwds.get(session_key)

    def _cleanup_session(session_key: str) -> None:
        session_models.pop(session_key, None)
        session_cwds.pop(session_key, None)
        loop_breaker.clear_session(session_key)
        prefix = f"{session_key}:"
        for call_key in [k for k in pre_blocked_calls if k.startswith(prefix)]:
            pre_blocked_calls.pop(call_key, None)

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

        profile = lookup(model_id, provider_id)
        if profile is None:
            return None if envelope_mode else dict(raw_request)

        next_request = dict(raw_request)
        changed = False

        if is_user_turn_steer_enabled(profile, spec_dir=spec_dir):
            suffix = get_user_turn_suffix(profile, spec_dir=spec_dir)
            sentinel = get_user_turn_suffix_sentinel(profile, spec_dir=spec_dir)
            if suffix:
                for msg_key in ("messages", "input"):
                    raw_messages = next_request.get(msg_key)
                    if isinstance(raw_messages, list):
                        did_inject, next_messages = inject_user_turn_suffix(
                            raw_messages,
                            suffix,
                            sentinel=sentinel,
                        )
                        if did_inject:
                            next_request[msg_key] = next_messages
                            changed = True
                            emit_debug_log(
                                "hermes",
                                "user_suffix_injected",
                                {
                                    "hook": "llm_request",
                                    "profile": profile.get("id"),
                                    "model": model_id,
                                },
                            )
                        break

        if is_system_prompt_enabled(profile, spec_dir=spec_dir):
            cwd = _resolve_effective_cwd(session_key, fields)
            addon = build_prompt_addon(cwd, profile=profile, cache=True, spec_dir=spec_dir)
            if addon:
                sys_changed, next_request = apply_ephemeral_system_prompt(next_request, addon)
                if sys_changed:
                    changed = True

        if not changed:
            return None if envelope_mode else dict(raw_request)
        if envelope_mode:
            return {
                "request": next_request,
                "source": "dsv41f-enhance",
            }
        return next_request

    def _on_pre_llm_call(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        """Observer-only model/cwd tracker.

        Never returns `{"context": ...}` because native Hermes persists `pre_llm_call` context as
        a replay sidecar / multimodal part across later turns and SOTA fallbacks. Both ephemeral
        user-turn steering and opt-in `HOA_DSV41F_SYSTEM_PROMPT=on` run ephemerally in
        `llm_request` middleware instead.
        """
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        _resolve_effective_cwd(session_key, fields)
        _resolve_active_model(fields, remember=True)
        return None

    def _on_pre_api_request(*args: Any, **kwargs: Any) -> None:
        """Observer-only hook tracking active model and cwd per session."""
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        _resolve_effective_cwd(session_key, fields)
        _resolve_active_model(fields, remember=True)
        return None

    def _on_pre_tool_call(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        model_id, provider_id = _resolve_active_model(fields, remember=False)

        profile = lookup(model_id, provider_id)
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
        cwd = _resolve_effective_cwd(session_key, fields)
        call_key = _extract_call_key(session_key, fields)

        loop_verdict = loop_breaker.before_tool_call(session_key, tool_name, tool_args, cwd)
        if loop_verdict["action"] == "block":
            _mark_pre_blocked(call_key)
            emit_debug_log(
                "hermes",
                "tool_blocked",
                {"ruleId": loop_verdict["ruleId"], "tool": tool_name},
            )
            return _make_block_response(loop_verdict["ruleId"], loop_verdict["reason"])

        if cwd is not None:
            wt_verdict = inspect_worktree_relative_path(tool_name, tool_args, cwd, spec_dir=spec_dir)
            if wt_verdict["action"] == "block":
                loop_breaker.record_outcome(
                    session_key, tool_name, tool_args, failed=True, cwd=cwd
                )
                _mark_pre_blocked(call_key)
                emit_debug_log(
                    "hermes",
                    "tool_blocked",
                    {"ruleId": wt_verdict["ruleId"], "tool": tool_name},
                )
                return _make_block_response(wt_verdict["ruleId"], wt_verdict["reason"])

        verdict = inspect_tool_call(tool_name, tool_args, spec_dir=spec_dir)
        if verdict["action"] == "block":
            _mark_pre_blocked(call_key)
            emit_debug_log(
                "hermes",
                "tool_blocked",
                {"ruleId": verdict["ruleId"], "tool": tool_name},
            )
            return _make_block_response(verdict["ruleId"], verdict["reason"])
        return None

    def _on_post_tool_call(*args: Any, **kwargs: Any) -> None:
        fields = _hook_fields(args, kwargs)
        session_key, _ = _session_key_from(fields)
        call_key = _extract_call_key(session_key, fields)
        if call_key is not None and call_key in pre_blocked_calls:
            pre_blocked_calls.pop(call_key, None)
            return None
        # Native Hermes emits post_tool_call with status="blocked" after pre_tool_call blocks.
        # Never double-count a pre_tool_call block as a second LP1 strike (even without call_id).
        if _is_blocked_status(fields):
            return None
        model_id, provider_id = _resolve_active_model(fields, remember=False)
        profile = lookup(model_id, provider_id)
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
        cwd = _resolve_effective_cwd(session_key, fields)
        failed = _is_tool_call_error(fields)
        loop_breaker.record_outcome(session_key, tool_name, tool_args, failed=failed, cwd=cwd)
        return None

    def _on_session_cleanup(*args: Any, **kwargs: Any) -> None:
        """Clear per-session LP1/model/cwd state on true session finalize/delete boundaries."""
        fields = _hook_fields(args, kwargs)
        session_key, has_explicit_sid = _session_key_from(fields)
        if has_explicit_sid:
            _cleanup_session(session_key)
        deleted_ids = fields.get("deleted_ids")
        if isinstance(deleted_ids, Iterable) and not isinstance(deleted_ids, (str, bytes)):
            for raw_id in deleted_ids:
                if isinstance(raw_id, str) and raw_id.strip():
                    _cleanup_session(raw_id.strip())
        return None

    registered: list[str] = []
    if _register_middleware_if_supported(ctx, _LLM_REQUEST_MIDDLEWARE, _on_llm_request_middleware):
        registered.append(f"middleware:{_LLM_REQUEST_MIDDLEWARE}")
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
    for hook in _CANDIDATE_SESSION_CLEANUP_HOOKS:
        if _register_if_supported(ctx, hook, _on_session_cleanup, supported_hooks):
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
