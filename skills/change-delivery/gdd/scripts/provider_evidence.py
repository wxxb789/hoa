"""Typed evidence that the model provider failed a run: quota, rate limit, overload or outage.

A route decides from the structured fields of one parsed event, never from message or stderr text.
A Host may itself read a kind off the message: its quota classes count, its rate-limit and
transient ones do not. The runner records the result as `state.json` `provider_failure`
(references/transport.md), and `gdd_kernel_types.run_record` reads it.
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
# OMP's `errorId` is a bit field of error classes (its packages/ai/src/error/flags.ts) when bit 4096
# is set, else a bare HTTP status. These two bits are the class marker and its usage-limit class.
_OMP_USAGE_LIMIT = 4096 | 524288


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
    status, kind = message.get("errorStatus"), None  # OMP
    diagnostic = message.get("providerDiagnostic")  # Omo
    if isinstance(diagnostic, dict):
        status, kind = diagnostic.get("httpStatus"), diagnostic.get("category")
    entries = message.get("diagnostics")  # Pi
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, dict) and entry.get("type") in _PI_DIAGNOSTICS:
            details = entry.get("details")
            if isinstance(details, dict):
                status, kind = details.get("status", status), details.get("errorCode", kind)
    # A quota class outranks the Host's other typing: an exhausted balance can be a plain 400.
    cause, error_id = message.get("errorCause"), message.get("errorId")  # Omo, OMP
    if (isinstance(cause, dict) and cause.get("type") == "usage_limit") or (
        isinstance(error_id, int) and error_id & _OMP_USAGE_LIMIT == _OMP_USAGE_LIMIT
    ):
        kind = "usage_limit"
    return provider_failure(
        "message_end", status, kind, kinds=_MESSAGE_KINDS, quota=("quota", "usage_limit")
    )
