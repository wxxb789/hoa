"""Evidence-backed `hoa.proposal.v1` validation and safe proposal adoption."""

from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from functools import partial
from pathlib import Path
from typing import Any

from ..io import unique_json_object
from .compose_render import _sync_trigger_description
from .graph import (
    check_skills_root,
    extract_trigger_terms,
    prompt_matches_terms,
)
from .rules import EMPTY_PREFERENCES, bounded_line, validate_lines
from .mutation import PersonalWrite, plan_skill_change, run_personal_write
from .skillfile import (
    BLOCK_OWNERS,
    BLOCK_RE,
    SLUG_RE,
    Block,
    PersonalError,
    append_to_section,
    detect_newline,
    entry_path,
    find_section,
    load_manifest,
    normalize_newlines,
    parse_blocks,
    read_text_file,
    replace_section_body,
    sha256_text,
    snapshot_id_for,
    split_frontmatter,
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
MUST_HOLD_HEADING = "must-hold rules"
_CAPABILITY_REFERENCE = re.compile(r"Read \.\./[a-z0-9]+(?:-[a-z0-9]+)*/SKILL\.md")
PROTECTED_HEADING_RE = re.compile(
    r"\b(?:must|mandatory|required|rules?|safety|security|guard\w*|gates?|checks?|"
    r"verification|validation|ci|continuous integration|tests?|lint\w*|reviews?|"
    r"oracles?|approvals?|sign[- ]offs?|permission|authorization|preflight|constraints?|"
    r"stop|never|destructive)\b",
    re.IGNORECASE,
)
STRUCTURE_RE = re.compile(
    r"^[ \t]*(?:(?:>|(?:[-+*]|[0-9]+[.)])(?=[ \t]))[ \t]*)*"
    r"(?:(?P<atx>#{1,6})(?=[ \t]|$)(?P<title>[^\n]*)"
    r"|`{3,}|~{3,}|(?:=+|-+)[ \t]*$|(?:\*[ \t]*){3,}$|(?:_[ \t]*){3,}$)",
    re.MULTILINE,
)
HTML_RE = re.compile(r"<(?:[!?]|/?[a-zA-Z][a-zA-Z0-9-]*(?=[\s/>]))")
MARKER_RE = re.compile(r"<!--\s*hoa:block:")
SURROGATE_RE = re.compile(r"[\ud800-\udfff]")
EXOTIC_LINE_BREAK_RE = re.compile(r"[\v\f\x1c-\x1e\x85\u2028\u2029]")


def _is_must_hold(heading: str) -> bool:
    return (
        " ".join(heading.rstrip().rstrip("#").casefold().split()) == MUST_HOLD_HEADING
    )


def _plain_markdown(value: object, where: str) -> str:
    markdown = normalize_newlines(_require_nonempty_string(value, where))
    if EXOTIC_LINE_BREAK_RE.search(markdown):
        raise PersonalError(f"{where} must use plain Markdown line breaks")
    if MARKER_RE.search(markdown):
        raise PersonalError(f"{where} may not inject ownership block markers")
    if STRUCTURE_RE.search(markdown) or HTML_RE.search(markdown):
        raise PersonalError(f"{where} may not inject headings, fences, or raw HTML")
    return markdown


def _require_nonempty_string(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PersonalError(f"{where} must be a non-empty string, got {value!r}")
    if SURROGATE_RE.search(value):
        raise PersonalError(f"{where} must be valid UTF-8 text")
    return value


def _validate_examples(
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
        if not isinstance(entry, dict):
            raise PersonalError(f"{item_where} must be an object")
        missing = [key for key in EXAMPLE_KEYS if key not in entry]
        extra = sorted(set(entry) - set(EXAMPLE_KEYS), key=repr)
        if missing:
            raise PersonalError(f"{item_where} missing keys: {missing}")
        if extra:
            raise PersonalError(f"{item_where} has unknown keys: {extra}")
        prompt = _require_nonempty_string(entry["prompt"], f"{item_where}.prompt")
        match = entry["expected_match"]
        if not isinstance(match, bool) or match is not expected:
            raise PersonalError(
                f"{item_where}.expected_match must be {str(expected).lower()}, got {match!r}"
            )
        validated.append({"prompt": prompt, "expected_match": match})
    return validated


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
            ref["ref"].startswith("mirror-compare:") for ref in record["evidence_refs"]
        )
    )


def validate_proposal_record(
    record: object, *, source: str = "proposal"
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
    if _is_must_hold(target_section) or (
        action != "promote_to_check" and PROTECTED_HEADING_RE.search(target_section)
    ):
        raise PersonalError(
            f"{source}: proposals may not target Must-hold rules or protected checks"
        )
    proposed_markdown = _plain_markdown(
        record["proposed_markdown"], f"{source}: proposed_markdown"
    )
    optional = {"action": action} if action is not None else {}
    if any(key in record for key in SIGNAL_KEYS):
        for key in SIGNAL_KEYS:
            optional[key] = _require_nonempty_string(
                record.get(key), f"{source}: {key}"
            )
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
    positive_examples = _validate_examples(
        record["positive_examples"], where=f"{source}: positive_examples", expected=True
    )
    hard_negatives = _validate_examples(
        record["hard_negatives"], where=f"{source}: hard_negatives", expected=False
    )
    evidence_refs = record["evidence_refs"]
    if not isinstance(evidence_refs, list) or not evidence_refs:
        raise PersonalError(f"{source}: evidence_refs must be a non-empty array")
    validated_refs: list[dict[str, Any]] = []
    for index, entry in enumerate(evidence_refs):
        item_where = f"{source}: evidence_refs[{index}]"
        if not isinstance(entry, dict):
            raise PersonalError(f"{item_where} must be an object")
        missing = [key for key in EVIDENCE_KEYS if key not in entry]
        extra = sorted(set(entry) - set(EVIDENCE_KEYS), key=repr)
        if missing:
            raise PersonalError(f"{item_where} missing keys: {missing}")
        if extra:
            raise PersonalError(f"{item_where} has unknown keys: {extra}")
        validated_refs.append(
            {
                key: _require_nonempty_string(entry[key], f"{item_where}.{key}")
                for key in EVIDENCE_KEYS
            }
        )
    data_origin = record["data_origin"]
    if not isinstance(data_origin, str) or data_origin not in DATA_ORIGINS:
        raise PersonalError(
            f"{source}: data_origin must be one of {sorted(DATA_ORIGINS)}, "
            f"got {data_origin!r}"
        )
    weakens_gate = record["weakens_gate"]
    if not isinstance(weakens_gate, bool):
        raise PersonalError(
            f"{source}: weakens_gate must be boolean false, got {weakens_gate!r}"
        )
    if weakens_gate is not False:
        raise PersonalError(
            f"{source}: weakens_gate: true is rejected fail-closed; "
            "a proposal may not weaken a gate"
        )
    where = f"{source}: proposed_markdown"
    if "pending_suggestions" in record:
        pending = record["pending_suggestions"]
        if action is not None or pending != [proposed_markdown]:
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


def _decode_json(text: str, source: str) -> object:
    return json.loads(
        text,
        object_pairs_hook=partial(
            unique_json_object,
            on_duplicate=lambda key: PersonalError(
                f"{source}: duplicate JSON key {key!r}"
            ),
        ),
    )


def record_digest(record: dict[str, Any]) -> str:
    return sha256_text(json.dumps(record, sort_keys=True, separators=(",", ":")))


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
        if record_id in ids:
            raise PersonalError(f"{source}: duplicate proposal_id {record_id!r}")
        ids.add(record_id)
        if record_id == proposal_id:
            selected = validated
    if proposal_id is None:
        raise PersonalError(
            f"{target}: multiple proposals; pass --proposal-id to select one"
        )
    if selected is None:
        raise PersonalError(f"{target}: proposal_id {proposal_id!r} not found")
    return selected


def validate_proposal_triggers(
    record: dict[str, Any],
    skill_text: str,
    *,
    skill_md: Path,
) -> None:
    _validate_triggers(validate_proposal_record(record), skill_text, skill_md)


def _validate_triggers(record: dict[str, Any], skill_text: str, skill_md: Path) -> None:
    terms = extract_trigger_terms(skill_text)
    for index, entry in enumerate(record["positive_examples"]):
        if not prompt_matches_terms(entry["prompt"], terms):
            raise PersonalError(
                f"{skill_md}: positive_examples[{index}] does not match the skill's "
                f"triggers: {entry['prompt']!r}"
            )
    for index, entry in enumerate(record["hard_negatives"]):
        if prompt_matches_terms(entry["prompt"], terms):
            raise PersonalError(
                f"{skill_md}: hard_negatives[{index}] falsely triggers the skill: "
                f"{entry['prompt']!r}"
            )


def _structure(text: str, *, protect_checks: bool = False) -> list[tuple[str, str]]:
    """Capture headings and gate bodies; neither may change during a proposal."""
    markers = list(STRUCTURE_RE.finditer(text))
    structure = []
    for index, marker in enumerate(markers):
        gate = ""
        if marker["atx"] and (
            _is_must_hold(marker["title"])
            or (protect_checks and PROTECTED_HEADING_RE.search(marker["title"]))
        ):
            end = len(text)
            for following_index in range(index + 1, len(markers)):
                following = markers[following_index]
                if following["atx"] and len(following["atx"]) <= len(marker["atx"]):
                    end = following.start()
                    break
            gate = text[marker.end() : end]
        structure.append((marker[0], gate))
    return structure


def _protected_lines(original: str, replacement: str, section: str) -> Counter[str]:
    protected = Counter(
        line
        for line in original.split("\n")
        if line.strip()
        and line != f"- {EMPTY_PREFERENCES}"
        and not bounded_line(line, section, removable=True)
    )
    return protected - Counter(replacement.split("\n"))


def _proposed_text(
    record: dict[str, Any],
    body: str,
    *,
    blocks: dict[str, Block],
    skill_md: Path,
    manifest: dict[str, Any],
    adopt_user_blocks: bool,
) -> tuple[str, dict[str, dict[str, str]], dict[str, str]]:
    target_section = record["target_section"]
    bounds = find_section(body, target_section)
    if bounds is None:
        raise PersonalError(f"{skill_md}: target_section {target_section!r} not found")
    _, body_start, body_end = bounds
    lines = body.splitlines(keepends=True)
    start = sum(len(line) for line in lines[:body_start])
    end = start + sum(len(line) for line in lines[body_start:body_end])
    inside = []
    for block in blocks.values():
        if block.start < end and block.end > start:
            if block.start < start or block.end > end:
                raise PersonalError(
                    f"{skill_md}: section boundary cuts ownership block {block.id!r}"
                )
            inside.append(block)

    markdown = record["proposed_markdown"]
    if target_section.casefold() == "conditional capabilities":
        # Still diagnose missing/cyclic references in legacy plans, but adoption
        # cannot edit the capabilities block; merge owns capability changes.
        return (
            append_to_section(body, target_section, markdown, skill_md),
            {},
            {"mode": "append"},
        )
    if not inside:
        if _protected_lines(body[start:end], markdown, target_section):
            raise PersonalError(
                f"{skill_md}: replacement would remove existing gate instructions or unclassified content"
            )
        return (
            replace_section_body(body, target_section, markdown, skill_md),
            {},
            {"mode": "replace"},
        )
    if not adopt_user_blocks:
        for block in inside:
            if block.owner == "user":
                entry = manifest["blocks"].get(block.id)
                recorded = entry.get("sha256") if isinstance(entry, dict) else None
                if sha256_text(block.body) != recorded:
                    raise PersonalError(
                        f"proposal would modify section with user-edited block {block.id!r} in "
                        f"{skill_md}; pass --adopt to replace it explicitly"
                    )
        return (
            append_to_section(body, target_section, markdown, skill_md),
            {},
            {"mode": "append"},
        )

    if len(inside) != 1:
        raise PersonalError(
            f"{skill_md}: --adopt requires one ownership block in the target section"
        )
    block = inside[0]
    if block.owner != "user":
        raise PersonalError(f"{skill_md}: --adopt cannot replace a managed block")
    updated = markdown.strip("\n")
    mode = "replace"
    if _protected_lines(block.body, updated, target_section):
        # Explicit adoption can retain manual content, not infer what it is safe to remove.
        updated = block.body + "\n\n" + updated
        mode = "append"
    # Edit only the body and the hash token, retaining the original ownership markers.
    marker = BLOCK_RE.match(body, block.start)
    assert marker is not None  # parse_blocks found this same span.
    digest = sha256_text(updated)
    return (
        body[: marker.start("sha")]
        + digest
        + body[marker.end("sha") : marker.start("body")]
        + updated
        + body[marker.end("body") :],
        {block.id: {"owner": block.owner, "sha256": digest}},
        {"mode": mode, "block_id": block.id},
    )


def _unified_diff(old_text: str, new_text: str, relative_path: str) -> str:
    if old_text == new_text:
        return ""
    lines = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"a/{relative_path}",
            tofile=f"b/{relative_path}",
            lineterm="",
        )
    )
    return "\n".join(lines) + ("\n" if lines else "")


