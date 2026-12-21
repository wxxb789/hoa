"""One renderer for composed skills, including projected Evolve candidates."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Sequence

import yaml

from .graph import HTML_COMMENT_RE, VISIBLE_DESCRIPTION_MAX
from .skillfile import (
    PersonalError,
    read_text_file,
    render_block,
    section_body,
    sha256_text,
    split_frontmatter,
)

CONDITION_RE = re.compile(
    r"^- When the request matches (.+): Read \.\./([a-z0-9-]+)/SKILL\.md\b", re.M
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


def _render_capabilities_body(
    capabilities: Sequence[str],
    dest: Path,
    extra_paths: dict[str, Path] | None = None,
) -> str:
    lines = [
        "Load a capability only when its condition matches; keep must-hold rules above "
        "in this parent.",
    ]
    for capability in capabilities:
        skill_dir = (
            extra_paths[capability]
            if extra_paths is not None and capability in extra_paths
            else dest / capability
        )
        condition = _capability_condition(capability, skill_dir)
        lines.append(
            f"- When the request matches {condition}: Read ../{capability}/SKILL.md "
            "(relative to this skill's directory) and follow it. Do not call the Skill "
            "tool for it."
        )
    return "\n".join(lines)


def _render_triggers_body(name: str, triggers: Sequence[str]) -> str:
    entries = [trigger.strip() for trigger in triggers if trigger.strip()]
    if not entries:
        entries = [f"the user asks for the {name} workflow"]
    return "\n".join(f"- {entry}" for entry in entries)


def _render_preferences_body(preferences: Sequence[str]) -> str:
    entries = [preference.strip() for preference in preferences if preference.strip()]
    if not entries:
        entries = [
            "Add personal preferences here; edits inside this block are preserved."
        ]
    return "\n".join(f"- {entry}" for entry in entries)


def _render_blocks(
    name: str,
    capabilities: Sequence[str],
    *,
    dest: Path,
    triggers: Sequence[str],
    preferences: Sequence[str],
    extra_paths: dict[str, Path],
) -> dict[str, str]:
    return {
        "triggers": _render_triggers_body(name, triggers),
        "preferences": _render_preferences_body(preferences),
        "capabilities": _render_capabilities_body(capabilities, dest, extra_paths),
    }


def _render_description(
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


def _sync_trigger_description(
    text: str, path: Path, capabilities: Sequence[str]
) -> tuple[str, list[str]]:
    frontmatter, _, body = split_frontmatter(text, path)
    triggers = _trigger_entries(body)
    frontmatter["description"] = _render_description(
        path.parent.name, capabilities, triggers
    )
    header = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True)
    return f"---\n{header}---\n{body}", triggers


def _render_summary(name: str, capabilities: Sequence[str]) -> str:
    return f"personal entry skill {name} composed by reference from " + ", ".join(
        capabilities
    )


def _title(name: str) -> str:
    return " ".join(part.capitalize() for part in name.split("-"))


def _render_skill_text(
    *,
    name: str,
    capabilities: Sequence[str],
    triggers: Sequence[str],
    blocks: dict[str, str],
) -> str:
    description = _render_description(name, capabilities, triggers)
    summary = _render_summary(name, capabilities)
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


def _render_sidecar(name: str, description: str) -> str:
    short = _first_sentence(description)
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


def _block_map(blocks: dict[str, str]) -> dict[str, dict[str, str]]:
    owners = {"triggers": "user", "preferences": "user", "capabilities": "managed"}
    return {
        block_id: {"owner": owners[block_id], "sha256": sha256_text(body)}
        for block_id, body in blocks.items()
    }
