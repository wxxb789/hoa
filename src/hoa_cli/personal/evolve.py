"""Plan and adopt paired, reviewable skill evolutions in the personal snapshot ledger."""

from __future__ import annotations

import difflib
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .compose import (
    _closure_names,
    _disjoint_target,
    _normalize_capabilities,
    _skill_config,
    _stage_packages,
    _staging_parent,
    scan_catalog,
)
from .compose_render import (
    _block_map,
    _render_blocks,
    _render_capabilities_body,
    _render_description,
    _render_sidecar,
    _render_skill_text,
    _sync_trigger_description,
)
from .evolve_markdown import _eligible_removal, _replace_block_body, edit_markdown
from .evolve_replay import paired_replay
from .graph import inspect_root
from .proposal import (
    PROTECTED_HEADING_RE,
    _is_must_hold,
    _structure,
    is_pending_proposal,
    record_digest,
    validate_proposal_record,
)
from .rules import EMPTY_PREFERENCES, composition_lines
from .skill_tree import _SkillsTree
from .skillfile import (
    PersonalError,
    _tracked_bytes,
    adapt_newlines,
    commit_skill_change,
    detect_newline,
    ensure_evolution_state,
    entry_path,
    load_manifest,
    manifest_path,
    new_manifest,
    normalize_newlines,
    parse_blocks,
    section_body,
    sha256_bytes,
    sha256_text,
    skill_writer_lock,
    snapshot_id_for,
    split_frontmatter,
    validate_slug,
)


@dataclass(frozen=True)
class Composition:
    create: bool = False
    merge: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    triggers: tuple[str, ...] = ()
    preferences: tuple[str, ...] = ()
    source: Path | None = None


def target_name(record: dict[str, Any], name: str | None) -> str:
    configured = record["target_skill"]
    if configured is not None and name is not None and configured != name:
        raise PersonalError(
            f"proposal target_skill {configured!r} does not match --name {name!r}"
        )
    if configured is None and name is None:
        raise PersonalError(
            "proposal target_skill is null; pass --name to select a user skill"
        )
    return validate_slug(configured if configured is not None else name)


def adoption_receipt(
    record: dict[str, Any], manifest: dict[str, Any], snapshot_id: str | None = None
) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
    digest = record_digest(record)
    if digest not in manifest.get("active_proposals", []):
        return None
    snapshots = {item["id"]: item for item in manifest.get("snapshots", [])}
    for index in range(len(manifest["proposal_adoptions"]) - 1, -1, -1):
        receipt = manifest["proposal_adoptions"][index]
        sid = receipt.get("snapshot_id")
        if (
            receipt.get("record_sha256") == digest
            and sid in snapshots
            and (snapshot_id is None or sid == snapshot_id)
        ):
            return index, receipt, snapshots[sid]
    return None


def _stage_capabilities(
    root: Path, name: str, requested: Sequence[str], staging: Path, source: Path | None
) -> dict[Path, Path]:
    missing = [cap for cap in requested if not (root / cap / "SKILL.md").is_file()]
    if not missing and source is None:
        return {}
    source_root, catalog = scan_catalog(source)
    _disjoint_target(root / name, source_root)
    closure = _closure_names(catalog, requested if source is not None else missing)
    if name in closure:
        raise PersonalError(
            f"name collision: capability closure includes entry {name!r}"
        )
    return _stage_packages(catalog, source_root, root, closure, staging)


def _create_entry(
    skill_dir: Path,
    staged: dict[Path, Path],
    capabilities: list[str],
    triggers: list[str],
    preferences: list[str],
) -> tuple[dict[str, Any], str]:
    name = skill_dir.name
    extras = {target.name: path for target, path in staged.items()}
    blocks = _render_blocks(
        name,
        capabilities,
        dest=skill_dir.parent,
        triggers=triggers,
        preferences=preferences,
        extra_paths=extras,
    )
    manifest = new_manifest(
        name=name,
        base_refs=capabilities,
        triggers=triggers,
        preferences=preferences,
        blocks=_block_map(blocks),
    )
    text = _render_skill_text(
        name=name, capabilities=capabilities, triggers=triggers, blocks=blocks
    )
    return manifest, text


def _merge_entry(
    skill_dir: Path,
    manifest: dict[str, Any],
    text: str,
    staged: dict[Path, Path],
    additions: list[str],
) -> tuple[dict[str, Any], str]:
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
    if _structure(block.body, protect_checks=True):
        raise PersonalError(
            f"{path}: merge cannot append to a structured capabilities block"
        )
    extras = {target.name: path for target, path in staged.items()}
    new_links = _render_capabilities_body(additions, skill_dir.parent, extras).split(
        "\n", 1
    )[1]
    updated, record = _replace_block_body(body, block, block.body + "\n" + new_links)
    if _structure(body, protect_checks=True) != _structure(
        updated, protect_checks=True
    ):
        raise PersonalError(f"{path}: merge changes headings or protected gate content")
    return dict(
        manifest,
        base_refs=[*manifest["base_refs"], *additions],
        blocks={**manifest["blocks"], "capabilities": record},
    ), text[: len(text) - len(body)] + updated