def plan_proposal(
    record: dict[str, Any],
    *,
    dest: Path,
    name: str | None,
    adopt_user_blocks: bool = False,
) -> dict[str, Any]:
    plan, _ = _plan_proposal(
        validate_proposal_record(record), Path(dest).resolve(), name, adopt_user_blocks
    )
    return plan


def _plan_proposal(
    record: dict[str, Any], dest: Path, name: str | None, adopt_user_blocks: bool
) -> tuple[dict[str, Any], dict[str, str]]:
    if "action" in record:
        raise PersonalError("explicit proposal actions require `hoa personal evolve`")
    if is_pending_proposal(record):
        raise PersonalError("pending_suggestions are advisory and cannot be adopted")
    target_skill = record["target_skill"]
    if target_skill is not None and name is not None and target_skill != name:
        raise PersonalError(
            f"proposal target_skill {target_skill!r} does not match --name {name!r}"
        )
    resolved_name = name if name is not None else target_skill
    if resolved_name is None:
        raise PersonalError(
            "proposal target_skill is null; pass --name to select the target user skill"
        )
    skill_dir = entry_path(dest, resolved_name)
    if not skill_dir.is_dir():
        raise PersonalError(f"{skill_dir}: target skill directory does not exist")
    manifest = load_manifest(skill_dir)
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        raise PersonalError(f"{skill_md}: missing SKILL.md")
    old_raw = read_text_file(skill_md)
    newline = detect_newline(old_raw)
    old_text = normalize_newlines(old_raw)
    _, _, body = split_frontmatter(old_text, skill_md)
    blocks = parse_blocks(body, skill_md)
    for block in blocks.values():
        owner = BLOCK_OWNERS.get(block.id)
        if owner is not None and block.owner != owner:
            raise PersonalError(
                f"{skill_md}: block {block.id!r} must be {owner}-owned, got {block.owner!r}"
            )
    digest = record_digest(record)
    active = manifest.get("active_proposals", [])
    if not isinstance(active, list):
        raise PersonalError(f"{skill_dir}: manifest active_proposals must be an array")
    already_adopted = digest in active
    new_text = old_text
    triggers = manifest["triggers"]
    block_changes: dict[str, dict[str, str]] = {}
    placement: dict[str, str] = {}
    if not already_adopted:
        new_body, block_changes, placement = _proposed_text(
            record,
            body,
            blocks=blocks,
            skill_md=skill_md,
            manifest=manifest,
            adopt_user_blocks=adopt_user_blocks,
        )
        if new_body != body:
            if _structure(new_body, protect_checks=True) != _structure(
                body, protect_checks=True
            ):
                raise PersonalError(
                    f"{skill_md}: proposal changes headings, Must-hold rules, or protected checks"
                )
            new_text = old_text[: len(old_text) - len(body)] + new_body
            if record["target_section"] == "Triggers":
                new_text, triggers = _sync_trigger_description(
                    new_text, skill_md, manifest["base_refs"]
                )
    _validate_triggers(record, new_text, skill_md)
    findings = check_skills_root(skill_dir.parent, overrides={skill_md: new_text})
    if findings:
        raise PersonalError(
            "proposal breaks composition checks: " + "; ".join(findings)
        )
    if record["target_section"].casefold() == "conditional capabilities":
        raise PersonalError(
            f"{skill_md}: use --merge to change Conditional Capabilities"
        )
    relative = f"{resolved_name}/SKILL.md"
    return {
        "proposal": record,
        "name": resolved_name,
        "skill_dir": skill_dir,
        "skill_md": skill_md,
        "manifest": manifest,
        "old_text": old_text,
        "old_bytes": old_raw.encode("utf-8"),
        "new_text": new_text,
        "newline": newline,
        "relative_path": relative,
        "diff": _unified_diff(old_text, new_text, relative),
        "changed": old_text != new_text,
        "already_adopted": already_adopted,
        "record_sha256": digest,
        "block_changes": block_changes,
        "triggers": triggers,
    }, placement


