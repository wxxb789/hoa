"""GitHub Copilot CLI route for gdd's shared runner."""
from __future__ import annotations

import uuid

import skill_config
from agent_run import Route, die, flags
from provider_evidence import provider_failure

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace
    from agent_run import Acc, Event


# Provider-side values of `session.error`: Copilot's `errorType`, then the endpoint's `providerErrorType`.
_ERROR_TYPES = ("rate_limit", "quota", "capacity")
_QUOTA_KINDS = ("quota", "insufficient_quota", "billing_error")
_ERROR_KINDS = ("rate_limit", "capacity", "rate_limit_error", "rate_limit_exceeded", "overloaded_error",
                "server_error", "api_error")


def usage_summary(usage: Event) -> Event:
    summary = {key: value for key in ("premiumRequests", "totalApiDurationMs", "sessionDurationMs")
               if type(value := usage.get(key)) in (int, float)}
    if isinstance(changes := usage.get("codeChanges"), dict):
        counts = {key: value for key in ("linesAdded", "linesRemoved") if type(value := changes.get(key)) is int}
        if isinstance(files := changes.get("filesModified"), list):
            counts["filesModifiedCount"] = len(files)
        if counts:
            summary["codeChanges"] = counts
    return summary


def fold_copilot(acc: Acc, event: Event) -> None:
    kind, data = event.get("type"), event.get("data")
    data = data if isinstance(data, dict) else {}
    for src in (event, data):
        if isinstance(model := src.get("model"), str) and model.strip():
            acc["observed_model"] = model.strip()
        if isinstance(provider := src.get("provider"), str) and provider.strip():
            acc["observed_provider"] = provider.strip()
    if kind in ("session.start", "session.resume", "assistant.message"):
        if isinstance(provider := data.get("providerId"), str) and provider.strip():
            acc["observed_provider"] = provider.strip()
    if kind in ("session.start", "session.resume"):
        acc["session_id"] = data.get("sessionId") or acc["session_id"]
        if isinstance(model := data.get("selectedModel"), str) and model.strip():
            acc["observed_model"] = model.strip()
    elif kind == "assistant.message":
        acc["answer"] = str(data.get("content") or "") or acc["answer"]
    elif kind == "assistant.turn_end":
        acc["turns"] += 1
    elif kind == "tool.execution_start":
        acc["tool_calls"] += 1
    elif kind == "model.call_final_result" and not event.get("agentId"):  # ends every request, successful too
        acc["provider_failure"] = provider_failure(
            kind, None, data.get("result"), kinds=("transport_error", "http_429", "http_5xx"))
    elif kind == "session.error":
        acc["error"] = str(data.get("message") or kind)
        if not event.get("agentId"):  # a sub-agent's failure is not the run's
            error_type = data.get("errorType")
            found = provider_failure(
                kind, data.get("statusCode"),
                error_type if error_type in _ERROR_TYPES else data.get("providerErrorType"),
                kinds=_ERROR_KINDS, quota=_QUOTA_KINDS)
            acc["provider_failure"] = found or acc["provider_failure"]  # a transport outage has neither
    elif kind == "session.mcp_server_status_changed" and (telemetry := acc.get("telemetry")) is not None:
        server, status = data.get("serverName"), data.get("status")
        if isinstance(server, str) and server and isinstance(status, str) and status:
            telemetry.setdefault("mcp_server_status", {})[server] = status
    elif kind == "result":
        acc["session_id"] = event.get("sessionId") or acc["session_id"]
        acc["success_marker"] = event.get("exitCode")
        if (telemetry := acc.get("telemetry")) is not None and isinstance(usage := event.get("usage"), dict):
            if summary := usage_summary(usage):
                telemetry["copilot_usage"] = summary


def copilot_argv(args: Namespace, extra: list[str]) -> list[str]:
    options = {arg.partition("=")[0] for arg in extra if arg.startswith("-")}
    if reserved := options & {"--session-id", "--resume", "-r", "--continue"}:
        die(f"start: Copilot {' / '.join(sorted(reserved))} in --extra is not supported; use gdd --resume ID")
    if "--trust-folder" in options:
        if args.resume:
            die("start: Copilot --trust-folder cannot be combined with --resume; trust the directory in Copilot first")
        session = []  # Copilot also refuses --trust-folder with --session-id.
    else:
        session = ["--resume", args.resume] if args.resume else ["--session-id", str(uuid.uuid4())]
    custom_agent = None
    if "--agent" not in options:
        try:
            custom_agent = skill_config.resolve("gdd", "GDD_COPILOT_AGENT")
        except skill_config.ConfigError as exc:
            die(f"start: {exc}")
    return ["--output-format", "json", "--allow-all", "--no-ask-user",
            "--no-eager-powershell-resolution", "--no-auto-update",
            *flags(("--model", args.model), ("--reasoning-effort", args.thinking), ("--agent", custom_agent)),
            *session, *extra, "--prompt"]


ROUTE = Route("copilot", "argv", copilot_argv, fold_copilot, "result.exitCode",
              lambda marker: type(marker) is int and marker == 0, windows_native=True,
              telemetry_key="GDD_COPILOT_TELEMETRY", resume=True)
