"""`provider_failure`: each route's parser, the `state.json` it writes and the kernel's reader.

The event rows have the shapes the Hosts emit, as recorded against a fake provider; `dsh` follows
its `--json` source. `BAIT` is the message of a request the provider refused as invalid.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import agent_run
import pytest
import stage_result
from gdd_kernel import classify
from gdd_kernel_types import RunRecord, RunStateError, run_record
from runner_cases import HERE, RunnerCase, read, write

BAIT = "the prompt mentions 429 rate limit, quota and overloaded"
USAGE_LIMIT = {"type": "usage_limit", "scope": "account"}

type Events = list[dict[str, object]]


def claude_reply(text: str, **fields: object) -> dict[str, object]:
    message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": message, **fields}


def claude_error(status: int | None, error: str, **fields: object) -> dict[str, object]:
    return claude_reply(
        "API Error", is_api_error_message=True, api_error_status=status, error=error, **fields
    )


def claude_result(status: int | None, **fields: object) -> dict[str, object]:
    return {"type": "result", "subtype": "success", "is_error": True, "terminal_reason": "api_error",
            "api_error_status": status, "result": BAIT, **fields}


def copilot(kind: str, agent: str = "", **data: object) -> dict[str, object]:
    return {"type": kind, "data": data, **({"agentId": agent} if agent else {})}


def reply(stop: str = "error", /, **message: object) -> dict[str, object]:
    """The assistant `message_end` that OMP, Pi and Omo share."""
    return {"type": "message_end",
            "message": {"role": "assistant", "stopReason": stop, "content": [], **message}}


def diagnosed(category: str, status: int | None = None, **message: object) -> dict[str, object]:
    http = {} if status is None else {"httpStatus": status}
    diagnostic = {"category": category, "evidence": "structured_code", **http}
    return reply(providerDiagnostic=diagnostic, errorMessage=BAIT, **message)


def pi_diagnostic(kind: str, **details: object) -> dict[str, object]:
    return reply(errorMessage=BAIT, diagnostics=[{"type": kind, "details": details}])


def dsh_final(kind: str, **error: object) -> dict[str, object]:
    reason = {"kind": kind, **({"error": {"message": BAIT, **error}} if error else {})}
    return {"type": "final", "sessionId": "s1", "reason": reason, "text": BAIT}


def opencode_error(kind: str, status: int | None = None) -> dict[str, object]:
    http = {} if status is None else {"status": status}
    return {"type": "error", "error": {"type": kind, "message": BAIT, **http}}


def evidence(source: str, status: int | None, kind: str | None) -> dict[str, object]:
    return {"status": status, "kind": kind, "source": source}


CASES: dict[str, tuple[str, Events, dict[str, object] | None]] = {
    "claude-rate-limit": (
        "claude",
        [claude_error(429, "rate_limit"), claude_result(429, api_error_type="rate_limit_error")],
        evidence("result", 429, "rate_limit_error"),
    ),
    "claude-unreachable": (
        "claude",
        [claude_error(None, "server_error"), claude_result(None, api_error="connection_failed")],
        evidence("result", None, "connection_failed"),
    ),
    "claude-typed-balance": (
        "claude",
        [claude_error(400, "billing_error"), claude_result(400, api_error_type="billing_error")],
        evidence("result", 400, "billing_error"),
    ),
    # Claude types this one from the wording; the provider typed the request as invalid.
    "claude-balance-wording": (
        "claude",
        [claude_error(400, "billing_error"),
         claude_result(400, api_error_type="invalid_request_error")],
        None,
    ),
    "claude-balance-wording-without-result": (
        "claude", [claude_error(400, "billing_error")], None
    ),
    "claude-max-turns": (
        "claude",
        [claude_reply(BAIT),
         {"type": "result", "subtype": "error_max_turns", "is_error": True, "result": BAIT}],
        None,
    ),
    "codex-has-no-typed-field": (
        "codex",
        [{"type": "error", "message": "exceeded retry limit, last status: 429 Too Many Requests"},
         {"type": "turn.failed", "error": {"message": "unexpected status 503 Service Unavailable"}}],
        None,
    ),
    "codex-invalid-request": ("codex", [{"type": "turn.failed", "error": {"message": BAIT}}], None),
    "copilot-rate-limit": (
        "copilot",
        [copilot("model.call_final_result", result="http_429"),
         copilot("session.error", errorType="rate_limit", statusCode=429,
                 providerErrorType="rate_limit_exceeded", message=BAIT)],
        evidence("session.error", 429, "rate_limit"),
    ),
    "copilot-overloaded": (
        "copilot",
        [copilot("session.error", errorType="query", statusCode=529,
                 providerErrorType="overloaded_error", message=BAIT)],
        evidence("session.error", 529, "overloaded_error"),
    ),
    "copilot-unreachable": (
        "copilot",
        [copilot("model.call_final_result", result="transport_error"),
         copilot("session.error", errorType="query", message=BAIT)],
        evidence("model.call_final_result", None, "transport_error"),
    ),
    "copilot-invalid-request": (
        "copilot",
        [copilot("model.call_final_result", result="http_400"),
         copilot("session.error", errorType="query", statusCode=400,
                 providerErrorType="invalid_request_error", message=BAIT)],
        None,
    ),
    "copilot-recovered": (
        "copilot",
        [copilot("model.call_final_result", result="http_429"),
         copilot("model.call_final_result", result="success")],
        None,
    ),
    "copilot-subagent": (
        "copilot",
        [copilot("model.call_final_result", agent="a1", result="http_429"),
         copilot("session.error", agent="a1", errorType="rate_limit", statusCode=429)],
        None,
    ),
    "dsh-rate-limit": (
        "dsh",
        [dsh_final("error", code="RATE_LIMIT", status=429)],
        evidence("final", 429, "RATE_LIMIT"),
    ),
    "dsh-cut-stream": (
        "dsh", [dsh_final("error", code="STREAM_CLOSED")], evidence("final", None, "STREAM_CLOSED")
    ),
    "dsh-quota": (
        "dsh", [dsh_final("error", code="QUOTA", status=402)], evidence("final", 402, "QUOTA")
    ),
    # DSH also types these codes from the wording, so only a status counts for them.
    "dsh-quota-wording": ("dsh", [dsh_final("error", code="QUOTA", status=400)], None),
    "dsh-rate-limit-wording": ("dsh", [dsh_final("error", code="RATE_LIMIT")], None),
    "dsh-aborted": ("dsh", [dsh_final("aborted")], None),
    "dsh-runner-error": ("dsh", [{"type": "error", "message": BAIT}], None),
    "omo-rate-limit": (
        "omo", [diagnosed("rate_limit", 429)], evidence("message_end", 429, "rate_limit")
    ),
    "omo-unreachable": ("omo", [diagnosed("network")], evidence("message_end", None, "network")),
    "omo-quota": ("omo", [diagnosed("quota")], evidence("message_end", None, "quota")),
    # Omo's Anthropic API leaves `providerDiagnostic` off a 429 it words as a quota.
    "omo-quota-status": (
        "omo",
        [reply(errorCause=USAGE_LIMIT, errorMessage=BAIT, diagnostics=[
            {"type": "provider_retry_failure", "details": {"statusCode": 429}}])],
        evidence("message_end", 429, None),
    ),
    # Omo reads its usage-limit cause off the wording.
    "omo-quota-wording": (
        "omo", [diagnosed("invalid_request", 400, errorCause=USAGE_LIMIT)], None
    ),
    "omo-quota-wording-untyped": (
        "omo", [reply(errorCause=USAGE_LIMIT, errorMessage=BAIT)], None
    ),
    "omp-rate-limit": (
        "omp",
        [reply(errorStatus=429, errorId=136192, errorMessage=BAIT)],
        evidence("message_end", 429, None),
    ),
    # An error with no status of its own: OMP fills `errorStatus` from the message. A real 429 or
    # 5xx response without the no-retry bit looks the same, so neither is recorded.
    "omp-status-off-the-message": (
        "omp", [reply(errorStatus=503, errorId=135168, errorMessage=BAIT)], None
    ),
    "omp-bare-status-off-the-message": (
        "omp", [reply(errorStatus=599, errorId=599, errorMessage=BAIT)], None
    ),
    # Its usage-limit class comes from the wording as well.
    "omp-quota-wording": (
        "omp", [reply(errorStatus=400, errorId=528384, errorMessage=BAIT)], None
    ),
    "omp-quota-and-status-wording": (
        "omp", [reply(errorStatus=429, errorId=659456, errorMessage=BAIT)], None
    ),
    "omp-output-limit": ("omp", [reply("length", errorMessage=BAIT)], None),
    "omp-recovered": (
        "omp",
        [reply(errorStatus=429, errorId=136192), reply("stop"), reply("aborted")],
        None,
    ),
    "opencode-rate-limit": (
        "opencode",
        [opencode_error("provider.rate-limit", 429)],
        evidence("error", 429, "provider.rate-limit"),
    ),
    "opencode-unreachable": (
        "opencode",
        [opencode_error("provider.transport")],
        evidence("error", None, "provider.transport"),
    ),
    # OpenCode also takes a quota code out of the message, so only the status counts.
    "opencode-quota-wording": ("opencode", [opencode_error("provider.quota", 400)], None),
    "opencode-stream-error": ("opencode", [opencode_error("provider.rate-limit", 200)], None),
    "opencode-quota": (
        "opencode",
        [opencode_error("provider.quota", 402)],
        evidence("error", 402, "provider.quota"),
    ),
    "opencode-no-route": ("opencode", [opencode_error("provider.no-route")], None),
    "pi-bedrock-throttled": (
        "pi",
        [pi_diagnostic("bedrock_response_failure", status=429, errorCode="ThrottlingException")],
        evidence("message_end", 429, "ThrottlingException"),
    ),
    "pi-messages-unavailable": (
        "pi",
        [pi_diagnostic("pi_messages_response_failure", status=503)],
        evidence("message_end", 503, None),
    ),
    "pi-bedrock-invalid-request": (
        "pi",
        [pi_diagnostic("bedrock_response_failure", status=400, errorCode="ValidationException")],
        None,
    ),
    "pi-untyped-api": ("pi", [reply(errorMessage=f"429: {BAIT}")], None),
}


@pytest.mark.parametrize(("route", "events", "expected"), CASES.values(), ids=CASES)
def test_route_records_typed_provider_evidence(
    tmp_path: Path, route: str, events: Events, expected: dict[str, object] | None
) -> None:
    spec = agent_run.load_route(route)
    acc = agent_run.new_acc()
    for event in events:
        agent_run.fold_line(spec, acc, json.dumps(event))
    state = agent_run.finalize(str(tmp_path), 1, acc, spec=spec)
    assert state["provider_failure"] == expected
    assert classify(run_record(state)) == ("provider" if expected else "agent_error")


RECORDED = evidence("message_end", 429, None)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({"state": "failed", "exit": 1, "provider_failure": RECORDED},
         RunRecord("failed", 1, provider_failure=True)),
        ({"state": "failed", "exit": 1, "error": BAIT, "errors": [BAIT, "second"]},
         RunRecord("failed", 1, error=f"{BAIT}\nsecond")),
        ({"state": "failed", "exit": -1, "stale_recovered": True, "stream_incomplete": True},
         RunRecord("failed", -1, True, True)),
        ({"state": "done", "exit": 0, "provider_failure": None}, RunRecord("done", 0)),
        ({"state": "starting"}, RunRecord("unknown")),
        ({}, RunRecord("unknown")),
    ],
)
def test_run_record_reads_state_json(state: dict[str, object], expected: RunRecord) -> None:
    assert run_record(state) == expected


def test_run_record_appends_the_stderr_tail_to_the_error_text() -> None:
    assert run_record({"error": "boom"}, "trace").error == "boom\ntrace"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("exit", "1"),
        ("exit", True),
        ("stale_recovered", "yes"),
        ("stream_incomplete", 1),
        ("provider_failure", True),
        ("provider_failure", "429"),
        ("provider_failure", {}),
        ("provider_failure", {"status": "429", "kind": None, "source": "result"}),
        ("provider_failure", {"status": True, "kind": None, "source": "result"}),
        ("provider_failure", {"status": 200, "kind": None, "source": "result"}),
        ("provider_failure", {"status": None, "kind": None, "source": "result"}),
        ("provider_failure", {"status": 429, "kind": None}),
    ],
)
def test_run_record_names_the_key_of_a_bad_shape(key: str, value: object) -> None:
    with pytest.raises(RunStateError) as error:
        run_record({"state": "failed", key: value})
    assert error.value.key == key


class ProviderEvidenceRunnerTests(RunnerCase):
    def test_detached_run_records_the_evidence_of_an_exit_zero_failure(self) -> None:
        # Pi exits 0 on a provider error; only its last stopReason says the run failed.
        stream = os.path.join(self.tmp, "outage.ndjson")
        throttled = pi_diagnostic("bedrock_response_failure", status=429)
        write(stream, json.dumps(throttled) + "\n")
        self.start("outage", "pi", env={"STUB_FIXTURE": stream})
        state = self.finished("outage")
        schema = json.loads(read(os.path.join(HERE, "state.schema.json")))
        self.assertEqual(stage_result.error(state, schema), "")
        self.assertEqual((state["state"], state["exit"]), ("failed", 0), state)
        self.assertEqual(state["provider_failure"], evidence("message_end", 429, None))
        self.assertEqual(classify(run_record(state)), "provider")
