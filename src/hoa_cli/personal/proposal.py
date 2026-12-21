"""Evidence-backed `hoa.proposal.v1` validation and safe proposal adoption."""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

from .graph import (
    check_skills_root,
    extract_trigger_terms,
    prompt_matches_terms,
)
from .skillfile import (
    SLUG_RE,
    PersonalError,
    append_to_section,
    create_snapshot,
    detect_newline,
    load_manifest,
    normalize_newlines,
    parse_blocks,
    read_text_file,
    replace_section_body,
    save_manifest,
    sha256_text,
    write_text_file,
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
MARKER_PREFIX = "<!-- hoa:block:"


def _require_nonempty_string(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PersonalError(f"{where} must be a non-empty string, got {value!r}")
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
        extra = sorted(set(entry) - set(EXAMPLE_KEYS))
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


def validate_proposal_record(record: object, *, source: str = "proposal") -> dict[str, Any]:
    """Validate a `hoa.proposal.v1` object fail-closed and return a normalized copy."""
    if not isinstance(record, dict):
        raise PersonalError(f"{source}: proposal must be a JSON object")
    missing = sorted(REQUIRED_KEYS - set(record))
    if missing:
        raise PersonalError(f"{source}: missing keys: {missing}")
    extra = sorted(set(record) - REQUIRED_KEYS)
    if extra:
        raise PersonalError(f"{source}: unknown keys: {extra}")
    if record.get("schema_version") != PROPOSAL_SCHEMA_VERSION:
        raise PersonalError(
            f"{source}: schema_version must be {PROPOSAL_SCHEMA_VERSION!r}, "
            f"got {record.get('schema_version')!r}"
        )
    proposal_id = _require_nonempty_string(record["proposal_id"], f"{source}: proposal_id")
    if not SLUG_RE.fullmatch(proposal_id):
        raise PersonalError(
            f"{source}: proposal_id must be kebab-case slug, got {proposal_id!r}"
        )
    title = _require_nonempty_string(record["title"], f"{source}: title")
    rationale = _require_nonempty_string(record["rationale"], f"{source}: rationale")
    target_skill = record["target_skill"]
    if target_skill is not None:
        _require_nonempty_string(target_skill, f"{source}: target_skill")
        if not SLUG_RE.fullmatch(target_skill):
            raise PersonalError(
                f"{source}: target_skill must be a kebab-case slug or null, "
                f"got {target_skill!r}"
            )
    target_section = _require_nonempty_string(
        record["target_section"], f"{source}: target_section"
    ).strip()
    if target_section.startswith("#"):
        raise PersonalError(
            f"{source}: target_section must be the heading name without leading '#', "
            f"got {target_section!r}"
        )
    proposed_markdown = _require_nonempty_string(
        record["proposed_markdown"], f"{source}: proposed_markdown"
    )
    if MARKER_PREFIX in proposed_markdown:
        raise PersonalError(
            f"{source}: proposed_markdown may not inject ownership block markers"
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
        extra = sorted(set(entry) - set(EVIDENCE_KEYS))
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
    if data_origin not in DATA_ORIGINS:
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
    return {
        "schema_version": PROPOSAL_SCHEMA_VERSION,
        "proposal_id": proposal_id,
        "title": title,
        "rationale": rationale,
        "target_skill": target_skill,
        "target_section": target_section,
        "proposed_markdown": normalize_newlines(proposed_markdown),
        "positive_examples": positive_examples,
        "hard_negatives": hard_negatives,
        "evidence_refs": validated_refs,
        "data_origin": data_origin,
        "weakens_gate": False,
    }


def load_proposal(path: Path) -> dict[str, Any]:
    target = Path(path)
    if not target.is_file():
        raise PersonalError(f"{target}: proposal file does not exist")
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PersonalError(f"{target}: unreadable proposal JSON ({error})") from error
    return validate_proposal_record(record, source=str(target))


def validate_proposal_triggers(
    record: dict[str, Any],
    skill_text: str,
    *,
    skill_md: Path,
) -> None:
    terms = extract_trigger_terms(skill_text, record["proposed_markdown"])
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


def _blocks_in_section(section_text: str, blocks: dict[str, Any]) -> list[Any]:
    present = []
    for block_id, block in blocks.items():
        if f"hoa:block:begin {block_id} " in section_text:
            present.append(block)
    return present


def _proposed_text(
    record: dict[str, Any],
    old_text: str,
    *,
    skill_md: Path,
    manifest: dict[str, Any],
    adopt_user_blocks: bool,
) -> str:
    raw = normalize_newlines(old_text)
    target_section = record["target_section"]
    blocks = parse_blocks(raw, skill_md)
    from .skillfile import section_body

    section = section_body(raw, target_section)
    if section is None:
        raise PersonalError(f"{skill_md}: target_section {target_section!r} not found")
    inside = _blocks_in_section(section, blocks)
    if inside and not adopt_user_blocks:
        for block in inside:
            actual = sha256_text(block.body)
            recorded = (
                manifest.get("blocks", {}).get(block.id, {}).get("sha256")
                if isinstance(manifest.get("blocks"), dict)
                else None
            )
            if block.owner == "user" and recorded and actual != recorded:
                raise PersonalError(
                    f"proposal would overwrite user-edited block {block.id!r} in "
                    f"{skill_md}; pass --adopt to replace it explicitly"
                )
        # Preserve ownership blocks and append the proposed block after them.
        return append_to_section(
            raw, target_section, record["proposed_markdown"], skill_md
        )
    if inside and adopt_user_blocks:
        return replace_section_body(
            raw, target_section, record["proposed_markdown"], skill_md
        )
    return replace_section_body(raw, target_section, record["proposed_markdown"], skill_md)


def _unified_diff(old_text: str, new_text: str, relative_path: str) -> str:
    lines = list(
        difflib.unified_diff(
            normalize_newlines(old_text).splitlines(),
            normalize_newlines(new_text).splitlines(),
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
    target_skill = record.get("target_skill")
    if target_skill is not None and name is not None and target_skill != name:
        raise PersonalError(
            f"proposal target_skill {target_skill!r} does not match --name {name!r}"
        )
    resolved_name = name if name is not None else target_skill
    if resolved_name is None:
        raise PersonalError(
            "proposal target_skill is null; pass --name to select the target user skill"
        )
    skill_dir = Path(dest) / resolved_name
    if not skill_dir.is_dir():
        raise PersonalError(f"{skill_dir}: target skill directory does not exist")
    manifest = load_manifest(skill_dir)
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        raise PersonalError(f"{skill_md}: missing SKILL.md")
    old_raw = read_text_file(skill_md)
    newline = detect_newline(old_raw)
    old_text = normalize_newlines(old_raw)
    new_text = _proposed_text(
        record,
        old_text,
        skill_md=skill_md,
        manifest=manifest,
        adopt_user_blocks=adopt_user_blocks,
    )
    validate_proposal_triggers(record, new_text, skill_md=skill_md)
    findings = check_skills_root(
        Path(dest), overrides={skill_md: new_text}
    )
    if findings:
        raise PersonalError(
            "proposal breaks composition checks: " + "; ".join(findings)
        )
    relative = f"{resolved_name}/SKILL.md"
    return {
        "proposal": record,
        "name": resolved_name,
        "skill_dir": skill_dir,
        "skill_md": skill_md,
        "manifest": manifest,
        "old_text": old_text,
        "new_text": new_text,
        "newline": newline,
        "relative_path": relative,
        "diff": _unified_diff(old_text, new_text, relative),
        "changed": old_text != new_text,
    }


def apply_proposal(
    record: dict[str, Any],
    *,
    dest: Path,
    name: str | None,
    adopt_user_blocks: bool = False,
) -> dict[str, Any]:
    plan = plan_proposal(
        record,
        dest=dest,
        name=name,
        adopt_user_blocks=adopt_user_blocks,
    )
    skill_dir: Path = plan["skill_dir"]
    skill_md: Path = plan["skill_md"]
    manifest: dict[str, Any] = plan["manifest"]
    record = plan["proposal"]
    snapshot = create_snapshot(
        skill_dir, manifest, f"proposal:{record['proposal_id']}"
    )
    if plan["changed"]:
        write_text_file(skill_md, plan["new_text"], plan["newline"])
    blocks = parse_blocks(plan["new_text"], skill_md)
    manifest["blocks"] = {
        block_id: {
            "owner": block.owner,
            "sha256": sha256_text(block.body),
        }
        for block_id, block in sorted(blocks.items())
    }
    adoption = {
        "proposal_id": record["proposal_id"],
        "title": record["title"],
        "target_skill": plan["name"],
        "target_section": record["target_section"],
        "data_origin": record["data_origin"],
        "evidence_refs": record["evidence_refs"],
        "weakens_gate": False,
    }
    manifest.setdefault("proposal_adoptions", []).append(adoption)
    recurrence = manifest.setdefault("recurrence", {})
    entry = recurrence.setdefault(
        record["proposal_id"],
        {
            "count": 0,
            "target_skills": [],
            "target_sections": [],
            "data_origins": [],
        },
    )
    if not isinstance(entry, dict):
        entry = {"count": 0, "target_skills": [], "target_sections": [], "data_origins": []}
        recurrence[record["proposal_id"]] = entry
    count_value = entry.get("count", 0)
    count = (
        count_value
        if isinstance(count_value, int) and not isinstance(count_value, bool)
        else 0
    )
    entry["count"] = count + 1
    for key, value in (
        ("target_skills", plan["name"]),
        ("target_sections", record["target_section"]),
        ("data_origins", record["data_origin"]),
    ):
        values = entry.setdefault(key, [])
        if isinstance(values, list) and value not in values:
            values.append(value)
    save_manifest(skill_dir, manifest)
    return {
        "ok": True,
        "proposal_id": record["proposal_id"],
        "target_skill": plan["name"],
        "target_section": record["target_section"],
        "changed": plan["changed"],
        "diff": plan["diff"],
        "snapshot": snapshot,
        "adoption": adoption,
        "recurrence": entry,
    }
