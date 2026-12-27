"""The managed personal entry skill: its template, ownership blocks, and manifest config."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from ..skill_rules import (
    EMPTY_PREFERENCES,
    PROTECTED_HEADING_RE,
    is_must_hold,
    validate_lines,
)
from .routing import HTML_COMMENT_RE, VISIBLE_DESCRIPTION_MAX
from .skillfile import (
    BLOCK_OWNERS,
    PersonalError,
    apply_block_updates,
    editable_structure,
    insert_block_in_section,
    new_manifest,
    parse_blocks,
    protected_structure,
    read_text_file,
    render_block,
    replace_block_body,
    section_body,
    sha256_text,
    split_frontmatter,
    validate_slug,
)


def entry_config(manifest: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """Return the validated capabilities, triggers, and preferences an entry composes."""
    capabilities = manifest.get("base_refs", [])
    triggers = manifest.get("triggers", [])
    preferences = manifest.get("preferences", [])
    if not isinstance(capabilities, list) or not all(
        isinstance(item, str) for item in capabilities
    ):
        raise PersonalError("manifest base_refs must be a list of skill names")
    if not capabilities:
        raise PersonalError("manifest base_refs must not be empty")
    for name in capabilities:
        validate_slug(name, label="capability name")
    if not isinstance(triggers, list) or not all(
        isinstance(item, str) for item in triggers
    ):
        raise PersonalError("manifest triggers must be a list of strings")
    if not isinstance(preferences, list) or not all(
        isinstance(item, str) for item in preferences
    ):
        raise PersonalError("manifest preferences must be a list of strings")
    return list(capabilities), list(triggers), list(preferences)


def render_entry(
    skill_dir: Path,
    capabilities: list[str],
    *,
    triggers: list[str],
    preferences: list[str],
    staged: Mapping[Path, Path] | None = None,
) -> tuple[dict[str, Any], str]:
    """Render a new entry's manifest and SKILL.md text.

    `staged` maps capability packages that are not published yet to their payloads, so
    their conditions are read from the payload instead of the skills root.
    """
    name = skill_dir.name
    blocks = {
        "triggers": _triggers_body(name, triggers),
        "preferences": _preferences_body(preferences),
        "capabilities": _capabilities_body(capabilities, skill_dir.parent, staged),
    }
    manifest = new_manifest(
        name=name,
        base_refs=capabilities,
        triggers=triggers,
        preferences=preferences,
        blocks={
            block_id: {"owner": BLOCK_OWNERS[block_id], "sha256": sha256_text(body)}
            for block_id, body in blocks.items()
        },
    )
    return manifest, _skill_text(
        name=name, capabilities=capabilities, triggers=triggers, blocks=blocks
    )


def render_sidecar(
    name: str, capabilities: Sequence[str], triggers: Sequence[str]
) -> str:
    """Render an entry's agents/openai.yaml from the description its triggers produce."""
    short = _first_sentence(_description(name, capabilities, triggers))
    if len(short) > 80:
        short = short[:77].rstrip() + "..."
    payload = {
        "interface": {
            "display_name": _title(name),
            "short_description": short,
            "default_prompt": f"Use ${name} to run my personal workflow.",
        }
    }
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def refresh_description(
    text: str, path: Path, capabilities: Sequence[str], *, summary: bool = False
) -> tuple[str, list[str]]:
    """Rewrite the description from the Triggers block; return the text and triggers.

    With `summary`, also rewrite `metadata.summary` and `summary_zh`, which name the
    capabilities.
    """
    frontmatter, _, body = split_frontmatter(text, path)
    triggers = _trigger_entries(body)
    name = path.parent.name
    frontmatter["description"] = _description(name, capabilities, triggers)
    if summary:
        line = _summary(name, capabilities)
        frontmatter["metadata"]["summary"] = line
        frontmatter["metadata"]["summary_zh"] = line
    header = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True)
    return f"---\n{header}---\n{body}", triggers


