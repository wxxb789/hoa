"""opencode CLI route for gdd's shared runner."""
from __future__ import annotations

from agent_run import Route, add_usage, die, flags, obj, sanitize, tokens
from provider_evidence import provider_failure

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace
    from agent_run import Acc, Event


# OpenCode's `error.type` values for an exhausted quota or budget, and the others that count without an
# HTTP error status. Without one, its rate-limit and internal kinds are read off the message.
_QUOTA_KINDS = ("provider.quota", "provider.budget-limit", "provider.model-budget-limit", "provider.free-limit",
                "provider.go-limit", "provider.go-active", "provider.chatgpt-limit",
                "provider.chatgpt-workspace-limit")
_KINDS = ("provider.transport", "provider.timeout")


def fold_opencode(acc: Acc, event: Event) -> None:
    """`step_finish` per step; the answer is the text after the last `step_start`; an `error` sticks."""
    kind, part = event.get("type"), obj(event, "part")
    for src in (event, part):
        if isinstance(src, dict):
            model_val = src.get("modelID") or src.get("model")
            if isinstance(model_val, str) and model_val.strip():
                acc["observed_model"] = model_val.strip()
            prov_val = src.get("providerID") or src.get("provider")
            if isinstance(prov_val, str) and prov_val.strip():
                acc["observed_provider"] = prov_val.strip()
    acc["session_id"] = acc["session_id"] or str(event.get("sessionID") or "")
    if kind == "step_start":
        acc["answer"] = ""
    elif kind == "text":
        acc["answer"] += str(part.get("text") or "")
    elif kind == "tool_use":
        acc["tool_calls"] += 1
    elif kind == "step_finish":
        acc["turns"] += 1
        acc["success_marker"] = "error" if acc["success_marker"] == "error" else part.get("reason")
        count = obj(part, "tokens")
        cache = obj(count, "cache")
        usage = tokens({**count, "cache_read": cache.get("read"), "cache_write": cache.get("write")}, "input",
                       "output", "cache_read", "reasoning", "cache_read", "cache_write")
        add_usage(acc, usage)
        if isinstance(part.get("cost"), (int, float)):
            acc["cost_usd"] = round((acc["cost_usd"] or 0) + part["cost"], 6)
    elif kind == "error":
        error = obj(event, "error")
        acc["success_marker"], acc["error"] = "error", str(error.get("message") or error.get("type") or "error event")
        acc["provider_failure"] = provider_failure(
            kind, error.get("status"), error.get("type"), kinds=_KINDS, quota=_QUOTA_KINDS)


def opencode_argv(args: Namespace, extra: list[str]) -> list[str]:
    """--standalone runs a private server inside this process tree, so kill and liveness reach the work."""
    if args.thinking and not args.model:
        die("start: --thinking on the opencode route needs --model (thinking is the #variant suffix)")
    model = args.model and (f"{args.model}#{args.thinking}" if args.thinking else args.model)
    return ["run", "--standalone", "--format", "json", "--auto", "--title", sanitize(args.name),
            *flags(("-s", args.resume), ("-m", model)), *extra]


ROUTE = Route("opencode", "argv", opencode_argv, fold_opencode, "the last step_finish reason",
              lambda marker: marker == "stop")
