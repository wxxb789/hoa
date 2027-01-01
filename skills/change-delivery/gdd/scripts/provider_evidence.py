"""Typed evidence that the model provider failed a run: quota, rate limit, overload or outage.

A route decides from the structured fields of one parsed event, never from message or stderr text.
A Host may fill a typed field from the message's wording: such a field never decides on its own,
so some real failures go unrecorded (references/transport.md lists them). The runner records the
result as `state.json` `provider_failure`, and `gdd_kernel_types.run_record` reads it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, TypedDict

# Omo's `providerDiagnostic.category` values that are provider-side, besides `quota`.
_OMO_CATEGORIES = ("rate_limit", "provider_unavailable", "network")
# Pi's diagnostics that carry a failed request's status or exception name; its other APIs type nothing.
_PI_DIAGNOSTICS = ("bedrock_response_failure", "pi_messages_response_failure")
_BEDROCK_CODES = ("ThrottlingException", "ServiceUnavailableException", "InternalServerException",
                  "ModelStreamErrorException")
_MESSAGE_KINDS = (*_OMO_CATEGORIES, *_BEDROCK_CODES)
# OMP fills `errorStatus` from the message when a failure has no HTTP status of its own. It sets bit
# 1024 of `errorId` (packages/ai/src/error/flags.ts; 4096 marks a bit field) when it will not retry an
# HTTP error response, such as one that said `x-should-retry: false`, so only then is the status read.
# Its usage-limit class can come from the wording, so that is never read.
_OMP_NO_RETRY_RESPONSE = 4096 | 1024


class ProviderFailure(TypedDict):
    status: int | None  # the HTTP error status, 400 or more
    kind: str | None  # the Host's own error kind
    source: str  # the event type that carried it


def provider_failure(
    source: str,
    status: object,
    kind: object,
    *,
    kinds: Collection[str],
    quota: Collection[str] = (),
) -> ProviderFailure | None:
    """The evidence in one event's typed `status` and `kind`, or None.

    A `quota` kind counts whatever the status (an exhausted balance can be a 400). Otherwise an HTTP
    error status decides, 402, 429 or 5xx, and without one the kind must be in `kinds`.
    """
    code = status if type(status) is int and status >= 400 else None
    name = kind if isinstance(kind, str) and kind else None
    failed = name in quota or (name in kinds if code is None else code in (402, 429) or code >= 500)
    return {"status": code, "kind": name, "source": source} if failed else None


def message_failure(message: Mapping[str, Any]) -> ProviderFailure | None:
    """The evidence on a failed assistant message of the stream OMP, Pi and Omo share."""
    status, kind = None, None
    error_id = message.get("errorId")  # OMP
    if isinstance(error_id, int) and error_id & _OMP_NO_RETRY_RESPONSE == _OMP_NO_RETRY_RESPONSE:
        status = message.get("errorStatus")
    diagnostic = message.get("providerDiagnostic")  # Omo; its `errorCause` can come from the wording
    if isinstance(diagnostic, dict):
        status, kind = diagnostic.get("httpStatus"), diagnostic.get("category")
    entries = message.get("diagnostics")  # Pi and Omo
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict) or not isinstance(details := entry.get("details"), dict):
            continue
        if entry.get("type") in _PI_DIAGNOSTICS:
            status, kind = details.get("status", status), details.get("errorCode", kind)
        elif entry.get("type") == "provider_retry_failure":  # Omo's Anthropic API
            status = details.get("statusCode", status)
    return provider_failure("message_end", status, kind, kinds=_MESSAGE_KINDS, quota=("quota",))
