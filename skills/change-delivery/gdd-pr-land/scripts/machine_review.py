"""Provider-independent machine-review evidence schema (stdlib only).

The digest proves the embedded report's integrity, not reviewer identity or that
an LLM ran. Operators must retain the actual invocation and its report artifact.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import NoReturn, TypeGuard

DEFAULT_MARKER = "machine-review-state:v1"
FULL_SHA = re.compile(r"[0-9a-fA-F]{40}\Z")
REPORT_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
RESPONSES_APIS = {"openai-responses", "azure-openai-responses", "openai-codex-responses"}


class EvidenceError(ValueError):
    pass


def full_sha(value: object) -> bool:
    return isinstance(value, str) and FULL_SHA.fullmatch(value) is not None


def nonempty_text(value: object) -> TypeGuard[str]:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        return False
    return True


def report_digest(report: str) -> str:
    """Hash exact UTF-8 bytes: no newline or Unicode normalization."""
    return hashlib.sha256(report.encode("utf-8", errors="strict")).hexdigest()


def validate_marker(marker: object) -> str:
    if not isinstance(marker, str) or re.fullmatch(r"[A-Za-z0-9_.:-]+", marker) is None:
        raise EvidenceError("marker must be a nonempty token (letters, digits, _, ., :, -)")
    return marker


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise EvidenceError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _reject_constant(value: str) -> NoReturn:
    raise EvidenceError(f"non-JSON constant: {value}")


def parse_marker(body: object, marker: str = DEFAULT_MARKER) -> dict:
    """Parse only the first marker occurrence; never rescue malformed evidence.

    Accept a marker followed immediately by whitespace and JSON, optionally
    enclosed in an HTML comment. Do not scan ahead for a brace: that can turn a
    malformed array or prose into apparently valid evidence.
    """
    validate_marker(marker)
    if not isinstance(body, str) or marker not in body:
        raise EvidenceError("marker absent")
    start = body.index(marker) + len(marker)
    tail = body[start:].lstrip()
    try:
        obj, end = json.JSONDecoder(
            object_pairs_hook=_unique_object, parse_constant=_reject_constant
        ).raw_decode(tail)
    except (ValueError, RecursionError) as exc:
        raise EvidenceError(f"marker unparsable: {exc}") from exc
    suffix = tail[end:].lstrip()
    prefix = body[: start - len(marker)].rstrip()
    if prefix.endswith("<!--"):
        if not suffix.startswith("-->"):
            raise EvidenceError("marker HTML comment not closed immediately after JSON")
    elif suffix:
        raise EvidenceError("unexpected text after marker JSON")
    if not isinstance(obj, dict):
        raise EvidenceError("marker JSON must be an object")
    return obj


def review_facts(evidence: object, head_sha: str) -> dict:
    """Fail closed on any missing/malformed field; current head must match exactly."""
    review = evidence.get("code_review") if isinstance(evidence, dict) else None
    if not isinstance(review, dict):
        review = {}
        schema_errors = ["code_review object"]
    else:
        schema_errors = []
    status = review.get("status")
    findings = review.get("has_any_findings")
    blocking = review.get("has_blocking_findings")
    commit_sha = review.get("commit_sha")
    model = review.get("model")
    provider = review.get("provider")
    report = review.get("report")
    digest = review.get("report_sha256")
    head_match = full_sha(head_sha) and full_sha(commit_sha) and head_sha == commit_sha
    report_valid = nonempty_text(report)
    hash_match = (
        report_valid
        and isinstance(digest, str)
        and REPORT_SHA256.fullmatch(digest) is not None
        and report_digest(report) == digest
    )
    reasons = list(schema_errors)
    if not isinstance(status, str) or status != "completed":
        reasons.append("status")
    if not isinstance(findings, bool):
        reasons.append("findings")
    if not isinstance(blocking, bool) or blocking:
        reasons.append("blocking_findings")
    if findings is False and blocking is True:
        reasons.append("findings")
    if not head_match:
        reasons.append("sha")
    if not nonempty_text(model):
        reasons.append("model")
    if not nonempty_text(provider):
        reasons.append("provider")
    if not report_valid:
        reasons.append("report")
    if not hash_match:
        reasons.append("report_sha256")
    return {
        "pass": not reasons,
        "status": status,
        "has_any_findings": findings,
        "has_blocking_findings": blocking,
        "commit_sha": commit_sha,
        "head_match": head_match,
        "model": model,
        "provider": provider,
        "report_valid": report_valid,
        "report_sha256": digest,
        "hash_match": bool(hash_match),
        "reason": ",".join(reasons) if reasons else "ok",
    }


def make_evidence(report_bytes: bytes, head_sha: str, model: str, provider: str, findings: bool,
                  blocking_findings: bool) -> dict:
    """Create completed evidence without inferring the report's findings or severity."""
    if not isinstance(report_bytes, bytes):
        raise EvidenceError("report must be bytes")
    try:
        report = report_bytes.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise EvidenceError("report must be valid UTF-8") from exc
    if type(findings) is not bool:
        raise EvidenceError("findings must be an explicit boolean")
    if type(blocking_findings) is not bool:
        raise EvidenceError("blocking_findings must be an explicit boolean")
    evidence = {"code_review": {
        "status": "completed",
        "has_any_findings": findings,
        "has_blocking_findings": blocking_findings,
        "commit_sha": head_sha,
        "model": model,
        "provider": provider,
        "report": report,
        "report_sha256": report_digest(report),
    }}
    facts = review_facts(evidence, head_sha)
    # A completed report with blocking findings is valid evidence, never merge permission.
    if facts["reason"] not in {"ok", "blocking_findings"}:
        raise EvidenceError(f"invalid review evidence: {facts['reason']}")
    return evidence