def update_entry(
    skill_dir: Path,
    manifest: dict[str, Any],
    text: str,
    capabilities: list[str],
    *,
    staged: Mapping[Path, Path] | None = None,
    adopt: bool = False,
) -> tuple[dict[str, Any], str]:
    """Re-render the managed capabilities block for `capabilities`; keep user blocks.

    A hand-edited capabilities block is refused unless `adopt`. A changed capability
    list also rewrites the description and summary. Returns the manifest and text.
    """
    path = skill_dir / "SKILL.md"
    previous, triggers, _ = entry_config(manifest)
    blocks = parse_blocks(text, path)
    recorded_blocks = manifest["blocks"]
    updates: dict[str, tuple[str, str]] = {}
    for block_id in ("triggers", "preferences"):
        if block_id in blocks:
            block = blocks[block_id]
            if block.owner != "user":
                raise PersonalError(
                    f"{path}: block {block_id!r} must be user-owned, "
                    f"got {block.owner!r}"
                )
            updates[block_id] = ("user", block.body)
    capabilities_body = _capabilities_body(capabilities, skill_dir.parent, staged)
    if "capabilities" in blocks:
        block = blocks["capabilities"]
        if block.owner != "managed":
            raise PersonalError(
                f"{path}: block 'capabilities' must be managed-owned, "
                f"got {block.owner!r}"
            )
        actual = sha256_text(block.body)
        recorded_sha = recorded_blocks["capabilities"]["sha256"]
        if actual != recorded_sha and not adopt:
            raise PersonalError(
                f"{path}: managed block 'capabilities' was edited since the last "
                f"update (expected sha256 {recorded_sha}, got {actual}); pass --adopt "
                "to overwrite it explicitly"
            )
        updates["capabilities"] = ("managed", capabilities_body)
    new_text = apply_block_updates(text, updates, path) if updates else text
    if "capabilities" not in blocks:
        new_text = insert_block_in_section(
            new_text,
            "Conditional Capabilities",
            render_block("capabilities", "managed", capabilities_body),
            path,
        )
    if previous != capabilities:
        new_text, triggers = refresh_description(
            new_text, path, capabilities, summary=True
        )
    new_blocks = parse_blocks(new_text, path)
    block_map = recorded_blocks | {
        block_id: {
            "owner": block.owner,
            "sha256": sha256_text(block.body),
        }
        for block_id, block in new_blocks.items()
        if block_id in updates or block_id == "capabilities"
    }
    return manifest | {
        "base_refs": capabilities,
        "triggers": triggers,
        "blocks": block_map,
    }, new_text


def merge_entry(
    skill_dir: Path,
    manifest: dict[str, Any],
    text: str,
    additions: list[str],
    *,
    staged: Mapping[Path, Path] | None = None,
) -> tuple[dict[str, Any], str]:
    """Append references to `additions` to the unedited managed capabilities block."""
    path = skill_dir / "SKILL.md"
    _, _, body = split_frontmatter(text, path)
    block = parse_blocks(body, path).get("capabilities")
    if block is None or block.owner != "managed":
        raise PersonalError(f"{path}: merge requires the managed capabilities block")
    if sha256_text(block.body) != manifest["blocks"]["capabilities"]["sha256"]:
        raise PersonalError(
            f"{path}: merge refuses a manually edited capabilities block"
        )
    if any(f"../{capability}/SKILL.md" in body for capability in additions):
        raise PersonalError(
            f"{path}: merge would duplicate an existing capability reference"
        )
    if protected_structure(block.body, path):
        raise PersonalError(
            f"{path}: merge cannot append to a structured capabilities block"
        )
    new_links = _capabilities_body(additions, skill_dir.parent, staged).split("\n", 1)[
        1
    ]
    updated, record = replace_block_body(body, block, block.body + "\n" + new_links)
    if protected_structure(body, path) != protected_structure(updated, path):
        raise PersonalError(f"{path}: merge changes headings or protected gate content")
    return dict(
        manifest,
        base_refs=[*manifest["base_refs"], *additions],
        blocks={**manifest["blocks"], "capabilities": record},
    ), text[: len(text) - len(body)] + updated


def check_retirable(skill_dir: Path, manifest: dict[str, Any], text: str) -> None:
    """Refuse retirement unless the entry is the standard template plus removable rules."""
    path = skill_dir / "SKILL.md"
    _, _, body = split_frontmatter(text, path)
    caps, triggers, _ = entry_config(manifest)
    standard = _skill_text(
        name=skill_dir.name,
        capabilities=caps,
        triggers=triggers,
        blocks={
            "triggers": "",
            "preferences": "",
            "capabilities": "",
        },
    )
    _, _, standard_body = split_frontmatter(standard, path)
    if section_body(body, "Must-hold rules") != section_body(
        standard_body, "Must-hold rules"
    ):
        raise PersonalError(
            f"{path}: retirement cannot deactivate nonstandard Must-hold rules"
        )
    for marker in editable_structure(body, path):
        if (
            marker.kind == "heading"
            and PROTECTED_HEADING_RE.search(marker.title)
            and not is_must_hold(marker.title)
        ):
            raise PersonalError(
                f"{path}: retirement cannot deactivate protected gate sections"
            )
    blocks = parse_blocks(body, path)
    for key in ("triggers", "preferences", "capabilities"):
        if key not in blocks:
            raise PersonalError(
                f"{path}: retirement requires the composed {key!r} block"
            )
    if blocks["capabilities"].body != _capabilities_body(caps, skill_dir.parent):
        raise PersonalError(
            f"{path}: retirement cannot deactivate custom capability instructions"
        )
    for key in ("triggers", "preferences"):
        value = blocks[key].body
        if key == "preferences" and value == f"- {EMPTY_PREFERENCES}":
            continue
        validate_lines(value, key, f"{path}: exact target Markdown", removable=True)
    # Only ordinary composed instructions can be removed from host discovery automatically.
    # Preserve scope by refusing any unclassified prose outside the recognized blocks.
    assembled = body
    for block in sorted(blocks.values(), key=lambda item: item.start, reverse=True):
        if block.id not in ("triggers", "preferences", "capabilities"):
            raise PersonalError(
                f"{path}: retirement cannot classify ownership block {block.id!r}"
            )
        assembled = assembled[: block.start] + assembled[block.end :]
    template = standard_body
    for block in sorted(
        parse_blocks(standard_body, path).values(),
        key=lambda item: item.start,
        reverse=True,
    ):
        template = template[: block.start] + template[block.end :]
    if assembled.split() != template.split():
        raise PersonalError(
            f"{path}: retirement cannot deactivate unclassified manual instructions"
        )


