"""Distill one repeated incident mechanism into a proved, declarative JSON check.

A packet supplies incident records with one incident ID, independent origin
fingerprints and unique refs, a data origin, two JSON fixtures, and a constraint
kind (test, type, lint, or gate). The check compares a value at an RFC 6901 JSON
Pointer to ``equals`` using canonical JSON (so ``true`` does not equal ``1``).
A missing value fails the assertion. No packet-supplied code or proof is run.

To replay, write ``assertion_source`` to ``check.py``, the declarative constraint
fields to ``constraint.json``, and a raw side of ``minimal_repro`` to
``fixture.json``; execute ``command`` as argv. Proofs cover these exact fixtures
and this check, not adoption of a proposal or behavioral equivalence elsewhere.
An optional retirement envelope is review only: ``target_text`` is the exact old
prose, and its canonical proposal holds a pending suggestion that cannot be adopted.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ..personal.proposal import (
    DATA_ORIGINS,
    PROPOSAL_SCHEMA_VERSION,
    validate_proposal_record,
)

_KINDS = {"test", "type", "lint", "gate"}
_INCIDENT_FIELDS = ("incident_id", "origin_fingerprint", "source", "ref", "summary")
_REPRO_SIDES = ("buggy", "fixed")
_CHECK_ARGS = ("-I", "-S", "-B", "check.py", "constraint.json", "fixture.json")
_TIMEOUT_SECONDS = 5

# This exact source is used for both probes and returned for replay. Only JSON
# data, never commands, source, paths or environment overrides, comes from the packet.
# Its float decoder mirrors the packet decoder so raw replay cannot bypass it.
_ASSERTION_SOURCE = """\
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from math import isfinite


def parse_float(token):
    value = float(token)
    if isfinite(value):
        try:
            if Decimal(token) == Decimal(repr(value)):
                return value
        except InvalidOperation:
            pass  # The exponent can exceed Decimal's limits.
    raise ValueError(f"JSON float cannot round-trip as a finite float: {token}")


def reject_constant(token):
    raise ValueError(f"non-JSON constant {token}")


def read_json(path):
    with open(path, encoding="utf-8") as file:
        return json.load(file, parse_float=parse_float, parse_constant=reject_constant)


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def check(fixture, spec):
    pointer = spec["pointer"]
    if pointer:
        for token in pointer[1:].split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            if isinstance(fixture, dict) and key in fixture:
                fixture = fixture[key]
            elif (
                isinstance(fixture, list)
                and len(key) <= len(str(len(fixture)))
                and re.fullmatch(r"0|[1-9][0-9]*", key)
                and int(key) < len(fixture)
            ):
                fixture = fixture[int(key)]
            else:
                return False
    return canonical(fixture) == canonical(spec["equals"])


try:
    spec, fixture = map(read_json, sys.argv[1:])
except ValueError as error:
    print(f"invalid JSON input: {error}", file=sys.stderr)
    sys.exit(2)
if check(fixture, spec):
    print("passed")
    sys.exit(0)