def _validate_retirement(
    skill_dir: Path, manifest: dict[str, Any], raw: bytes, expected: str
) -> None:
    path = skill_dir / "SKILL.md"
    if expected != f"sha256:{sha256_bytes(raw)}":
        raise PersonalError(
            f"{path}: retirement digest does not match the exact current SKILL.md"
        )
    active = manifest.get("active_proposals", [])
    if any(
        receipt.get("action") == "promote_to_check"
        and receipt["record_sha256"] in active
        for receipt in manifest.get("proposal_adoptions", [])
    ):
        raise PersonalError(
            f"{path}: retirement cannot deactivate a promoted routing check"
        )
    _, _, body = split_frontmatter(raw.decode("utf-8"), path)
    caps, triggers, _ = _skill_config(manifest)
    standard = _render_skill_text(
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
    for marker, _ in _structure(body, protect_checks=True):
        if PROTECTED_HEADING_RE.search(marker) and not _is_must_hold(
            marker.lstrip("# ")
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
    if blocks["capabilities"].body != _render_capabilities_body(caps, skill_dir.parent):
        raise PersonalError(
            f"{path}: retirement cannot deactivate custom capability instructions"
        )
    for key in ("triggers", "preferences"):
        value = blocks[key].body
        if key == "preferences" and value == f"- {EMPTY_PREFERENCES}":
            continue
        _eligible_removal(value, key, path)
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


def _file_diff(path: str, old: bytes | None, new: bytes | None) -> str:
    before, after = old or b"", new or b""
    old_path, new_path = (
        ("/dev/null" if old is None else f"a/{path}"),
        ("/dev/null" if new is None else f"b/{path}"),
    )

    def lf_lines(data: bytes) -> list[str]:
        parts = data.decode("utf-8").split("\n")
        tail = parts.pop()
        lines = [part + "\n" for part in parts]
        if tail:
            lines.append(tail)
        return lines

    binary = f"Binary files {old_path} and {new_path} differ\n"
    if b"\0" in before or b"\0" in after:
        return binary
    try:
        old_lines, new_lines = lf_lines(before), lf_lines(after)
    except UnicodeDecodeError:
        return binary
    pieces = difflib.unified_diff(
        old_lines, new_lines, fromfile=old_path, tofile=new_path
    )
    return (
        "".join(
            piece
            if piece.endswith("\n")
            else piece + "\n\\ No newline at end of file\n"
            for piece in pieces
        )
        or f"--- {old_path}\n+++ {new_path}\n"
    )


def _preview_files(
    name: str,
    current: dict[str, bytes | None],
    candidate: dict[str, bytes | None],
    staged: dict[Path, Path],
) -> tuple[str, list[dict[str, Any]]]:
    changes = {}
    for relative, data in candidate.items():
        if current[relative] != data:
            changes[f"{name}/{relative}"] = (current[relative], data)
    for target, payload in staged.items():
        for path in payload.rglob("*"):
            if path.is_file():
                changes[f"{target.name}/{path.relative_to(payload).as_posix()}"] = (
                    None,
                    path,
                )
    diff = []
    summary = []
    for path, (old, new) in sorted(changes.items()):
        if isinstance(new, Path):
            new = new.read_bytes()
        diff.append(_file_diff(path, old, new))
        summary.append(
            {
                "path": path,
                "before_sha256": None if old is None else sha256_bytes(old),
                "after_sha256": None if new is None else sha256_bytes(new),
            }
        )
    return "".join(diff), summary


def _record_adoption(
    manifest: dict[str, Any], updated: dict[str, Any], receipt: dict[str, Any]
) -> dict[str, Any]:
    proposal_id = receipt["proposal_id"]
    recurrence = manifest.get("recurrence", {})
    previous = recurrence.get(proposal_id, {})
    rolled_up = dict(previous, count=previous.get("count", 0) + 1)
    for key, value in (
        ("target_skills", receipt["target_skill"]),
        ("target_sections", receipt["target_section"]),
        ("data_origins", receipt["data_origin"]),
    ):
        rolled_up[key] = list(dict.fromkeys([*previous.get(key, []), value]))
    return dict(
        updated,
        active_proposals=[
            *manifest.get("active_proposals", []),
            receipt["record_sha256"],
        ],
        proposal_adoptions=[*manifest.get("proposal_adoptions", []), receipt],
        recurrence={**recurrence, proposal_id: rolled_up},
        rollbacks=manifest.get("rollbacks", []),
    )


def evolve_proposal(
    record: dict[str, Any],
    *,
    dest: Path,
    name: str | None,
    composition: Composition,
    baseline: dict[str, Any] | None,
    apply: bool,
) -> dict[str, Any]:
    record = validate_proposal_record(record)
    if is_pending_proposal(record):
        raise PersonalError("pending_suggestions are advisory and cannot be adopted")
    if record["target_section"].casefold() == "conditional capabilities":
        raise PersonalError("use --merge to change Conditional Capabilities")
    root = dest.absolute()
    name = target_name(record, name)
    triggers = composition_lines(composition.triggers, "Triggers", "--trigger")
    preferences = composition_lines(
        composition.preferences, "Preferences", "--preference"
    )
    with skill_writer_lock(root, create=composition.create) if apply else nullcontext():
        return _evolve_proposal(
            record, root, name, composition, baseline, apply, triggers, preferences
        )


def _evolve_proposal(
    record: dict[str, Any],
    root: Path,
    name: str,
    composition: Composition,
    baseline: dict[str, Any] | None,
    apply: bool,
    triggers: list[str],
    preferences: list[str],
) -> dict[str, Any]:
    skill_dir = entry_path(root, name)
    path = skill_dir / "SKILL.md"
    action = record.get("action")
    retiring = action == "retire"
    lifecycle = (
        "retire"
        if retiring
        else "create"
        if composition.create
        else "merge"
        if composition.merge
        else "improve"
    )
    if retiring and (composition.create or composition.merge):
        raise PersonalError("retirement cannot be combined with creation or merge")
    if apply and baseline is None:
        raise PersonalError(
            "--baseline-profile and --signal are required to apply an evolution"
        )
    if baseline is not None:
        if baseline["data_origin"] != record["data_origin"]:
            raise PersonalError("proposal and baseline profile data_origin must match")
        if "signal_id" in record and (record["signal_kind"], record["signal_id"]) != (
            baseline["signal_kind"],
            baseline["signal"],
        ):
            raise PersonalError(
                "proposal and baseline must select the same signal kind and ID"
            )
        proposed_refs = {
            (item["source"], item["ref"]) for item in record["evidence_refs"]
        }
        if all(
            (item["source"], item["ref"]) not in proposed_refs
            for item in baseline["evidence_refs"]
        ):
            raise PersonalError(
                "proposal evidence_refs do not identify the selected baseline signal"
            )
    if skill_dir.exists() and not skill_dir.is_dir():
        raise PersonalError(f"{skill_dir}: expected a skill directory")
    original = _tracked_bytes(skill_dir, allow_inactive=True)
    initial = load_manifest(skill_dir) if skill_dir.exists() else None
    if initial is not None:
        adopted = adoption_receipt(record, initial)
        if adopted is not None:
            _, receipt, snapshot = adopted
            if "baseline" not in receipt or lifecycle != receipt["lifecycle"]:
                raise PersonalError(
                    "record is already active under a different adoption; roll it back first"
                )
            selected = (
                _normalize_capabilities(composition.capabilities)
                if composition.create
                else list(composition.merge)
            )
            if selected != receipt["capabilities"]:
                raise PersonalError(
                    "record is already active with different composition inputs"
                )
            if baseline is not None and any(
                value != receipt["baseline"].get(key)
                for key, value in baseline.items()
                if key != "source"
            ):
                raise PersonalError(
                    "record is already active with a different recurrence baseline"
                )
            ensure_evolution_state(skill_dir, initial, snapshot)
            return {
                "ok": True,
                "proposal_id": record["proposal_id"],
                "target_skill": name,
                "target_section": record["target_section"],
                "action": action,
                "lifecycle": lifecycle,
                "already_adopted": True,
                "changed": False,
                "applied": False,
                "diff": "",
                "files": [],
                "replay": receipt["replay"],
                "baseline": receipt["baseline"],
                "snapshot": snapshot,
                "adoption": receipt,
                "routing_check": receipt.get("routing_check"),
            }
    if composition.create:
        if skill_dir.exists() and (
            initial is None
            or any(original.values())
            or initial.get("snapshots")
            or not initial.get("rollbacks")
        ):
            raise PersonalError(
                f"{skill_dir}: create cannot overwrite an existing skill or directory"
            )
        selected = _normalize_capabilities(composition.capabilities)
    else:
        if initial is None or original["SKILL.md"] is None:
            raise PersonalError(
                f"{path}: no active composed skill to evolve; use --create for a new skill"
            )
        selected = list(composition.merge)
        if set(selected).intersection(initial["base_refs"]):
            raise PersonalError(
                "--merge requires capabilities not already referenced by the target skill"
            )
    if name in selected:
        raise PersonalError(f"name collision: {name!r} is the entry skill")

    before = (
        inspect_root(root)
        if root.exists()
        else {"skills": [], "references": [], "findings": []}
    )
    if before["findings"]:
        raise PersonalError(
            "baseline composition checks failed: " + "; ".join(before["findings"])
        )
    temp_parent = _staging_parent(root) if apply else None
    with TemporaryDirectory(prefix=".hoa-evolve-", dir=temp_parent) as temporary:
        staging = Path(temporary)
        staged = (
            _stage_capabilities(root, name, selected, staging, composition.source)
            if selected
            else {}
        )
        candidate = dict(original)
        if composition.create:
            updated, text = _create_entry(
                skill_dir, staged, selected, triggers, preferences
            )
            manifest = initial if initial is not None else updated
            newline = "\n"
        else:
            assert initial is not None and original["SKILL.md"] is not None
            manifest = updated = initial
            raw = original["SKILL.md"].decode("utf-8")
            newline = detect_newline(raw)
            text = normalize_newlines(raw)
            if not retiring and adapt_newlines(text, newline) != raw:
                raise PersonalError(
                    f"{path}: mixed or unsupported line endings cannot be edited exactly"
                )
            if composition.merge:
                updated, text = _merge_entry(skill_dir, updated, text, staged, selected)

        if retiring:
            _validate_retirement(
                skill_dir, manifest, original["SKILL.md"], record["proposed_markdown"]
            )
            candidate["SKILL.md"] = None
            placement = {"mode": "retire"}
        else:
            edited, blocks, placement = edit_markdown(record, text, path, updated)
            updated = dict(updated, blocks={**updated["blocks"], **blocks})
            if record["target_section"] == "Triggers" and edited != text:
                edited, updated["triggers"] = _sync_trigger_description(
                    edited, path, updated["base_refs"]
                )
            candidate["SKILL.md"] = adapt_newlines(edited, newline).encode("utf-8")
            if composition.create:
                description = _render_description(name, selected, updated["triggers"])
                candidate["agents/openai.yaml"] = _render_sidecar(
                    name, description
                ).encode("utf-8")

        projected = dict(staged)
        if composition.create and not skill_dir.exists():
            scratch = staging / name
            scratch.mkdir()
            (scratch / "SKILL.md").write_bytes(candidate["SKILL.md"])
            projected[skill_dir] = scratch
        restored = {skill_dir / relative: data for relative, data in candidate.items()}
        tree = _SkillsTree(root, staged=projected, restored=restored)
        # The projected creation is personal for HOA routing even before its real manifest exists.
        if skill_dir in projected:
            manifest_path(projected[skill_dir]).touch()
        check = (
            {
                "label": record["proposed_markdown"],
                "positive_examples": record["positive_examples"],
                "hard_negatives": record["hard_negatives"],
            }
            if action == "promote_to_check"
            else None
        )
        receipt = {
            key: record[key]
            for key in (
                "proposal_id",
                "title",
                "target_section",
                "data_origin",
                "evidence_refs",
                "weakens_gate",
            )
        }
        receipt.update(
            placement,
            action=action,
            lifecycle=lifecycle,
            target_skill=name,
            record_sha256=record_digest(record),
            baseline=baseline,
            snapshot_id=snapshot_id_for(manifest.get("next_snapshot", 1), skill_dir),
            capabilities=selected,
        )
        if check is not None:
            receipt["routing_check"] = check
        updated = _record_adoption(manifest, updated, receipt)
        after = inspect_root(
            root,
            staged=projected,
            restored=restored,
            manifest_overrides={skill_dir: updated},
        )
        if after["findings"]:
            raise PersonalError(
                "candidate composition checks failed: " + "; ".join(after["findings"])
            )
        if retiring:
            expected = {skill["path"] for skill in before["skills"]} - {name}
            if expected != {skill["path"] for skill in after["skills"]}:
                raise PersonalError(
                    "retirement would change discovery of another skill or alias"
                )
        receipt["replay"] = replay = paired_replay(
            record, name, _SkillsTree(root), tree
        )
        diff, files = _preview_files(name, original, candidate, staged)
        if not files and check is None:
            raise PersonalError("evolution has no change to adopt")
        result = {
            "ok": True,
            "proposal_id": record["proposal_id"],
            "target_skill": name,
            "target_section": record["target_section"],
            "action": action,
            "lifecycle": lifecycle,
            "diff": diff,
            "files": files,
            "routing_check": check,
            "replay": replay,
            "baseline": baseline,
            "changed": True,
            "applied": apply,
            "already_adopted": False,
            "snapshot": None,
        }
        if apply:
            result["snapshot"] = commit_skill_change(
                skill_dir,
                manifest,
                updated,
                f"evolve:{record['proposal_id']}",
                staged=staged,
                evolution_files=candidate,
                expected_files=original,
            )
            result["adoption"] = receipt
        return result
