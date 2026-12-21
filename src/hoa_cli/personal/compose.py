"""Personal entry-skill composition, discovery, updates, and rollback."""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
import shutil
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import yaml

from .graph import (
    HIDDEN_KEY,
    HOSTS,
    REFERENCE_RE,
    VISIBLE_DESCRIPTION_MAX,
    check_skills_root,
    discover_skill_dirs,
    extract_trigger_terms,
    host_skill_dirs,
    host_model_visible,
    host_visible_names,
    inspect_root,
    prompt_matches_terms,
    skill_path_status,
    trigger_terms,
    visible_footprint,
)
from .skillfile import (
    DEFAULT_CAPABILITIES,
    MANIFEST_NAME,
    SNAPSHOT_DIR,
    PersonalError,
    adapt_newlines,
    apply_block_updates,
    commit_skill_change,
    detect_newline,
    entry_path,
    insert_block_in_section,
    load_manifest,
    manifest_path,
    new_manifest,
    normalize_newlines,
    package_digest,
    parse_blocks,
    protected_path,
    read_openai_policy,
    read_text_file,
    render_block,
    rollback_snapshot,
    save_manifest,
    section_body,
    sha256_text,
    split_frontmatter,
    validate_slug,
    write_text_file,
)

SKIP_COPY = (SNAPSHOT_DIR, MANIFEST_NAME)
EXPLICIT_ONLY = frozenset({
    "hoa-mine", "hoa-retro", "hoa-reckon", "hoa-skill-audit",
    "rubric-judge", "rubric-tune", "spin-breaker",
})
CONDITION_RE = re.compile(r"^- When the request matches (.+): Read \.\./([a-z0-9-]+)/SKILL\.md\b", re.M)


@dataclass(frozen=True)
class CatalogSkill:
    name: str
    path: Path
    category: str
    hidden: bool
    description: str


def _source_packages(source: Path | None) -> tuple[Path, list[Path]]:
    configured = os.environ.get("HOA_PERSONAL_SOURCE")
    explicit = Path(source) if source is not None else None
    if explicit is None and configured:
        explicit = Path(configured)
    module = Path(__file__).resolve()
    candidates = [explicit] if explicit is not None else [
        Path.cwd() / "skills", module.parents[3] / "skills",
        module.parents[1] / "data" / "personal-skills",
    ]
    for candidate in candidates:
        if (candidate / "skills").is_dir():
            candidate /= "skills"
        if candidate.is_dir():
            root = candidate.resolve()
            packages = discover_skill_dirs(root)
            if packages and (
                explicit is not None or set(DEFAULT_CAPABILITIES) <= {path.name for path in packages}
            ):
                return root, packages
    if explicit is not None:
        raise PersonalError(f"{explicit}: invalid skills source (no skill packages found)")
    raise PersonalError(
        "cannot locate a HOA skills source; pass --source <skills-root> or set "
        "HOA_PERSONAL_SOURCE"
    )


def scan_catalog(source: Path | None = None) -> tuple[Path, dict[str, CatalogSkill]]:
    root, packages = _source_packages(source)
    by_name: dict[str, CatalogSkill] = {}
    seen_paths: dict[str, Path] = {}
    for directory in packages:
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
        validate_slug(name, label="catalog skill name")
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
    def ignore(directory: str, names: list[str]) -> set[str]:
        skipped = set(names).intersection(SKIP_COPY)
        for name in names:
            if name not in skipped:
                path = Path(directory) / name
                if path.is_symlink() or path.is_junction():
                    raise PersonalError(f"{path}: cannot copy a linked skill file or directory")
        return skipped

    shutil.copytree(source, destination, ignore=ignore)


def _disjoint_target(target: Path, *sources: Path) -> None:
    physical = target.resolve()
    for source in sources:
        if physical.is_relative_to(source) or source.is_relative_to(physical):
            raise PersonalError(f"{target}: destination overlaps upstream source {source}")


