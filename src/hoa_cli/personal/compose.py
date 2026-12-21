"""Personal entry-skill composition, discovery, updates, and rollback."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import yaml

from .graph import (
    HIDDEN_KEY,
    REFERENCE_RE,
    check_skills_root,
    content_hash_dir,
    discover_skill_dirs,
    host_visible_names,
    inspect_root,
    prompt_matches_skill,
    visible_footprint,
)
from .skillfile import (
    DEFAULT_CAPABILITIES,
    MANIFEST_NAME,
    SNAPSHOT_DIR,
    PersonalError,
    apply_block_updates,
    create_snapshot,
    detect_newline,
    insert_block_in_section,
    load_manifest,
    manifest_path,
    new_manifest,
    normalize_newlines,
    parse_blocks,
    read_text_file,
    render_block,
    rollback_snapshot,
    save_manifest,
    sha256_text,
    split_frontmatter,
    validate_slug,
    write_text_file,
)

SKIP_COPY = (SNAPSHOT_DIR, MANIFEST_NAME)
BLOCK_ORDER = ("triggers", "preferences", "capabilities")


@dataclass(frozen=True)
class CatalogSkill:
    name: str
    path: Path
    category: str
    hidden: bool
    description: str


def _source_root(source: Path | None) -> Path:
    candidates: list[Path] = []
    if source is not None:
        candidates.append(Path(source))
    env_value = os.environ.get("HOA_PERSONAL_SOURCE")
    if env_value:
        candidates.append(Path(env_value))
    candidates.append(Path.cwd() / "skills")
    candidates.append(Path(__file__).resolve().parents[3] / "skills")
    for candidate in candidates:
        if (candidate / "skills").is_dir():
            return (candidate / "skills").resolve()
        if candidate.is_dir() and any(candidate.glob("*/SKILL.md")) or (
            candidate.is_dir() and any(candidate.glob("*/*/SKILL.md"))
        ):
            return candidate.resolve()
    raise PersonalError(
        "cannot locate a HOA skills source; pass --source <skills-root> or set "
        "HOA_PERSONAL_SOURCE"
    )


def scan_catalog(source: Path | None = None) -> tuple[Path, dict[str, CatalogSkill]]:
    root = _source_root(source)
    by_name: dict[str, CatalogSkill] = {}
    seen_paths: dict[str, Path] = {}
    for directory in discover_skill_dirs(root):
        skill_md = directory / "SKILL.md"
        try:
            frontmatter, _raw, _body = split_frontmatter(
                read_text_file(skill_md), skill_md
            )
        except PersonalError as error:
            raise PersonalError(f"source catalog is invalid: {error}") from error
        name = frontmatter.get("name")
        if not isinstance(name, str) or not name.strip() or name != directory.name:
            raise PersonalError(
                f"{skill_md}: skill name {name!r} does not match directory "
                f"{directory.name!r}"
            )
        if name in by_name:
            raise PersonalError(
                f"name collision: skill {name!r} found at "
                f"{seen_paths[name]} and {directory}"
            )
        rel_parts = directory.relative_to(root).parts
        category = rel_parts[0] if len(rel_parts) > 1 else ""
        description = frontmatter.get("description")
        by_name[name] = CatalogSkill(
            name=name,
            path=directory.resolve(),
            category=category,
            hidden=frontmatter.get(HIDDEN_KEY) is True,
            description=description if isinstance(description, str) else "",
        )
        seen_paths[name] = directory
    return root, by_name


def _referenced_sibling_names(skill_dir: Path) -> set[str]:
    names: set[str] = set()
    files = [skill_dir / "SKILL.md"]
    references = skill_dir / "references"
    if references.is_dir():
        files.extend(sorted(references.rglob("*.md")))
    for path in files:
        if not path.is_file():
            continue
        for line in read_text_file(path).splitlines():
            for match in REFERENCE_RE.finditer(line):
                if any(ch in match.group(0) for ch in "<>*{}") or "..." in match.group(0):
                    continue
                names.add(match.group(2))
    return names


def _closure_names(
    catalog: dict[str, CatalogSkill],
    requested: Sequence[str],
) -> list[str]:
    seen: set[str] = set()
    pending = list(dict.fromkeys(requested))
    ordered: list[str] = []
    while pending:
        name = pending.pop(0)
        if name in seen:
            continue
        if name not in catalog:
            raise PersonalError(
                f"unknown capability {name!r}; available: {', '.join(sorted(catalog))}"
            )
        seen.add(name)
        ordered.append(name)
        for referenced in sorted(_referenced_sibling_names(catalog[name].path)):
            if referenced in catalog and referenced not in seen:
                pending.append(referenced)
    return ordered


def _copy_skill_dir(source: Path, destination: Path) -> None:
    if destination.exists():
        if destination.is_dir() and content_hash_dir(destination) == content_hash_dir(source):
            return
        raise PersonalError(
            f"name collision: {destination} already exists and differs from source {source}"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        source,
        destination,
        copy_function=shutil.copy2,
        ignore=shutil.ignore_patterns(*SKIP_COPY),
    )


def _install_capabilities(
    catalog: dict[str, CatalogSkill],
    dest: Path,
    requested: Sequence[str],
    created: list[Path],
) -> list[str]:
    closure = _closure_names(catalog, requested)
    for name in closure:
        destination = dest / name
        existed = destination.exists()
        _copy_skill_dir(catalog[name].path, destination)
        if not existed and destination.exists():
            created.append(destination)
    return closure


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
        entries = ["Add personal preferences here; edits inside this block are preserved."]
    return "\n".join(f"- {entry}" for entry in entries)


def _render_blocks(
    name: str,
    capabilities: Sequence[str],
    *,
    dest: Path,
    triggers: Sequence[str],
    preferences: Sequence[str],
) -> dict[str, str]:
    return {
        "triggers": _render_triggers_body(name, triggers),
        "preferences": _render_preferences_body(preferences),
        "capabilities": _render_capabilities_body(capabilities, dest),
    }


def _render_description(
    name: str,
    capabilities: Sequence[str],
    triggers: Sequence[str],
) -> str:
    trigger_text = "; ".join(t.strip() for t in triggers if t.strip()) or (
        f"the {name} workflow"
    )
    cap_text = ", ".join(capabilities)
    text = (
        f"User-owned personal entry skill {name}: {trigger_text}. "
        f"Conditionally loads {cap_text} by reference."
    )
    if len(text) <= 350:
        return text
    text = (
        f"User-owned personal skill {name}: {trigger_text}. "
        f"Loads {cap_text} by reference."
    )
    if len(text) <= 350:
        return text
    return text[:347].rstrip() + "..."


def _render_summary(name: str, capabilities: Sequence[str]) -> str:
    return (
        f"personal entry skill {name} composed by reference from "
        + ", ".join(capabilities)
    )


def _title(name: str) -> str:
    return " ".join(part.capitalize() for part in name.split("-"))


def _render_skill_text(
    *,
    name: str,
    capabilities: Sequence[str],
    dest: Path,
    triggers: Sequence[str],
    preferences: Sequence[str],
) -> str:
    blocks = _render_blocks(
        name,
        capabilities,
        dest=dest,
        triggers=triggers,
        preferences=preferences,
    )
    description = _render_description(name, capabilities, triggers)
    summary = _render_summary(name, capabilities)
    parts = [
        "---",
        f"name: {name}",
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


def _skill_config(manifest: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    capabilities = manifest.get("base_refs", [])
    triggers = manifest.get("triggers", [])
    preferences = manifest.get("preferences", [])
    if not isinstance(capabilities, list) or not all(
        isinstance(item, str) for item in capabilities
    ):
        raise PersonalError("manifest base_refs must be a list of skill names")
    if not capabilities:
        raise PersonalError("manifest base_refs must not be empty")
    if not isinstance(triggers, list) or not all(isinstance(item, str) for item in triggers):
        raise PersonalError("manifest triggers must be a list of strings")
    if not isinstance(preferences, list) or not all(
        isinstance(item, str) for item in preferences
    ):
        raise PersonalError("manifest preferences must be a list of strings")
    return list(capabilities), list(triggers), list(preferences)


def _normalize_capabilities(values: Sequence[str] | None) -> list[str]:
    if not values:
        return list(DEFAULT_CAPABILITIES)
    parsed: list[str] = []
    for value in values:
        for part in str(value).split(","):
            name = part.strip()
            if not name:
                continue
            validate_slug(name, label="capability name")
            if name not in parsed:
                parsed.append(name)
    if not parsed:
        raise PersonalError("at least one capability is required")
    return parsed


def init_skill(
    *,
    name: str,
    dest: Path,
    capabilities: Sequence[str] | None = None,
    triggers: Sequence[str] = (),
    preferences: Sequence[str] = (),
    source: Path | None = None,
) -> dict[str, Any]:
    validate_slug(name, label="skill name")
    dest = Path(dest)
    selected = _normalize_capabilities(capabilities)
    if name in selected:
        raise PersonalError(
            f"name collision: skill name {name!r} collides with capability {name!r}"
        )
    source_root, catalog = scan_catalog(source)
    trigger_list = [item.strip() for item in triggers if item.strip()]
    preference_list = [item.strip() for item in preferences if item.strip()]
    skill_dir = dest / name
    if skill_dir.exists():
        if manifest_path(skill_dir).is_file():
            existing = load_manifest(skill_dir)
            existing_caps, existing_triggers, existing_preferences = _skill_config(existing)
            rendered = _render_skill_text(
                name=name,
                capabilities=selected,
                dest=dest,
                triggers=trigger_list,
                preferences=preference_list,
            )
            if (
                existing_caps == selected
                and existing_triggers == trigger_list
                and existing_preferences == preference_list
                and normalize_newlines(read_text_file(skill_dir / "SKILL.md"))
                == rendered
                and all(
                    (dest / cap / "SKILL.md").is_file() for cap in _closure_names(catalog, selected)
                )
            ):
                report = _report(name, dest, created=False)
                report["unchanged"] = True
                return report
            raise PersonalError(
                f"skill {name!r} already exists at {skill_dir}; use "
                "`hoa personal update` to change it"
            )
        raise PersonalError(
            f"name collision: {skill_dir} already exists without a personal skill manifest"
        )
    dest.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    try:
        closure = _install_capabilities(catalog, dest, selected, created)
        blocks = _render_blocks(
            name,
            selected,
            dest=dest,
            triggers=trigger_list,
            preferences=preference_list,
        )
        skill_text = _render_skill_text(
            name=name,
            capabilities=selected,
            dest=dest,
            triggers=trigger_list,
            preferences=preference_list,
        )
        description = _render_description(name, selected, trigger_list)
        skill_dir.mkdir(parents=True, exist_ok=True)
        created.append(skill_dir)
        write_text_file(skill_dir / "SKILL.md", skill_text)
        sidecar = skill_dir / "agents" / "openai.yaml"
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(
            _render_sidecar(name, description), encoding="utf-8", newline="\n"
        )
        manifest = new_manifest(
            name=name,
            base_refs=selected,
            triggers=trigger_list,
            preferences=preference_list,
            blocks=_block_map(blocks),
        )
        findings = check_skills_root(dest)
        if findings:
            raise PersonalError("init validation failed: " + "; ".join(findings))
        save_manifest(skill_dir, manifest)
    except Exception:
        for path in reversed(created):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists():
                path.unlink()
        raise
    report = _report(name, dest, created=True)
    report["source"] = str(source_root)
    report["capabilities_closure"] = closure
    return report


def _report(name: str, dest: Path, *, created: bool) -> dict[str, Any]:
    skill_dir = dest / name
    manifest = load_manifest(skill_dir)
    inspection = inspect_root(dest)
    refs = [
        item
        for item in inspection["references"]
        if item["source"].startswith(f"{name}/")
    ]
    return {
        "ok": True,
        "name": name,
        "skill_dir": str(skill_dir),
        "created": created,
        "capabilities": manifest.get("base_refs", []),
        "blocks": manifest.get("blocks", {}),
        "references": refs,
        "findings": inspection["findings"],
    }


def update_skill(
    *,
    name: str,
    dest: Path,
    apply: bool = False,
    preview: bool = False,
    add_capabilities: Sequence[str] = (),
    remove_capabilities: Sequence[str] = (),
    adopt: bool = False,
    source: Path | None = None,
) -> dict[str, Any]:
    validate_slug(name, label="skill name")
    if apply and preview:
        raise PersonalError("pass either --preview or --apply, not both")
    dest = Path(dest)
    skill_dir = dest / name
    if not skill_dir.is_dir():
        raise PersonalError(f"{skill_dir}: personal skill directory does not exist")
    manifest = load_manifest(skill_dir)
    capabilities, _triggers, _preferences = _skill_config(manifest)
    changed_config = False
    additions = [item.strip() for value in add_capabilities for item in str(value).split(",") if item.strip()]
    removals = [item.strip() for value in remove_capabilities for item in str(value).split(",") if item.strip()]
    for item in additions:
        validate_slug(item, label="capability name")
        if item not in capabilities:
            capabilities.append(item)
            changed_config = True
    for item in removals:
        validate_slug(item, label="capability name")
        if item not in capabilities:
            raise PersonalError(f"capability {item!r} is not in base_refs")
        capabilities.remove(item)
        changed_config = True
    if not capabilities:
        raise PersonalError("base_refs must not be empty")
    created: list[Path] = []
    try:
        catalog: dict[str, CatalogSkill] | None = None
        if changed_config:
            _source, catalog = scan_catalog(source)
            missing = [cap for cap in capabilities if cap not in catalog]
            if missing:
                raise PersonalError(f"unknown capability name(s): {missing}")
            if apply:
                _install_capabilities(catalog, dest, capabilities, created)
        skill_md = skill_dir / "SKILL.md"
        old_raw = read_text_file(skill_md)
        newline = detect_newline(old_raw)
        old_text = normalize_newlines(old_raw)
        blocks = parse_blocks(old_text, skill_md)
        recorded_blocks = manifest.get("blocks", {})
        if not isinstance(recorded_blocks, dict):
            raise PersonalError(f"{manifest_path(skill_dir)}: blocks must be an object")
        updates: dict[str, tuple[str, str]] = {}
        for block_id in ("triggers", "preferences"):
            if block_id in blocks:
                block = blocks[block_id]
                if block.owner != "user":
                    raise PersonalError(
                        f"{skill_md}: block {block_id!r} must be user-owned, "
                        f"got {block.owner!r}"
                    )
                updates[block_id] = ("user", block.body)
        extra_paths: dict[str, Path] | None = None
        if catalog is not None:
            extra_paths = {
                cap: (dest / cap if (dest / cap / "SKILL.md").is_file() else catalog[cap].path)
                for cap in capabilities
            }
        capabilities_body = _render_capabilities_body(
            capabilities, dest, extra_paths=extra_paths
        )
        if "capabilities" in blocks:
            block = blocks["capabilities"]
            if block.owner != "managed":
                raise PersonalError(
                    f"{skill_md}: block 'capabilities' must be managed-owned, "
                    f"got {block.owner!r}"
                )
            actual = sha256_text(block.body)
            recorded = recorded_blocks.get("capabilities", {})
            recorded_sha = (
                recorded.get("sha256") if isinstance(recorded, dict) else None
            )
            if recorded_sha and actual != recorded_sha and not adopt:
                raise PersonalError(
                    f"{skill_md}: managed block 'capabilities' was edited since the last "
                    f"update (expected sha256 {recorded_sha}, got {actual}); pass --adopt "
                    "to overwrite it explicitly"
                )
            updates["capabilities"] = ("managed", capabilities_body)
        new_text = (
            apply_block_updates(old_text, updates, skill_md)
            if updates
            else old_text
        )
        if "capabilities" not in blocks:
            new_text = insert_block_in_section(
                new_text,
                "Conditional Capabilities",
                render_block("capabilities", "managed", capabilities_body),
                skill_md,
            )
        if all((dest / cap / "SKILL.md").is_file() for cap in capabilities):
            findings = check_skills_root(dest, overrides={skill_md: new_text})
            if findings:
                raise PersonalError("update validation failed: " + "; ".join(findings))
        relative = f"{name}/SKILL.md"
        diff_lines = list(
            __import__("difflib").unified_diff(
                old_text.splitlines(),
                new_text.splitlines(),
                fromfile=f"a/{relative}",
                tofile=f"b/{relative}",
                lineterm="",
            )
        )
        diff_text = "\n".join(diff_lines) + ("\n" if diff_lines else "")
        new_blocks = parse_blocks(new_text, skill_md)
        new_block_map = {
            block_id: {
                "owner": block.owner,
                "sha256": sha256_text(block.body),
            }
            for block_id, block in sorted(new_blocks.items())
        }
        config_unchanged = (
            not changed_config
            and list(manifest.get("base_refs", [])) == capabilities
            and new_block_map == recorded_blocks
        )
        changed = old_text != new_text or not config_unchanged
        if not changed:
            return {
                "ok": True,
                "name": name,
                "changed": False,
                "applied": False,
                "diff": "",
                "skills_dir": str(dest),
            }
        result: dict[str, Any] = {
            "ok": True,
            "name": name,
            "changed": True,
            "applied": bool(apply),
            "diff": diff_text,
            "skills_dir": str(dest),
        }
        if not apply:
            return result
        snapshot = create_snapshot(skill_dir, manifest, "update")
        updated_manifest = copy.deepcopy(manifest)
        updated_manifest["base_refs"] = capabilities
        updated_manifest["blocks"] = new_block_map
        write_text_file(skill_md, new_text, newline)
        save_manifest(skill_dir, updated_manifest)
        result["snapshot"] = snapshot
        return result
    except Exception:
        for path in reversed(created):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists():
                path.unlink()
        raise


def rollback_skill(
    *, name: str, dest: Path, snapshot_id: str | None = None
) -> dict[str, Any]:
    validate_slug(name, label="skill name")
    skill_dir = Path(dest) / name
    if not skill_dir.is_dir():
        raise PersonalError(f"{skill_dir}: personal skill directory does not exist")
    manifest = load_manifest(skill_dir)
    outcome = rollback_snapshot(skill_dir, manifest, snapshot_id)
    save_manifest(skill_dir, manifest)
    return {
        "ok": True,
        "name": name,
        "skill_dir": str(skill_dir),
        "restored": outcome["restored"],
        "snapshot_id": outcome["snapshot"]["id"],
        "reason": outcome["snapshot"].get("reason", ""),
    }


def _make_visible(skill_dir: Path) -> bool:
    skill_md = skill_dir / "SKILL.md"
    raw = read_text_file(skill_md)
    newline = detect_newline(raw)
    text = normalize_newlines(raw)
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise PersonalError(f"{skill_md}: missing YAML frontmatter opening ---")
    closing = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            closing = index
            break
    if closing is None:
        raise PersonalError(f"{skill_md}: missing YAML frontmatter closing ---")
    changed = False
    kept: list[str] = []
    for index, line in enumerate(lines):
        if 0 < index < closing and re.match(
            r"^disable-model-invocation\s*:\s*true\s*$", line.rstrip("\n")
        ):
            changed = True
            continue
        kept.append(line)
    if changed:
        write_text_file(skill_md, "".join(kept), newline)
    sidecar = skill_dir / "agents" / "openai.yaml"
    if sidecar.is_file():
        side_text = read_text_file(sidecar)
        side_newline = detect_newline(side_text)
        replaced = re.sub(
            r"(allow_implicit_invocation\s*:\s*)false",
            r"\1true",
            side_text,
        )
        if replaced != side_text:
            write_text_file(sidecar, normalize_newlines(replaced), side_newline)
            changed = True
    return changed


def discover_skills(
    *,
    dest: Path | None = None,
    source: Path | None = None,
    enable: Sequence[str] = (),
    hosts: Sequence[str] = (),
) -> dict[str, Any]:
    source_root, catalog = scan_catalog(source)
    changed_paths: list[str] = []
    enabled_closure: list[str] = []
    if enable and dest is None:
        raise PersonalError("--enable requires --dest <skills-root>")
    if dest is not None:
        dest = Path(dest)
        if enable:
            dest.mkdir(parents=True, exist_ok=True)
            for name in enable:
                validate_slug(name, label="skill name")
                if name not in catalog:
                    raise PersonalError(
                        f"unknown skill {name!r}; available: {', '.join(sorted(catalog))}"
                    )
                closure = _closure_names(catalog, [name])
                enabled_closure.extend(closure)
                for dependency in closure:
                    _copy_skill_dir(catalog[dependency].path, dest / dependency)
                    if dependency == name:
                        if _make_visible(dest / dependency):
                            changed_paths.append(dependency)
            findings = check_skills_root(dest)
            if findings:
                raise PersonalError(
                    "discover validation failed: " + "; ".join(findings)
                )
        elif not dest.is_dir():
            raise PersonalError(f"{dest}: skills root does not exist")
    if dest is not None:
        footprint_root = dest
        visible_by_host = {
            host: host_visible_names(dest, host)
            for host in (hosts or ("claude", "omp", "pi", "codex"))
        }
        destination_report: dict[str, Any] | None = {
            "path": str(dest),
            "skills": inspect_root(dest)["skills"],
            "footprint": visible_footprint(dest),
            "hosts": {
                host: {
                    "visible": visible_by_host[host],
                    "footprint": visible_footprint(dest, host=host),
                }
                for host in visible_by_host
            },
        }
    else:
        footprint_root = source_root
        visible_by_host = {
            host: host_visible_names(source_root, host)
            for host in (hosts or ("claude", "omp", "pi", "codex"))
        }
        destination_report = None
    return {
        "ok": True,
        "source": str(source_root),
        "available": [
            {
                "name": skill.name,
                "category": skill.category,
                "hidden": skill.hidden,
            }
            for skill in sorted(catalog.values(), key=lambda item: item.name)
        ],
        "enabled": list(enabled_closure) if enable else [],
        "changed": changed_paths,
        "dest": destination_report,
        "source_footprint": visible_footprint(footprint_root),
        "source_hosts": {
            host: {
                "visible": visible_by_host[host],
                "footprint": visible_footprint(footprint_root, host=host),
            }
            for host in visible_by_host
        },
    }


def route_skills(
    *, dest: Path, prompt: str, host: str = "claude"
) -> dict[str, Any]:
    dest = Path(dest)
    visible = host_visible_names(dest, host)
    matched: list[dict[str, Any]] = []
    for name in visible:
        skill_dir = dest / name
        if not manifest_path(skill_dir).is_file():
            continue
        if not prompt_matches_skill(skill_dir, prompt):
            continue
        manifest = load_manifest(skill_dir)
        load_plan: list[dict[str, Any]] = []
        physical_base = Path(os.path.realpath(skill_dir))
        for capability in manifest.get("base_refs", []):
            lexical = dest / capability / "SKILL.md"
            physical = physical_base.parent / capability / "SKILL.md"
            lexical_exists = lexical.is_file()
            physical_exists = physical.is_file()
            if lexical_exists and physical_exists:
                status = (
                    "ok"
                    if os.path.realpath(lexical) == os.path.realpath(physical)
                    else "ok-identical"
                )
            elif lexical_exists:
                status = "lexical-only"
            elif physical_exists:
                status = "physical-only"
            else:
                status = "missing"
            load_plan.append(
                {
                    "capability": capability,
                    "lexical": str(lexical),
                    "physical": str(physical),
                    "lexical_exists": lexical_exists,
                    "physical_exists": physical_exists,
                    "status": status,
                }
            )
        matched.append({"skill": name, "load_plan": load_plan})
    return {
        "ok": True,
        "host": host,
        "prompt": prompt,
        "visible": visible,
        "matched": matched,
    }
