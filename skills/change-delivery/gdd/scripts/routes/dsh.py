"""dsh CLI route for gdd's shared runner."""
from __future__ import annotations

import os

from agent_run import Route, die, obj
from provider_evidence import provider_failure

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace
    from agent_run import Acc, Event


# The one `LlmFailure.code` that counts without an HTTP status: both DSH adapters raise it from the
# stream's shape. Its pi-ai adapter reads the other codes off the message wording, quota codes even
# on an HTTP 400, and `--json` does not name the adapter.
_CODES = ("STREAM_CLOSED",)


def fold_dsh(acc: Acc, event: Event) -> None:
    kind = event.get("type")
    if isinstance(event.get("model"), str) and event["model"].strip():
        acc["observed_model"] = event["model"].strip()
    if isinstance(event.get("provider"), str) and event["provider"].strip():
        acc["observed_provider"] = event["provider"].strip()
    if kind == "session":
        acc["session_id"] = event.get("sessionId") or acc["session_id"]
    elif kind == "tool_call":
        acc["tool_calls"] += 1
    elif kind == "status":
        acc["turns"] += event.get("phase") == "turn_end"
        usage = event.get("usage")
        if isinstance(usage, dict):
            acc["usage"] = {"input_tokens": int(usage.get("inputTokens") or 0),
                            "output_tokens": int(usage.get("outputTokens") or 0),
                            "cache_read_tokens": int(usage.get("cacheReadTokens") or 0),
                            "total_tokens": int(usage.get("totalTokens") or 0)}
    elif kind == "text" and acc["success_marker"] is None and event.get("text"):
        acc["answer"] = str(event["text"])
    elif kind == "final":
        acc["answer"] = str(event.get("text") or acc["answer"])
        reason = obj(event, "reason")
        acc["success_marker"] = reason.get("kind")
        error = obj(reason, "error")  # the turn's `LlmFailure`, when it ended on one
        acc["provider_failure"] = provider_failure(
            kind, error.get("status"), error.get("code"), kinds=_CODES)
    elif kind == "error":
        acc["error"] = str(event.get("message") or "error event")


def dsh_argv(args: Namespace, extra: list[str]) -> list[str]:
    policy = os.environ.get("DSH_APPROVAL_POLICY") or "never"
    if policy != "never":
        die(f"start: DSH_APPROVAL_POLICY={policy!r} is refused: a detached run has no approval channel")
    argv = ["--profile", os.environ.get("DSH_RUN_PROFILE") or "headless", *extra, "--json"]
    argv += ["--session-id", args.resume] if args.resume else []
    mode = os.environ.get("DSH_PERMISSION_MODE") or "workspace-write"
    return argv + ["--permission-mode", mode, "--approval-policy", "never", "-"]


def prepare(args: Namespace) -> None:
    for field in ("model", "thinking"):
        if getattr(args, field):
            die(f"start: --{field} is not supported on the DSH route")


ROUTE = Route("dsh", "stdin", dsh_argv, fold_dsh, "the last final.reason.kind", lambda marker: marker == "completed",
              scrub_env=("DSH_PROFILE", "DSH_PROFILE_DIR", "DSH_SESSION_ID"),
              prepare=prepare, legacy=("session_id",), resume=True)
