"""claude CLI route for gdd's shared runner."""
from __future__ import annotations

import json
import uuid

from agent_run import Route, flags, obj, read_json, text_parts, tokens
from provider_evidence import provider_failure

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace
    from agent_run import Acc, Event


# Provider-side `error` values of an API-error message, and kinds of a `result` that ended on one.
_MESSAGE_KINDS = ("rate_limit", "server_error")
_RESULT_KINDS = ("rate_limit_error", "overloaded_error", "api_error", "connection_failed", "request_timeout")


def fold_claude(acc: Acc, event: Event) -> None:
    kind, message = event.get("type"), obj(event, "message")
    if kind == "system" and event.get("subtype") == "init":
        acc["session_id"] = event.get("session_id") or acc["session_id"]
        if isinstance(event.get("model"), str) and event["model"].strip():
            acc["observed_model"] = event["model"].strip()
        if isinstance(event.get("provider"), str) and event["provider"].strip():
            acc["observed_provider"] = event["provider"].strip()
    elif kind == "assistant":
        blocks = [b for b in message.get("content") or [] if isinstance(b, dict)]
        acc["tool_calls"] += sum(b.get("type") == "tool_use" and b.get("name") != "StructuredOutput" for b in blocks)
        acc["answer"] = acc["report"] = text_parts(blocks) or acc["answer"]
        if isinstance(message.get("model"), str) and message["model"].strip():
            acc["observed_model"] = message["model"].strip()
        if isinstance(message.get("provider"), str) and message["provider"].strip():
            acc["observed_provider"] = message["provider"].strip()
        if not event.get("parent_tool_use_id"):  # a sub-agent's requests are not the run's
            # A real reply has neither field and clears the evidence. An exhausted balance is HTTP 400:
            # only this message's `error` types it.
            acc["provider_failure"] = provider_failure(
                kind, event.get("api_error_status"), event.get("error"), kinds=_MESSAGE_KINDS,
                quota=("billing_error",))
    elif kind == "result":
        ok = event.get("subtype") == "success" and event.get("is_error") is False
        acc["success_marker"] = "success" if ok else str(event.get("terminal_reason") or event.get("subtype"))
        acc["answer"], acc["structured"] = str(event.get("result") or acc["answer"]), event.get("structured_output")
        acc["turns"], acc["error"] = int(event.get("num_turns") or 0), "" if ok else acc["answer"]
        acc["usage"] = tokens(event.get("usage"), "input_tokens", "output_tokens", "cache_read_input_tokens",
                              "cache_read_input_tokens", "cache_creation_input_tokens")
        cost = event.get("total_cost_usd")
        acc["cost_usd"] = round(cost, 6) if isinstance(cost, (int, float)) else acc["cost_usd"]
        found = provider_failure(
            kind, event.get("api_error_status"), event.get("api_error_type") or event.get("api_error"),
            kinds=_RESULT_KINDS, quota=("billing_error",))
        carried = acc["provider_failure"] if event.get("terminal_reason") == "api_error" else None
        acc["provider_failure"] = None if ok else found or carried


def claude_argv(args: Namespace, extra: list[str]) -> list[str]:
    session = ["--resume", args.resume] if args.resume else ["--session-id", str(uuid.uuid4())]
    schema = args.schema and json.dumps(read_json(args.schema), separators=(",", ":"))
    return ["-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions", *session,
            *flags(("--model", args.model), ("--effort", args.thinking), ("--json-schema", schema)), *extra]


ROUTE = Route("claude", "stdin", claude_argv, fold_claude, "the result event outcome",
              lambda marker: marker == "success")