def _stage_packages(
    catalog: dict[str, CatalogSkill],
    source_root: Path,
    dest: Path,
    names: Sequence[str],
    staging: Path,
    *,
    enable: set[str] | frozenset[str] = frozenset(),
) -> dict[Path, Path]:
    staged: dict[Path, Path] = {}
    for name in names:
        target = protected_path(dest, name)
        source = catalog[name]
        _disjoint_target(target, source_root, source.path)
        visible_files = _visible_files(source.path) if name in enable else {}
        payload = staging / name
        if target.exists():
            digest = package_digest(target)
            if digest == package_digest(source.path, ignored=SKIP_COPY):
                if not visible_files:
                    continue
            elif name not in EXPLICIT_ONLY and digest == package_digest(
                source.path, ignored=SKIP_COPY,
                replacements=visible_files or _visible_files(source.path),
            ):
                continue
            else:
                raise PersonalError(f"name collision: {target} already exists and differs from source {source.path}")
        _copy_skill_dir(source.path, payload)
        for relative, data in visible_files.items():
            (payload / relative).write_bytes(data)
        staged[target] = payload
    return staged


def _staging_parent(dest: Path) -> Path:
    parent = dest
    while not parent.exists():
        parent = parent.parent
    return parent


def _promote_packages(dest: Path, staged: dict[Path, Path], staging: Path) -> None:
    if not staged:
        return
    backup = staging / ".previous"
    backup.mkdir()
    created_parents: list[Path] = []
    moved: list[Path] = []
    published: list[Path] = []
    parent = dest
    while not parent.exists():
        created_parents.append(parent)
        parent = parent.parent
    try:
        for directory in reversed(created_parents):
            directory.mkdir()
        for target, payload in staged.items():
            if target.exists():
                target.rename(backup / target.name)
                moved.append(target)
            payload.rename(target)
            published.append(target)
    except Exception:
        for target in reversed(published):
            target.rename(staged[target])
        for target in reversed(moved):
            (backup / target.name).rename(target)
        for directory in created_parents:
            if directory.is_dir():
                directory.rmdir()
        raise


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
        trigger_text = trigger_text[:limit - 3].rstrip() + "..."
    return prefix + trigger_text + suffix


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
    for name in capabilities:
        validate_slug(name, label="capability name")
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
    dest = Path(dest).absolute()
    skill_dir = entry_path(dest, name)
    selected = _normalize_capabilities(capabilities)
    source_root, catalog = scan_catalog(source)
    closure = _closure_names(catalog, selected)
    if name in closure:
        raise PersonalError(
            f"name collision: skill name {name!r} collides with capability {name!r}"
        )
    _disjoint_target(skill_dir, source_root)
    trigger_list = [item.strip() for item in triggers if item.strip()]
    preference_list = [item.strip() for item in preferences if item.strip()]
    if skill_dir.exists():
        if manifest_path(skill_dir).is_file():
            existing = load_manifest(skill_dir)
            existing_caps, existing_triggers, existing_preferences = _skill_config(existing)
            rendered = _render_skill_text(
                name=name,
                capabilities=selected,
                triggers=trigger_list,
                blocks=_render_blocks(
                    name, selected, dest=dest, triggers=trigger_list,
                    preferences=preference_list, extra_paths={},
                ),
            )
            if (
                existing_caps == selected
                and existing_triggers == trigger_list
                and existing_preferences == preference_list
                and normalize_newlines(read_text_file(skill_dir / "SKILL.md"))
                == rendered
                and all(
                    (dest / cap / "SKILL.md").is_file() for cap in closure
                )
            ):
                report = _report(name, dest, created=False)
                if report["findings"]:
                    raise PersonalError("init validation failed: " + "; ".join(report["findings"]))
                report["unchanged"] = True
                return report
            raise PersonalError(
                f"skill {name!r} already exists at {skill_dir}; use "
                "`hoa personal update` to change it"
            )
        raise PersonalError(
            f"name collision: {skill_dir} already exists without a personal skill manifest"
        )
    with tempfile.TemporaryDirectory(prefix=".hoa-init-", dir=_staging_parent(dest)) as temporary:
        staging = Path(temporary)
        staged = _stage_packages(catalog, source_root, dest, closure, staging)
        blocks = _render_blocks(
            name,
            selected,
            dest=dest,
            triggers=trigger_list,
            preferences=preference_list,
            extra_paths={target.name: path for target, path in staged.items()},
        )
        skill_text = _render_skill_text(
            name=name,
            capabilities=selected,
            triggers=trigger_list,
            blocks=blocks,
        )
        description = _render_description(name, selected, trigger_list)
        payload = staging / name
        write_text_file(payload / "SKILL.md", skill_text)
        write_text_file(payload / "agents" / "openai.yaml", _render_sidecar(name, description))
        manifest = new_manifest(
            name=name,
            base_refs=selected,
            triggers=trigger_list,
            preferences=preference_list,
            blocks=_block_map(blocks),
        )
        staged[skill_dir] = payload
        findings = check_skills_root(dest, staged=staged, personal={name})
        if findings:
            raise PersonalError("init validation failed: " + "; ".join(findings))
        save_manifest(payload, manifest)
        _promote_packages(dest, staged, staging)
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
    if apply and preview:
        raise PersonalError("pass either --preview or --apply, not both")
    dest = Path(dest).absolute()
    skill_dir = entry_path(dest, name)
    if not skill_dir.is_dir():
        raise PersonalError(f"{skill_dir}: personal skill directory does not exist")
    manifest = load_manifest(skill_dir)
    capabilities, triggers, _preferences = _skill_config(manifest)
    previous_capabilities = capabilities.copy()
    additions = [item.strip() for value in add_capabilities for item in str(value).split(",") if item.strip()]
    removals = [item.strip() for value in remove_capabilities for item in str(value).split(",") if item.strip()]
    for item in additions:
        validate_slug(item, label="capability name")
        if item not in capabilities:
            capabilities.append(item)
    for item in removals:
        validate_slug(item, label="capability name")
        if item not in capabilities:
            raise PersonalError(f"capability {item!r} is not in base_refs")
        capabilities.remove(item)
    if not capabilities:
        raise PersonalError("base_refs must not be empty")
    changed_config = previous_capabilities != capabilities
    added = [cap for cap in capabilities if cap not in previous_capabilities]
    if name in capabilities:
        raise PersonalError(f"name collision: capability {name!r} is the entry skill")
    if source is not None or added:
        source_root, catalog = scan_catalog(source)
        closure = _closure_names(catalog, added)
        if name in closure:
            raise PersonalError(f"name collision: capability closure includes entry {name!r}")
    else:
        closure = []
    stage_context = (
        tempfile.TemporaryDirectory(prefix=".hoa-update-", dir=dest if apply else None)
        if closure else nullcontext()
    )
    with stage_context as temporary:
        staged = (
            _stage_packages(catalog, source_root, dest, closure, Path(temporary))
            if temporary is not None else {}
        )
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
        extra_paths = {target.name: path for target, path in staged.items()}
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
        if changed_config:
            data, _, body = split_frontmatter(new_text, skill_md)
            trigger_block = blocks.get("triggers")
            if trigger_block is not None:
                triggers = trigger_block.body.splitlines()
            data["description"] = _render_description(
                name, capabilities, [line.removeprefix("- ") for line in triggers]
            )
            summary = _render_summary(name, capabilities)
            data["metadata"]["summary"] = summary
            data["metadata"]["summary_zh"] = summary
            new_text = f"---\n{yaml.safe_dump(data, sort_keys=False, allow_unicode=True)}---\n{body}"
        findings = check_skills_root(dest, overrides={skill_md: new_text}, staged=staged)
        if findings:
            raise PersonalError("update validation failed: " + "; ".join(findings))
        relative = f"{name}/SKILL.md"
        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(),
                new_text.splitlines(),
                fromfile=f"a/{relative}",
                tofile=f"b/{relative}",
                lineterm="",
            )
        )
        diff_text = "\n".join(diff_lines) + ("\n" if diff_lines else "")
        new_blocks = parse_blocks(new_text, skill_md)
        new_block_map = recorded_blocks | {
            block_id: {
                "owner": block.owner,
                "sha256": sha256_text(block.body),
            }
            for block_id, block in new_blocks.items()
            if block_id in updates or block_id == "capabilities"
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
        updated_manifest = copy.deepcopy(manifest)
        updated_manifest["base_refs"] = capabilities
        updated_manifest["blocks"] = new_block_map
        result["snapshot"] = commit_skill_change(
            skill_dir, manifest, updated_manifest, "update", skill_text=new_text,
            newline=newline, staged=staged,
        )
        return result


def rollback_skill(
    *, name: str, dest: Path, snapshot_id: str | None = None
) -> dict[str, Any]:
    skill_dir = entry_path(Path(dest), name)
    if not skill_dir.is_dir():
        raise PersonalError(f"{skill_dir}: personal skill directory does not exist")
    manifest = load_manifest(skill_dir)
    outcome = rollback_snapshot(skill_dir, manifest, snapshot_id)
    return {
        "ok": True,
        "name": name,
        "skill_dir": str(skill_dir),
        "restored": outcome["restored"],
        "removed_siblings": outcome["removed_siblings"],
        "snapshot_id": outcome["snapshot"]["id"],
        "reason": outcome["snapshot"].get("reason", ""),
    }


def _visible_files(skill_dir: Path) -> dict[str, bytes]:
    skill_md = skill_dir / "SKILL.md"
    raw = read_text_file(skill_md)
    newline = detect_newline(raw)
    data, _, body = split_frontmatter(raw, skill_md)
    metadata = data.get("metadata")
    opencode_hidden = isinstance(metadata, dict) and metadata.get("opencode/autoinvoke") is False
    files = {}
    if data.get(HIDDEN_KEY) is True or opencode_hidden:
        if data.get(HIDDEN_KEY) is True:
            del data[HIDDEN_KEY]
        if opencode_hidden:
            del metadata["opencode/autoinvoke"]
        yaml_text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        files["SKILL.md"] = adapt_newlines(f"---\n{yaml_text}---\n{body}", newline).encode("utf-8")
    sidecar = skill_dir / "agents" / "openai.yaml"
    if sidecar.is_file():
        side_text = read_text_file(sidecar)
        side_newline = detect_newline(side_text)
        try:
            side_data = yaml.safe_load(side_text)
        except yaml.YAMLError as error:
            raise PersonalError(f"{sidecar}: invalid YAML ({error})") from error
        policy = side_data.get("policy") if isinstance(side_data, dict) else None
        if isinstance(policy, dict) and policy.get("allow_implicit_invocation") is False:
            policy["allow_implicit_invocation"] = True
            side_yaml = yaml.safe_dump(side_data, sort_keys=False, allow_unicode=True)
            files["agents/openai.yaml"] = adapt_newlines(side_yaml, side_newline).encode("utf-8")
    return files


def discover_skills(
    *,
    dest: Path | None = None,
    source: Path | None = None,
    enable: Sequence[str] = (),
    hosts: Sequence[str] = (),
) -> dict[str, Any]:
    source_root, catalog = scan_catalog(source)
    host_names = hosts or HOSTS
    for host in host_names:
        if host not in HOSTS:
            raise PersonalError(f"unknown host {host!r}; expected one of {', '.join(HOSTS)}")
    if enable and dest is None:
        raise PersonalError("--enable requires --dest <skills-root>")

    for skill in catalog.values():
        sidecar = skill.path / "agents" / "openai.yaml"
        try:
            _policy, policy_error = read_openai_policy(sidecar)
        except (OSError, UnicodeError) as error:
            raise PersonalError(f"{sidecar}: cannot read UTF-8 text ({error})") from error
        if policy_error is not None:
            raise PersonalError(f"source catalog is invalid: {policy_error}")

    def footprints(root: Path, *, catalog_layout: bool) -> dict[str, Any]:
        return {
            host: {
                "visible": host_visible_names(root, host, catalog=catalog_layout),
                "footprint": visible_footprint(root, host=host, catalog=catalog_layout),
            }
            for host in host_names
        }

    source_footprint = visible_footprint(source_root)
    source_hosts = footprints(source_root, catalog_layout=True)
    changed_paths: list[str] = []
    enabled_closure: list[str] = []
    if dest is not None:
        dest = Path(dest).absolute()
        if enable:
            _disjoint_target(dest, source_root, *(skill.path for skill in catalog.values()))
            for name in enable:
                validate_slug(name, label="skill name")
                if name in EXPLICIT_ONLY:
                    raise PersonalError(f"{name}: reserved explicit-only workflow cannot be enabled")
                if name not in catalog:
                    raise PersonalError(
                        f"unknown skill {name!r}; available: {', '.join(sorted(catalog))}"
                    )
                length = len(catalog[name].description)
                if length > VISIBLE_DESCRIPTION_MAX:
                    raise PersonalError(
                        f"{catalog[name].path / 'SKILL.md'}: description is {length} characters; "
                        f"cap for a model-visible skill is {VISIBLE_DESCRIPTION_MAX}"
                    )
            enabled_closure = _closure_names(catalog, enable)
            with tempfile.TemporaryDirectory(prefix=".hoa-discover-", dir=_staging_parent(dest)) as temporary:
                staging = Path(temporary)
                staged = _stage_packages(
                    catalog, source_root, dest, enabled_closure, staging, enable=set(enable)
                )
                findings = check_skills_root(dest, staged=staged)
                if findings:
                    raise PersonalError("discover validation failed: " + "; ".join(findings))
                _promote_packages(dest, staged, staging)
                changed_paths = list(dict.fromkeys(
                    name for name in enable if dest / name in staged
                ))
        elif not dest.is_dir():
            raise PersonalError(f"{dest}: skills root does not exist")

    destination_report = (
        {
            "path": str(dest),
            "skills": inspect_root(dest)["skills"],
            "footprint": visible_footprint(dest),
            "hosts": footprints(dest, catalog_layout=False),
        }
        if dest is not None else None
    )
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
        "source_footprint": source_footprint,
        "source_hosts": source_hosts,
    }