def _active_adoption_receipts(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    # Rollback keeps receipts but retires their snapshots. Among retained receipts,
    # the last for a digest is the one that produced its current placement.
    snapshot_ids = {snapshot["id"] for snapshot in manifest.get("snapshots", [])}
    active = set(manifest.get("active_proposals", []))
    return {
        receipt["record_sha256"]: receipt
        for receipt in manifest.get("proposal_adoptions", [])
        if receipt.get("snapshot_id") in snapshot_ids
        and receipt["record_sha256"] in active
    }


def apply_proposal(
    record: dict[str, Any],
    *,
    dest: Path,
    name: str | None,
    adopt_user_blocks: bool = False,
) -> dict[str, Any]:
    record = validate_proposal_record(record)
    return run_personal_write(
        dest,
        "proposal",
        lambda operation: _apply_proposal(operation, record, name, adopt_user_blocks),
    )


def _apply_proposal(
    operation: PersonalWrite,
    record: dict[str, Any],
    name: str | None,
    adopt_user_blocks: bool,
) -> dict[str, Any]:
    plan, placement = _plan_proposal(record, operation.root, name, adopt_user_blocks)
    skill_dir: Path = plan["skill_dir"]
    manifest: dict[str, Any] = plan["manifest"]
    record = plan["proposal"]
    proposal_id = record["proposal_id"]
    digest = plan["record_sha256"]
    adoption = {
        "proposal_id": proposal_id,
        "record_sha256": digest,
        "title": record["title"],
        "target_skill": plan["name"],
        "target_section": record["target_section"],
        "data_origin": record["data_origin"],
        "evidence_refs": record["evidence_refs"],
        "weakens_gate": record["weakens_gate"],
        **placement,
    }
    historical_recurrence = manifest.get("recurrence", {})
    previous = historical_recurrence.get(proposal_id, {})
    result = {
        "ok": True,
        "proposal_id": proposal_id,
        "target_skill": plan["name"],
        "target_section": record["target_section"],
        "changed": plan["changed"],
        "diff": plan["diff"],
        "applied": not plan["already_adopted"],
        "already_adopted": plan["already_adopted"],
        "snapshot": None,
        "adoption": adoption,
        "recurrence": previous,
    }
    if plan["already_adopted"]:
        return result

    adoption["snapshot_id"] = snapshot_id_for(
        manifest.get("next_snapshot", 1), skill_dir
    )
    entry = dict(previous) if isinstance(previous, dict) else {}
    count = entry.get("count", 0)
    entry["count"] = count + 1 if type(count) is int else 1
    for key, value in (
        ("target_skills", plan["name"]),
        ("target_sections", record["target_section"]),
        ("data_origins", record["data_origin"]),
    ):
        values = entry.get(key, [])
        if isinstance(values, list) and value not in values:
            entry[key] = [*values, value]

    historical_adoptions = manifest.get("proposal_adoptions", [])
    active = manifest.get("active_proposals", [])
    if plan["changed"] and placement["mode"] == "replace":
        block_id = placement.get("block_id")
        candidates = historical_adoptions
        if block_id is not None:
            candidates = (
                receipt
                for receipt in _active_adoption_receipts(manifest).values()
                if receipt.get("mode") == "replace"
                and receipt.get("block_id") == block_id
            )
        superseded = {
            receipt["record_sha256"]
            for receipt in candidates
            if receipt["target_section"] == record["target_section"]
            and receipt.get("action") != "promote_to_check"
        }
        active = [
            active_digest for active_digest in active if active_digest not in superseded
        ]
    updated_manifest = dict(
        manifest,
        active_proposals=[*active, digest],
        proposal_adoptions=[*historical_adoptions, adoption],
        recurrence={**historical_recurrence, proposal_id: entry},
        triggers=plan["triggers"],
    )
    if plan["block_changes"]:
        updated_manifest["blocks"] = {**manifest["blocks"], **plan["block_changes"]}
    result["snapshot"] = plan_skill_change(
        operation,
        skill_dir,
        manifest,
        updated_manifest,
        f"proposal:{proposal_id}",
        skill_text=plan["new_text"],
        newline=plan["newline"],
        expected_skill_bytes=plan["old_bytes"],
    )
    result["recurrence"] = entry
    return result
