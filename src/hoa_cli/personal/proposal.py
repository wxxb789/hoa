"""Plan and apply evidence-backed edits to personal skills."""

from __future__ import annotations

import difflib
from collections import Counter
from pathlib import Path
from typing import Any

from ..markdown import normalize_newlines, section_span
from ..proposal_record import (
    is_pending_proposal,
    record_digest,
    validate_proposal_record,
)
from ..skill_rules import (
    EMPTY_PREFERENCES,
    PROTECTED_HEADING_RE,
    PersonalError,
    bounded_line,
)
from .compose_render import _sync_trigger_description
from .graph import check_skills_root
from .mutation import PersonalWrite, plan_skill_change, run_personal_write
from .routing import extract_trigger_terms, prompt_matches_terms
from .skillfile import (
    BLOCK_OWNERS,
    BLOCK_RE,
    Block,
    append_to_section,
    detect_newline,
    editable_structure,
    entry_path,
    load_manifest,
    parse_blocks,
    read_text_file,
    replace_section_body,
    sha256_text,
    split_frontmatter,
)
from .snapshots import snapshot_id_for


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


def _structure(text: str, source: Path) -> list[tuple[str, str]]:
    """Capture headings and gate bodies; neither may change during a proposal."""
    markers = editable_structure(text, source)
    result = []
    for index, marker in enumerate(markers):
        gate = ""
        if marker.kind == "heading" and PROTECTED_HEADING_RE.search(marker.title):
            end = next(
                (
                    following.start
                    for following in markers[index + 1 :]
                    if following.kind == "heading"
                    and following.level <= marker.level
                    and following.nesting <= marker.nesting
                ),
                len(text),
            )
            gate = text[marker.end : end]
        # Appending at EOF may terminate the last marker's line without changing the block.
        source_text = (
            text[marker.start : marker.end].removesuffix("\n").removesuffix("\r")
        )
        result.append((source_text, gate))
    return result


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
    bounds = section_span(body, target_section)
    if bounds is None:
        raise PersonalError(f"{skill_md}: target_section {target_section!r} not found")
    start, end = bounds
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
        original_structure = _structure(body, skill_md)
        new_body, block_changes, placement = _proposed_text(
            record,
            body,
            blocks=blocks,
            skill_md=skill_md,
            manifest=manifest,
            adopt_user_blocks=adopt_user_blocks,
        )
        if new_body != body:
            if _structure(new_body, skill_md) != original_structure:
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