def route_skills(
    *, dest: Path, prompt: str, host: str = "claude"
) -> dict[str, Any]:
    dest = Path(dest)
    visible: list[str] = []
    matched: list[dict[str, Any]] = []
    for skill_dir in host_skill_dirs(dest, host, catalog=False):
        skill_md = skill_dir / "SKILL.md"
        text = normalize_newlines(read_text_file(skill_md))
        try:
            frontmatter, _, body = split_frontmatter(text, skill_md)
        except PersonalError:
            continue
        if not host_model_visible(skill_dir, host, frontmatter=frontmatter):
            continue
        declared = frontmatter.get("name")
        name = declared if isinstance(declared, str) else skill_dir.name
        visible.append(name)
        if not manifest_path(skill_dir).is_file():
            continue
        if not prompt_matches_terms(prompt, extract_trigger_terms(text)):
            continue
        load_plan: list[dict[str, Any]] = []
        physical_base = skill_dir.resolve()
        for condition, capability in CONDITION_RE.findall(section_body(body, "Conditional Capabilities") or ""):
            if not prompt_matches_terms(prompt, trigger_terms(condition)):
                continue
            lexical = skill_dir.parent / capability / "SKILL.md"
            physical = physical_base.parent / capability / "SKILL.md"
            lexical_exists, physical_exists, status = skill_path_status(lexical, physical)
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
        "visible": sorted(visible),
        "matched": sorted(matched, key=lambda item: item["skill"]),
    }
