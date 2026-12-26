"""Read, construct, and validate evidence-backed proposal records without skill writes."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

from .markdown import normalize_newlines, structure
from .skill_rules import (
    PROTECTED_HEADING_RE,
    SLUG_RE,
    PersonalError,
    is_must_hold,
    validate_lines,
    validate_slug,
)

PROPOSAL_SCHEMA_VERSION = "hoa.proposal.v1"
REQUIRED_KEYS = frozenset(
    {
        "schema_version",
        "proposal_id",
        "title",
        "rationale",
        "target_skill",
        "target_section",
        "proposed_markdown",
        "positive_examples",
        "hard_negatives",
        "evidence_refs",
        "data_origin",
        "weakens_gate",
    }
)
EXAMPLE_KEYS = ("prompt", "expected_match")
EVIDENCE_KEYS = ("source", "ref", "summary")
DATA_ORIGINS = frozenset({"measured", "synthetic"})
PROPOSAL_ACTIONS = frozenset({"add", "replace", "remove", "retire", "promote_to_check"})
SIGNAL_KEYS = ("signal_id", "signal_kind")
OPTIONAL_KEYS = frozenset(
    {"action", "target_markdown", "pending_suggestions", *SIGNAL_KEYS}
)
_COMPARISON_REF_PREFIX = "mirror-compare:"
_CAPABILITY_REFERENCE = re.compile(r"Read \.\./[a-z0-9]+(?:-[a-z0-9]+)*/SKILL\.md")
HTML_RE = re.compile(r"<(?:[!?]|/?[a-zA-Z][a-zA-Z0-9-]*(?=[\s/>]))")
MARKER_RE = re.compile(r"<!--\s*hoa:block:")
SURROGATE_RE = re.compile(r"[\ud800-\udfff]")
EXOTIC_LINE_BREAK_RE = re.compile(r"[\v\f\x1c-\x1e\x85\u2028\u2029]")


def _plain_markdown(value: object, where: str) -> str:
    markdown = normalize_newlines(_require_nonempty_string(value, where))
    if EXOTIC_LINE_BREAK_RE.search(markdown):
        raise PersonalError(f"{where} must use plain Markdown line breaks")
    if MARKER_RE.search(markdown):
        raise PersonalError(f"{where} may not inject ownership block markers")
    markers = structure(markdown)
    if any(marker.kind == "code_block" for marker in markers):
        raise PersonalError(f"{where} may not inject indented code blocks")
    if markers or HTML_RE.search(markdown):
        raise PersonalError(f"{where} may not inject headings, fences, or raw HTML")
    return markdown


def _require_nonempty_string(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PersonalError(f"{where} must be a non-empty string, got {value!r}")
    if SURROGATE_RE.search(value):
        raise PersonalError(f"{where} must be valid UTF-8 text")
    return value


def _string_fields(record: dict, keys: tuple[str, ...], prefix: str) -> dict[str, str]:
    return {
        key: _require_nonempty_string(record.get(key), prefix + key) for key in keys
    }


def _validate_fields(
    entry: object, keys: tuple[str, ...], where: str
) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise PersonalError(f"{where} must be an object")
    missing = [key for key in keys if key not in entry]
    if missing:
        raise PersonalError(f"{where} missing keys: {missing}")
    if extra := sorted(set(entry) - set(keys), key=repr):
        raise PersonalError(f"{where} has unknown keys: {extra}")
    return entry


def validate_examples(
    value: object,
    *,
    where: str,
    expected: bool,
) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise PersonalError(f"{where} must be a non-empty array")
    validated: list[dict[str, Any]] = []
    for index, entry in enumerate(value):
        item_where = f"{where}[{index}]"
        entry = _validate_fields(entry, EXAMPLE_KEYS, item_where)
        prompt = _require_nonempty_string(entry["prompt"], f"{item_where}.prompt")
        match = entry["expected_match"]
        if not isinstance(match, bool) or match is not expected:
            raise PersonalError(
                f"{item_where}.expected_match must be {str(expected).lower()}, got {match!r}"
            )
        validated.append({"prompt": prompt, "expected_match": match})
    return validated


def comparison_evidence_ref(baseline_id: str, candidate_id: str) -> str:
    return f"{_COMPARISON_REF_PREFIX}{baseline_id}->{candidate_id}"


def is_pending_proposal(record: dict[str, Any]) -> bool:
    if "pending_suggestions" in record:
        return True
    # Older comparison exports carried prose in proposed_markdown alone.
    markdown = record["proposed_markdown"]
    return (
        "action" not in record
        and record["target_skill"] is None
        and record["target_section"] == "Preferences"
        and markdown.startswith("- For ")
        and "Keep verification, review, and merge gates unchanged" in markdown
        and any(
            ref["ref"].startswith(_COMPARISON_REF_PREFIX)
            for ref in record["evidence_refs"]
        )
    )


def validate_proposal_record(
    record: object, *, source: str = "proposal", expected_origin: str | None = None
) -> dict[str, Any]:
    """Validate a `hoa.proposal.v1` object fail-closed and return a normalized copy."""
    if not isinstance(record, dict):
        raise PersonalError(f"{source}: proposal must be a JSON object")
    missing = sorted(REQUIRED_KEYS - set(record))
    if missing:
        raise PersonalError(f"{source}: missing keys: {missing}")
    extra = sorted(set(record) - REQUIRED_KEYS - OPTIONAL_KEYS, key=repr)
    if extra:
        raise PersonalError(f"{source}: unknown keys: {extra}")
    if record.get("schema_version") != PROPOSAL_SCHEMA_VERSION:
        raise PersonalError(
            f"{source}: schema_version must be {PROPOSAL_SCHEMA_VERSION!r}, "
            f"got {record.get('schema_version')!r}"
        )
    proposal_id = _require_nonempty_string(
        record["proposal_id"], f"{source}: proposal_id"
    )
    if not SLUG_RE.fullmatch(proposal_id):
        raise PersonalError(
            f"{source}: proposal_id must be kebab-case slug, got {proposal_id!r}"
        )
    title = _require_nonempty_string(record["title"], f"{source}: title")
    rationale = _require_nonempty_string(record["rationale"], f"{source}: rationale")
    target_skill = record["target_skill"]
    if target_skill is not None:
        target_skill = _require_nonempty_string(target_skill, f"{source}: target_skill")
        try:
            validate_slug(target_skill, label="target_skill")
        except PersonalError as error:
            raise PersonalError(f"{source}: {error}") from error
    target_section = _require_nonempty_string(
        record["target_section"], f"{source}: target_section"
    ).strip()
    if target_section.startswith("#"):
        raise PersonalError(
            f"{source}: target_section must be the heading name without leading '#', "
            f"got {target_section!r}"
        )
    action = record.get("action")
    if "action" in record and (
        not isinstance(action, str) or action not in PROPOSAL_ACTIONS
    ):
        raise PersonalError(
            f"{source}: action must be one of {sorted(PROPOSAL_ACTIONS)}"
        )
    if is_must_hold(target_section) or (
        action != "promote_to_check" and PROTECTED_HEADING_RE.search(target_section)
    ):
        raise PersonalError(
            f"{source}: proposals may not target Must-hold rules or protected checks"
        )
    where = f"{source}: proposed_markdown"
    proposed_markdown = _plain_markdown(record["proposed_markdown"], where)
    optional = {"action": action} if action is not None else {}
    if record.keys() & SIGNAL_KEYS:
        optional.update(_string_fields(record, SIGNAL_KEYS, f"{source}: "))
    if action == "replace":
        optional["target_markdown"] = _plain_markdown(
            record.get("target_markdown"), f"{source}: target_markdown"
        )
        validate_lines(
            optional["target_markdown"],
            target_section,
            f"{source}: exact target_markdown",
            removable=True,
        )
    elif "target_markdown" in record:
        raise PersonalError(
            f"{source}: target_markdown is only valid for action 'replace'"
        )
    positive_examples = validate_examples(
        record["positive_examples"], where=f"{source}: positive_examples", expected=True
    )
    hard_negatives = validate_examples(
        record["hard_negatives"], where=f"{source}: hard_negatives", expected=False
    )
    evidence_refs = record["evidence_refs"]
    if not isinstance(evidence_refs, list) or not evidence_refs:
        raise PersonalError(f"{source}: evidence_refs must be a non-empty array")
    validated_refs: list[dict[str, Any]] = []
    for index, entry in enumerate(evidence_refs):
        item_where = f"{source}: evidence_refs[{index}]"
        entry = _validate_fields(entry, EVIDENCE_KEYS, item_where)
        validated_refs.append(_string_fields(entry, EVIDENCE_KEYS, f"{item_where}."))
    data_origin = record["data_origin"]
    if not isinstance(data_origin, str) or data_origin not in DATA_ORIGINS:
        raise PersonalError(
            f"{source}: data_origin must be one of {sorted(DATA_ORIGINS)}, "
            f"got {data_origin!r}"
        )
    weakens_gate = record["weakens_gate"]
    if weakens_gate is not False:
        raise PersonalError(
            f"{source}: weakens_gate must be boolean false, got {weakens_gate!r}; "
            "a proposal may not weaken a gate"
        )
    if "pending_suggestions" in record:
        pending = [proposed_markdown]
        if action is not None or record["pending_suggestions"] != pending:
            raise PersonalError(
                f"{source}: pending_suggestions must contain only the advisory proposed_markdown without an action"
            )
        optional["pending_suggestions"] = pending
    validated = {
        "schema_version": PROPOSAL_SCHEMA_VERSION,
        "proposal_id": proposal_id,
        "title": title,
        "rationale": rationale,
        "target_skill": target_skill,
        "target_section": target_section,
        "proposed_markdown": proposed_markdown,
        "positive_examples": positive_examples,
        "hard_negatives": hard_negatives,
        "evidence_refs": validated_refs,
        "data_origin": data_origin,
        "weakens_gate": weakens_gate,
        **optional,
    }
    _validate_origin(validated, source, expected_origin)
    if is_pending_proposal(validated):
        return validated
    if action == "retire":
        if target_section != "Retirement" or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", proposed_markdown
        ):
            raise PersonalError(
                f"{source}: retire requires target_section 'Retirement' and proposed_markdown "
                "'sha256:<exact current SKILL.md byte digest>'"
            )
    elif action == "promote_to_check":
        if proposed_markdown.strip("\n") not in (
            "Keep routing scoped.",
            "Keep release routing scoped.",
        ):
            raise PersonalError(f"{where}: expected a bounded routing check label")
    elif target_section.casefold() == "conditional capabilities":
        if not (action is None and _CAPABILITY_REFERENCE.fullmatch(proposed_markdown)):
            raise PersonalError(
                f"{where}: use --merge to change Conditional Capabilities"
            )
    else:
        validate_lines(
            proposed_markdown, target_section, where, removable=action == "remove"
        )
    return validated


def _validate_origin(record: dict[str, Any], source: str, expected: str | None) -> None:
    origin = record["data_origin"]
    if origin == "measured" and (
        "synthetic" in record["rationale"].lower()
        or "synthetic" in record["proposed_markdown"].lower()
        or any("synthetic" in ref["summary"].lower() for ref in record["evidence_refs"])
    ):
        raise PersonalError(
            f"{source}.data_origin='measured' mislabels synthetic evidence; labeled synthetic scenarios "
            "must keep data_origin='synthetic'"
        )
    if expected is not None and origin != expected:
        if expected == "synthetic":
            raise PersonalError(
                f"{source}.data_origin={origin!r} mislabels synthetic evidence; expected 'synthetic'"
            )
        raise PersonalError(
            f"{source}.data_origin mismatch: expected {expected!r}, got {origin!r}"
        )


def _remember_proposal_id(proposal_id: str, seen: set[str], source: str) -> None:
    if proposal_id in seen:
        raise PersonalError(f"{source}: duplicate proposal_id {proposal_id!r}")
    seen.add(proposal_id)


def validate_proposal_list(
    proposals: object, *, expected_origin: str | None = None
) -> list[dict[str, Any]]:
    if not isinstance(proposals, list):
        raise PersonalError("proposals must be a list")
    seen: set[str] = set()
    validated = []
    for index, proposal in enumerate(proposals):
        source = f"proposals[{index}]"
        record = validate_proposal_record(
            proposal, source=source, expected_origin=expected_origin
        )
        _remember_proposal_id(record["proposal_id"], seen, source)
        validated.append(record)
    return validated


def build_proposal_record(
    *,
    proposal_id: str | Callable[[dict[str, Any]], str],
    title: str,
    rationale: str,
    target_skill: str | None,
    target_section: str,
    proposed_markdown: str,
    positive_examples: list[dict[str, Any]],
    hard_negatives: list[dict[str, Any]],
    evidence_refs: list[dict[str, Any]],
    data_origin: str,
    action: str | None = None,
    target_markdown: str | None = None,
    signal_id: str | None = None,
    signal_kind: str | None = None,
    pending: bool = False,
    source: str = "proposal",
) -> dict[str, Any]:
    """Build a validated record; derived IDs receive the wire fields before normalization."""
    fields: dict[str, Any] = {
        "schema_version": PROPOSAL_SCHEMA_VERSION,
        "title": title,
        "rationale": rationale,
        "target_skill": target_skill,
        "target_section": target_section,
        "proposed_markdown": proposed_markdown,
        "positive_examples": positive_examples,
        "hard_negatives": hard_negatives,
        "evidence_refs": evidence_refs,
        "data_origin": data_origin,
        "weakens_gate": False,
    }
    for key, value in (
        ("action", action),
        ("target_markdown", target_markdown),
        ("signal_id", signal_id),
        ("signal_kind", signal_kind),
    ):
        if value is not None:
            fields[key] = value
    if pending:
        fields["pending_suggestions"] = [normalize_newlines(proposed_markdown)]
    fields["proposal_id"] = (
        proposal_id(fields) if callable(proposal_id) else proposal_id
    )
    return validate_proposal_record(fields, source=source)


def _decode_json(text: str, source: str) -> object:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise PersonalError(f"{source}: duplicate JSON key {key!r}")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=unique_object)


def record_digest(record: dict[str, Any]) -> str:
    return sha256(
        json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def load_proposal(path: Path, *, proposal_id: str | None = None) -> dict[str, Any]:
    """Read a JSON object or select one validated record from a JSONL file."""
    target = Path(path)
    if not target.is_file():
        raise PersonalError(f"{target}: proposal file does not exist")
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise PersonalError(f"{target}: unreadable proposal JSON ({error})") from error

    try:
        record = _decode_json(raw, str(target))
    except json.JSONDecodeError as error:
        if error.msg != "Extra data":
            raise PersonalError(
                f"{target}: unreadable proposal JSON ({error})"
            ) from error
    else:
        validated = validate_proposal_record(record, source=str(target))
        if proposal_id is not None and validated["proposal_id"] != proposal_id:
            raise PersonalError(f"{target}: proposal_id {proposal_id!r} not found")
        return validated

    ids: set[str] = set()
    selected = None
    for number, line in enumerate(raw.split("\n"), start=1):
        if not line.strip():
            continue
        source = f"{target}:{number}"
        try:
            record = _decode_json(line, source)
        except json.JSONDecodeError as error:
            raise PersonalError(
                f"{source}: unreadable proposal JSONL ({error})"
            ) from error
        validated = validate_proposal_record(record, source=source)
        record_id = validated["proposal_id"]
        _remember_proposal_id(record_id, ids, source)
        if record_id == proposal_id:
            selected = validated
    if proposal_id is None:
        raise PersonalError(
            f"{target}: multiple proposals; pass --proposal-id to select one"
        )
    if selected is None:
        raise PersonalError(f"{target}: proposal_id {proposal_id!r} not found")
    return selected