def _first_sentence(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    parts = re.split(r"(?<=[.!?])\s", cleaned, maxsplit=1)
    return parts[0].strip()


def _capability_condition(capability: str, skill_dir: Path) -> str:
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_file():
        try:
            frontmatter, _raw, _body = split_frontmatter(
                read_text_file(skill_md), skill_md
            )
            description = frontmatter.get("description")
            first = _first_sentence(description if isinstance(description, str) else "")
            if first:
                return first if len(first) <= 120 else first[:117].rstrip() + "..."
        except PersonalError:
            pass
    return f"the {capability} workflow"


def _capabilities_body(
    capabilities: Sequence[str],
    dest: Path,
    staged: Mapping[Path, Path] | None = None,
) -> str:
    payloads = {target.name: payload for target, payload in (staged or {}).items()}
    lines = [
        "Load a capability only when its condition matches; keep must-hold rules above "
        "in this parent.",
    ]
    for capability in capabilities:
        condition = _capability_condition(
            capability, payloads.get(capability, dest / capability)
        )
        lines.append(
            f"- When the request matches {condition}: Read ../{capability}/SKILL.md "
            "(relative to this skill's directory) and follow it. Do not call the Skill "
            "tool for it."
        )
    return "\n".join(lines)


def _triggers_body(name: str, triggers: Sequence[str]) -> str:
    entries = [trigger.strip() for trigger in triggers if trigger.strip()]
    if not entries:
        entries = [f"the user asks for the {name} workflow"]
    return "\n".join(f"- {entry}" for entry in entries)


def _preferences_body(preferences: Sequence[str]) -> str:
    entries = [preference.strip() for preference in preferences if preference.strip()]
    if not entries:
        entries = [EMPTY_PREFERENCES]
    return "\n".join(f"- {entry}" for entry in entries)


def _description(
    name: str,
    capabilities: Sequence[str],
    triggers: Sequence[str],
) -> str:
    trigger_text = "; ".join(t.strip() for t in triggers if t.strip()) or (
        f"the {name} workflow"
    )
    prefix = f"User-owned personal entry skill {name}: "
    cap_text = ", ".join(capabilities)
    if len(cap_text) > 140:
        cap_text = cap_text[:137].rstrip(", ") + "..."
    suffix = f". Conditionally loads {cap_text} by reference."
    limit = VISIBLE_DESCRIPTION_MAX - len(prefix) - len(suffix)
    if len(trigger_text) > limit:
        trigger_text = trigger_text[: limit - 3].rstrip() + "..."
    return prefix + trigger_text + suffix


def _trigger_entries(body: str) -> list[str]:
    section = section_body(HTML_COMMENT_RE.sub("", body), "Triggers") or ""
    return [
        line.strip().removeprefix("- ") for line in section.splitlines() if line.strip()
    ]


def _summary(name: str, capabilities: Sequence[str]) -> str:
    return f"personal entry skill {name} composed by reference from " + ", ".join(
        capabilities
    )


def _title(name: str) -> str:
    return " ".join(part.capitalize() for part in name.split("-"))


def _skill_text(
    *,
    name: str,
    capabilities: Sequence[str],
    triggers: Sequence[str],
    blocks: dict[str, str],
) -> str:
    description = _description(name, capabilities, triggers)
    summary = _summary(name, capabilities)
    parts = [
        "---",
        f"name: {json.dumps(name, ensure_ascii=False)}",
        f"description: {json.dumps(description, ensure_ascii=False)}",
        "metadata:",
        '  revision: "1"',
        '  kind: "entry"',
        '  areas: "software-development,work-management,self-management"',
        '  targets: "runtime-agnostic"',
        f"  summary: {json.dumps(summary, ensure_ascii=False)}",
        f"  summary_zh: {json.dumps(summary, ensure_ascii=False)}",
        "---",
        "",
        f"# {_title(name)}",
        "",
        "## Must-hold rules",
        "",
        "- Stop and ask the user before any external, destructive, or side-effecting action; "
        "loading a capability never authorizes it.",
        "- Keep must-hold rules in this parent; when a capability is not loaded, state the "
        "limit instead of inventing its workflow.",
        "- Report only what was actually verified and name any unverified surface.",
        "",
        "## Triggers",
        "",
        render_block("triggers", "user", blocks["triggers"]),
        "",
        "## Preferences",
        "",
        render_block("preferences", "user", blocks["preferences"]),
        "",
        "## Conditional Capabilities",
        "",
        render_block("capabilities", "managed", blocks["capabilities"]),
        "",
    ]
    return "\n".join(parts)
