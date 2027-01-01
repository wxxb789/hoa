# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""The gdd stage-result contract: references/stage-result.schema.json, how a result is found in an
agent's answer, and the stdlib subset validator for exactly the keywords that schema uses
(type, enum, required, properties, additionalProperties: false, items).

A result never changes a run's state; gates stay operator-run.
"""
import json
import os
import re
from typing import Any, Literal, NotRequired, TypedDict

SCHEMA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references",
                      "stage-result.schema.json")
# A JSON Schema node, decoded from references/stage-result.schema.json.
type Schema = dict[str, Any]


class Recorded(TypedDict):
    """The state fields `record` sets for one stage result."""

    result: Literal["valid", "invalid", "missing"]
    result_error: NotRequired[str]


JSON_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict,
              "array": list, "null": type(None)}
# A finding with one of these statuses (or `resolved`/`closed` true) is no longer open.
CLOSED_FINDING_STATUSES = frozenset({"fixed", "resolved", "dismissed", "closed", "wontfix", "skipped", "invalid"})


def extract(answer: str, structured: object) -> dict | None:
    """Native structured output, else the whole answer as JSON, else its last ```json block."""
    blocks = re.findall(r"```json[ \t]*\r?\n(.*?)```", answer, re.S)
    for candidate in (structured, answer, *blocks[-1:]):
        if not isinstance(candidate, (dict, str, bytes, bytearray)):
            continue
        try:
            value = candidate if isinstance(candidate, dict) else json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def error(value: object, schema: Schema, path: str = "$") -> str:
    """The first violation as "<json path>: <problem>", or ""."""
    types = schema.get("type", [])
    types = [types] if isinstance(types, str) else types
    if types and not any(isinstance(value, JSON_TYPES[t]) and not (isinstance(value, bool) and t in ("integer", "number"))
                         for t in types):
        return f"{path}: expected {' or '.join(types)}, got {json.dumps(value)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: {json.dumps(value)} is not one of {', '.join(map(str, schema['enum']))}"
    problems = []
    if isinstance(value, dict):
        props = schema.get("properties", {})
        problems += [f"{path}: missing {key}" for key in schema.get("required", []) if key not in value]
        if schema.get("additionalProperties") is False:
            problems += [f"{path}: unexpected {key}" for key in value if key not in props]
        problems += [error(item, props[key], f"{path}.{key}") for key, item in value.items() if key in props]
    elif isinstance(value, list) and "items" in schema:
        problems += [error(item, schema["items"], f"{path}[{index}]") for index, item in enumerate(value)]
    return next((problem for problem in problems if problem), "")


def record(run_dir: str | os.PathLike[str], answer: str, structured: object,
           schema_path: str | os.PathLike[str]) -> Recorded:
    """state fields {result: valid|invalid|missing[, result_error]}; writes result.json only when valid."""
    try:
        with open(schema_path, encoding="utf-8") as handle:
            schema = json.load(handle)
    except (OSError, ValueError) as exc:
        return {"result": "invalid", "result_error": f"schema {schema_path} is unreadable: {exc}"}
    result = extract(answer, structured)
    if result is None:
        return {"result": "missing"}
    if problem := error(result, schema):
        return {"result": "invalid", "result_error": problem}
    tmp = os.path.join(run_dir, "result.json.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False)
    os.replace(tmp, os.path.join(run_dir, "result.json"))
    return {"result": "valid"}


def count_open_json_findings(findings_path: str | None) -> int | None:
    """Parse structured JSON findings and count open items; returns None for non-JSON/markdown files."""
    if not findings_path or not os.path.isfile(findings_path):
        return None
    try:
        with open(findings_path, encoding="utf-8-sig") as handle:
            raw = handle.read()
    except OSError:
        return None
    stripped = raw.lstrip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None

    items = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("findings", "items", "issues", "open_findings"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if items is None:
            for key in ("open_findings", "open_count"):
                if type(data.get(key)) is int and data[key] >= 0:
                    return data[key]
    if items is None:
        return None

    open_count = 0
    for item in items:
        if not isinstance(item, dict):
            open_count += 1
            continue
        status = str(item.get("status") or item.get("disposition") or item.get("state") or "").strip().lower()
        if status and status in CLOSED_FINDING_STATUSES:
            continue
        if item.get("resolved") is True or item.get("closed") is True:
            continue
        open_count += 1
    return open_count