print("assertion_failed")
sys.exit(1)
"""
_ASSERTION_BYTES = _ASSERTION_SOURCE.encode("utf-8")


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON member {key!r}")
        result[key] = value
    return result


def _reject_constant(token: str) -> None:
    raise ValueError(f"non-JSON constant {token}")


def _parse_float(token: str) -> float:
    value = float(token)
    if isfinite(value):
        try:
            if Decimal(token) == Decimal(repr(value)):
                return value
        except InvalidOperation:
            pass  # The exponent can exceed Decimal's limits.
    raise ValueError(f"JSON float cannot round-trip as a finite float: {token}")


def _json_bytes(value: Any, label: str) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode("ascii")
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{label}: expected finite JSON data: {error}") from error


def _object(value: Any, label: str, *fields: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    missing = [field for field in fields if field not in value]
    if missing:
        raise ValueError(f"{label} missing keys: {', '.join(missing)}")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"{label} must be valid UTF-8 text") from error
    return value


def _recurrence_problem(incidents: list[dict[str, str]]) -> str | None:
    if len(incidents) < 2:
        return (
            "incidents: at least two records from distinct logical origins are required"
        )
    if len({item["incident_id"].strip() for item in incidents}) != 1:
        return "incidents: records must describe the same incident_id"
    for key in ("origin_fingerprint", "ref"):
        if len({item[key].strip() for item in incidents}) != len(incidents):
            return f"incidents: each record must have a distinct {key}"
    return None


def _observe(check: bytes, fixture: bytes, fixture_digest: str) -> dict[str, Any]:
    result: dict[str, Any] = {"fixture_sha256": fixture_digest, "returncode": None}
    # Windows may need SystemRoot for the interpreter's side-by-side assemblies.
    env = (
        {"SystemRoot": os.environ["SystemRoot"]}
        if os.name == "nt" and "SystemRoot" in os.environ
        else {}
    )
    try:
        with TemporaryDirectory(prefix="hoa-distill-") as temporary:
            root = Path(temporary)
            (root / "check.py").write_bytes(_ASSERTION_BYTES)
            (root / "constraint.json").write_bytes(check)
            (root / "fixture.json").write_bytes(fixture)
            try:
                run = subprocess.run(
                    [str(Path(sys.executable).absolute()), *_CHECK_ARGS],
                    cwd=root,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=_TIMEOUT_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return {**result, "status": "timeout"}
            except OSError:
                return {**result, "status": "launch_error"}
    except OSError:
        return {**result, "status": "infrastructure_error"}

    # An interpreter traceback also exits 1. Require the exact checker outcome.
    status = {0: "passed", 1: "assertion_failed"}.get(run.returncode)
    if (
        status is None
        or run.stderr
        or run.stdout.splitlines() != [status.encode("ascii")]
    ):
        status = "unexpected_exit"
    return {**result, "status": status, "returncode": run.returncode}


def _retirement(
    raw: Any, incidents: list[dict[str, str]], data_origin: str, evidence_digest: str
) -> dict[str, Any] | None:
    if raw is None:
        return None
    item = _object(
        raw,
        "retire_prose",
        "target_skill",
        "target_section",
        "target_text",
        "positive_examples",
        "hard_negatives",
    )
    target_text = _text(item["target_text"], "retire_prose.target_text")
    evidence_refs = [
        {key: incident[key] for key in ("source", "ref", "summary")}
        for incident in incidents
    ]
    evidence_refs.append(
        {
            "source": "reflex-distill",
            "ref": f"sha256:{evidence_digest}",
            "summary": "The same check rejects the buggy fixture and passes the fixed fixture.",
        }
    )
    proposed_markdown = (
        f"Verify this behavior with the mechanical check recorded as `{evidence_digest}`."
    )
    proposal_fields = {
        "schema_version": PROPOSAL_SCHEMA_VERSION,
        "title": "Replace redundant prose with a mechanical check",
        "rationale": "A repeated incident has a reproducible check; review the exact prose separately.",
        "target_skill": item["target_skill"],
        "target_section": item["target_section"],
        "proposed_markdown": proposed_markdown,
        "pending_suggestions": [proposed_markdown],
        "positive_examples": item["positive_examples"],
        "hard_negatives": item["hard_negatives"],
        "evidence_refs": evidence_refs,
        "data_origin": data_origin,
        "weakens_gate": False,
    }
    identity = _json_bytes([target_text, proposal_fields], "retire_prose")
    proposal = validate_proposal_record(
        {**proposal_fields, "proposal_id": f"distill-{sha256(identity).hexdigest()}"},
        source="retire_prose",
    )
    return {"action": "retire", "target_text": target_text, "proposal": proposal}


def distill(input_path: Path) -> dict[str, Any]:
    """Return a JSON-compatible distillation; malformed packets raise ``ValueError``."""
    try:
        raw = json.loads(
            input_path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_members,
            parse_constant=_reject_constant,
            parse_float=_parse_float,
        )
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"distill input {input_path}: {error}") from error
    packet = _object(
        raw, "distill input", "incidents", "data_origin", "minimal_repro", "constraint"
    )
    data_origin = packet["data_origin"]
    if not isinstance(data_origin, str) or data_origin not in DATA_ORIGINS:
        raise ValueError("data_origin must be 'measured' or 'synthetic'")
    if not isinstance(packet["incidents"], list):
        raise ValueError("incidents must be an array")
    incidents = []
    for index, incident in enumerate(packet["incidents"]):
        label = f"incidents[{index}]"
        row = _object(incident, label, *_INCIDENT_FIELDS)
        incidents.append(
            {key: _text(row[key], f"{label}.{key}") for key in _INCIDENT_FIELDS}
        )

    row = _object(packet["minimal_repro"], "minimal_repro", *_REPRO_SIDES)
    repro = {side: row[side] for side in _REPRO_SIDES}
    fixtures = {
        side: _json_bytes(value, f"minimal_repro.{side}")
        for side, value in repro.items()
    }
    row = _object(
        packet["constraint"], "constraint", "constraint_type", "pointer", "equals"
    )
    kind, pointer = row["constraint_type"], row["pointer"]
    if not isinstance(kind, str) or kind not in _KINDS:
        raise ValueError(
            "constraint.constraint_type must be 'test', 'type', 'lint', or 'gate'"
        )
    if (
        not isinstance(pointer, str)
        or (pointer and not pointer.startswith("/"))
        or re.search(r"~(?![01])", pointer)
    ):
        raise ValueError("constraint.pointer must be an RFC 6901 JSON Pointer")
    spec = {"constraint_type": kind, "pointer": pointer, "equals": row["equals"]}
    check = _json_bytes(spec, "constraint")
    fixture_digests = {
        side: sha256(value).hexdigest() for side, value in fixtures.items()
    }
    evidence = {
        "data_origin": data_origin,
        "incidents": incidents,
        "fixture_sha256": fixture_digests,
        "assertion_source_sha256": sha256(_ASSERTION_BYTES).hexdigest(),
        "constraint_sha256": sha256(check).hexdigest(),
    }
    evidence_digest = sha256(_json_bytes(evidence, "evidence")).hexdigest()

    problem = _recurrence_problem(incidents)
    proofs = {
        side: (
            {
                "status": "not_run",
                "returncode": None,
                "fixture_sha256": fixture_digests[side],
            }
            if problem
            else _observe(check, fixture, fixture_digests[side])
        )
        for side, fixture in fixtures.items()
    }
    must_fail = proofs["buggy"]["status"] == "assertion_failed"
    clean_pass = proofs["fixed"]["status"] == "passed"
    verified = must_fail and clean_pass
    if problem is None and not verified:
        problem = "expected an assertion failure on buggy and a clean pass on fixed; see proofs"
    candidate = (
        _retirement(packet.get("retire_prose"), incidents, data_origin, evidence_digest)
        if verified
        else None
    )
    return {
        "status": "verified" if verified else "rejected",
        "reason": problem,
        "must_fail_verified": must_fail,
        "clean_pass_verified": clean_pass,
        "minimal_repro": repro,
        "constraint": {
            **spec,
            "command": ["python", *_CHECK_ARGS],
            "assertion_source": _ASSERTION_SOURCE,
        },
        "proofs": proofs,
        "evidence": {**evidence, "sha256": evidence_digest},
        "retire_prose": candidate,
    }