def evidence_comment(evidence: dict, marker: str = DEFAULT_MARKER) -> str:
    """JSON escaping preserves report bytes while keeping HTML delimiters inert."""
    validate_marker(marker)
    payload = json.dumps(evidence, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    for char in "<>&":
        payload = payload.replace(char, f"\\u{ord(char):04x}")
    # Preambles and HTML delimiters can collide with supported custom tokens.
    return f"{marker} {payload}\n"


def validate_runtime_receipt(records: object, provider: object, model: object, transport: object,
                             api_ids: object) -> dict:
    """Verify actual pi identity and explicit lane transport; never infer from model spelling."""
    if not nonempty_text(provider) or not nonempty_text(model):
        raise EvidenceError("provider/model must be explicit nonempty IDs")
    if not isinstance(transport, str) or transport not in {"responses", "other"}:
        raise EvidenceError("transport must be explicitly responses or other")
    if not isinstance(api_ids, (list, tuple)) or not api_ids or not all(nonempty_text(api) for api in api_ids):
        raise EvidenceError("actual API IDs must be explicitly allowed")
    allowed = set(api_ids)
    if transport == "responses" and not allowed <= RESPONSES_APIS:
        raise EvidenceError("Responses lane API IDs must be supported Responses transports")
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise EvidenceError("session records must be objects")
    selected = [(r.get("provider"), r.get("modelId")) for r in records
                if r.get("type") == "model_change"]
    answers = [r["message"] for r in records if r.get("type") == "message"
               and isinstance(r.get("message"), dict) and r["message"].get("role") == "assistant"]
    requested = (provider, model)
    if not selected or any(pair != requested for pair in selected) or not answers:
        raise EvidenceError("resolved provider/model receipt missing or mismatched")
    if any((m.get("provider"), m.get("model")) != requested for m in answers):
        raise EvidenceError("assistant runtime provider/model mismatched")
    if any(not nonempty_text(m.get("api")) or m["api"] not in allowed for m in answers):
        raise EvidenceError("assistant runtime API is not allowed for this lane")
    if any(not isinstance(m.get("stopReason"), str)
           or m["stopReason"] not in {"stop", "toolUse", "deferred"} for m in answers):
        raise EvidenceError("review contains unknown/failed/aborted/truncated assistant output")
    if answers[-1]["stopReason"] != "stop":
        raise EvidenceError("final assistant response is not completed")
    content = answers[-1].get("content")
    if not isinstance(content, list) or not any(
        isinstance(block, dict) and block.get("type") == "text" and nonempty_text(block.get("text"))
        for block in content
    ):
        raise EvidenceError("completed final assistant response has no report text")
    return {"provider": provider, "model": model, "transport": transport,
            "apis": sorted({m["api"] for m in answers})}


RECEIPT_FORMATS = ("pi", "omp", "codex", "claude")


def validate_route_receipt(records: object, route_format: str, provider: object, model: object,
                           transport: object = None, api_ids: object = None) -> dict:
    """Validate a headless review session receipt for pi, omp, codex, or claude."""
    fmt = str(route_format or "pi").strip().lower()
    if fmt not in RECEIPT_FORMATS:
        raise EvidenceError(f"unsupported receipt format {route_format!r} (expected one of {', '.join(RECEIPT_FORMATS)})")
    if fmt == "pi":
        return validate_runtime_receipt(records, provider, model, transport, api_ids)
    if not nonempty_text(provider) or not nonempty_text(model):
        raise EvidenceError("provider/model must be explicit nonempty IDs")
    if not isinstance(records, list) or not records or not all(isinstance(r, dict) for r in records):
        raise EvidenceError("session records must be a non-empty list of objects")
    if fmt == "omp":
        answers = [
            r["message"] for r in records
            if r.get("type") == "message_end"
            and isinstance(r.get("message"), dict)
            and r["message"].get("role") == "assistant"
        ]
        if not answers:
            raise EvidenceError("omp receipt has no completed assistant message_end event")
        if any(m.get("stopReason") not in {"stop", "toolUse", "deferred"} for m in answers):
            raise EvidenceError("omp review contains failed/aborted/truncated assistant output")
        if answers[-1].get("stopReason") != "stop":
            raise EvidenceError("final omp assistant response is not completed")
        for m in answers:
            if m.get("provider") is not None and m.get("provider") != provider:
                raise EvidenceError("omp assistant provider mismatched")
            if m.get("model") is not None and m.get("model") != model:
                raise EvidenceError("omp assistant model mismatched")
        content = answers[-1].get("content")
        if not isinstance(content, list) or not any(
            isinstance(block, dict) and block.get("type") == "text" and nonempty_text(block.get("text"))
            for block in content
        ):
            raise EvidenceError("final omp assistant response has no report text")
        return {"route": "omp", "provider": provider, "model": model, "turns": len(answers)}
    if fmt == "codex":
        turns = [r for r in records if r.get("type") in {"turn.completed", "turn.failed", "error"}]
        if not turns or turns[-1].get("type") != "turn.completed":
            raise EvidenceError("codex receipt did not finish with turn.completed")
        if any(r.get("type") in {"turn.failed", "error"} for r in turns):
            raise EvidenceError("codex receipt contains turn.failed or error")
        messages = [
            r.get("item") for r in records
            if r.get("type") == "item.completed"
            and isinstance(r.get("item"), dict)
            and r["item"].get("type") == "agent_message"
            and nonempty_text(r["item"].get("text"))
        ]
        if not messages:
            raise EvidenceError("codex receipt has no non-empty agent_message report")
        return {"route": "codex", "provider": provider, "model": model, "turns": len(turns)}
    # claude stream-json
    results = [r for r in records if r.get("type") == "result"]
    if not results:
        raise EvidenceError("claude receipt has no terminal result event")
    final = results[-1]
    if final.get("subtype") != "success" or final.get("is_error") is not False:
        raise EvidenceError("claude receipt did not succeed cleanly")
    inits = [r for r in records if r.get("type") == "system" and r.get("subtype") == "init"]
    for init in inits:
        if init.get("model") is not None and init.get("model") != model:
            raise EvidenceError("claude init model mismatched")
    assistants = [
        r["message"] for r in records
        if r.get("type") == "assistant" and isinstance(r.get("message"), dict)
    ]
    for msg in assistants:
        if msg.get("model") is not None and msg.get("model") != model:
            raise EvidenceError("claude assistant model mismatched")
    has_text = nonempty_text(final.get("result")) or any(
        isinstance(b, dict) and b.get("type") == "text" and nonempty_text(b.get("text"))
        for msg in assistants
        for b in (msg.get("content") or [])
    )
    if not has_text:
        raise EvidenceError("claude receipt has no report text")
    return {"route": "claude", "provider": provider, "model": model, "turns": int(final.get("num_turns") or 1)}


def load_receipt_records(session_dir: Path) -> tuple[Path, list]:
    """Load the single JSONL/NDJSON receipt file inside session_dir."""
    files = sorted(set(session_dir.rglob("*.jsonl")) | set(session_dir.rglob("*.ndjson")))
    if len(files) != 1:
        raise EvidenceError("expected exactly one current-run session receipt")
    with files[0].open(encoding="utf-8") as stream:
        records = [json.loads(line) for line in stream if line.strip()]
    return files[0], records
