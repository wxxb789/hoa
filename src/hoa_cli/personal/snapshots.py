"""Plan and validate the Personal before-image ledger and rollbacks."""

from __future__ import annotations

import copy
import json
import stat
from collections.abc import Callable
from dataclasses import dataclass
from os.path import abspath
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .graph import REFERENCE_RE, _clean_token, check_skills_root, inspect_root
from .skillfile import (
    MANIFEST_NAME,
    SNAPSHOT_DIR,
    TRACKED_FILES,
    PersonalError,
    UnexpectedPycacheEntry,
    entry_path,
    is_sha256,
    is_snapshot_path,
    load_manifest,
    manifest_path,
    package_digest,
    protected_path,
    read_text_file,
    sha256_bytes,
    validate_manifest_blocks,
    validate_slug,
    verify_manifest,
)

if TYPE_CHECKING:
    from .mutation import PersonalWrite


def verify_sibling_digest(directory: Path, expected: str) -> None:
    matched = False
    pycache_error: PersonalError | None = None
    try:
        matched = package_digest(directory, ignore_pycache=True) == expected
    except UnexpectedPycacheEntry as err:
        pycache_error = err
    if not matched and package_digest(directory) != expected:
        if pycache_error is not None:
            raise pycache_error
        raise PersonalError(
            f"{directory}: snapshot sibling digest mismatch or invalid record"
        )


def read_tracked_files(
    skill_dir: Path, *, allow_inactive: bool = False
) -> dict[str, bytes | None]:
    result: dict[str, bytes | None] = {}
    for relative in TRACKED_FILES:
        source = skill_dir / relative
        try:
            st = source.stat()
        except FileNotFoundError:
            if relative == "SKILL.md" and not allow_inactive:
                raise PersonalError(f"{source}: expected a regular file") from None
            result[relative] = None
            continue
        if not stat.S_ISREG(st.st_mode):
            raise PersonalError(f"{source}: expected a regular file")
        try:
            result[relative] = source.read_bytes()
        except FileNotFoundError:
            if relative == "SKILL.md" and not allow_inactive:
                raise PersonalError(f"{source}: expected a regular file") from None
            result[relative] = None
        except (IsADirectoryError, NotADirectoryError) as err:
            raise PersonalError(f"{source}: expected a regular file") from err
    return result


SNAPSHOT_STATE_KEYS = (
    "base_refs",
    "triggers",
    "preferences",
    "blocks",
    "active_proposals",
)


def _snapshot_state_copy(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(manifest[key])
        for key in SNAPSHOT_STATE_KEYS
        if key in manifest
    }


def _file_digests(files: dict[str, bytes | None]) -> dict[str, str | None]:
    return {
        relative: None if data is None else sha256_bytes(data)
        for relative, data in files.items()
    }


def _is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _base_refs(value: object, source: str) -> list[str]:
    if not isinstance(value, list) or not value or not _is_string_list(value):
        raise PersonalError(f"{source}: expected a non-empty array of capability slugs")
    for name in value:
        validate_slug(name, label=f"{source} item")
    if len(set(value)) != len(value):
        raise PersonalError(f"{source}: duplicate capability slugs")
    return value


def _snapshot_state(entry: dict[str, Any], source: Path) -> dict[str, Any]:
    state = entry.get("state")
    if not isinstance(state, dict) or not set(SNAPSHOT_STATE_KEYS[:-1]) <= state.keys():
        raise PersonalError(f"{source}: invalid snapshot state")
    _base_refs(state["base_refs"], f"{source}: snapshot state.base_refs")
    for key in ("triggers", "preferences"):
        if not _is_string_list(state[key]):
            raise PersonalError(
                f"{source}: snapshot state.{key} must be an array of strings"
            )
    validate_manifest_blocks(state["blocks"], f"{source}: snapshot state.blocks")
    active = state.get("active_proposals", [])
    if not isinstance(active, list) or not all(is_sha256(digest) for digest in active):
        raise PersonalError(
            f"{source}: snapshot state.active_proposals must be an array of SHA-256 digests"
        )
    return state


def _validate_restored_manifest(manifest: dict[str, Any], source: Path) -> None:
    # The schema/name were checked on load and are not changed by the snapshot.
    sequence = manifest.get("next_snapshot")
    if type(sequence) is not int or sequence < 1:
        raise PersonalError(f"{source}: invalid next_snapshot {sequence!r}")
    for key in ("proposal_adoptions", "rollbacks"):
        if not isinstance(manifest.get(key), list):
            raise PersonalError(f"{source}: {key} must be an array")
    for index, adoption in enumerate(manifest["proposal_adoptions"]):
        where = f"{source}: proposal_adoptions[{index}]"
        if not isinstance(adoption, dict):
            raise PersonalError(f"{where} must be an object")
        for key in (
            "proposal_id",
            "title",
            "target_skill",
            "target_section",
            "data_origin",
        ):
            if not isinstance(adoption.get(key), str) or not adoption[key].strip():
                raise PersonalError(f"{where}.{key} must be a non-empty string")
        if (
            not is_sha256(adoption.get("record_sha256"))
            or adoption.get("weakens_gate") is not False
        ):
            raise PersonalError(f"{where}: invalid record_sha256 or weakens_gate")
        evidence = adoption.get("evidence_refs")
        if (
            not isinstance(evidence, list)
            or not evidence
            or not all(
                isinstance(ref, dict)
                and all(
                    isinstance(ref.get(key), str) and ref[key].strip()
                    for key in ("source", "ref", "summary")
                )
                for ref in evidence
            )
        ):
            raise PersonalError(
                f"{where}.evidence_refs must contain source, ref, and summary strings"
            )
    for index, rollback in enumerate(manifest["rollbacks"]):
        where = f"{source}: rollbacks[{index}]"
        if not isinstance(rollback, dict) or not isinstance(
            rollback.get("reason"), str
        ):
            raise PersonalError(f"{where}: invalid rollback record")
        validate_slug(rollback.get("snapshot_id"), label=f"{where}.snapshot_id")
    recurrence = manifest.get("recurrence")
    if not isinstance(recurrence, dict):
        raise PersonalError(f"{source}: recurrence must be an object")
    for name, record in recurrence.items():
        where = f"{source}: recurrence.{name}"
        if (
            not isinstance(record, dict)
            or type(record.get("count")) is not int
            or record["count"] < 1
        ):
            raise PersonalError(f"{where}.count must be a positive integer")
        for key in ("target_skills", "target_sections", "data_origins"):
            if not _is_string_list(record.get(key)):
                raise PersonalError(f"{where}.{key} must be an array of strings")


def snapshot_id_for(sequence: object, skill_dir: Path) -> str:
    if type(sequence) is not int or sequence < 1:
        raise PersonalError(
            f"{manifest_path(skill_dir)}: invalid next_snapshot {sequence!r}"
        )
    return f"snap-{sequence:04d}"


def _snapshot_layout(
    skill_dir: Path, entry: dict[str, Any]
) -> tuple[Path, dict[str, str], list[str]]:
    snapshot_id = validate_slug(entry.get("id"), label="snapshot ID")
    snapshot_dir = protected_path(skill_dir, f"{SNAPSHOT_DIR}/{snapshot_id}")
    files = entry.get("files")
    absent = entry.get("absent")
    if (
        not isinstance(files, dict)
        or not isinstance(absent, list)
        or any(relative not in TRACKED_FILES for relative in [*files, *absent])
        or sorted([*files, *absent]) != sorted(TRACKED_FILES)
        or ("SKILL.md" not in files and "after_files" not in entry)
    ):
        raise PersonalError(
            f"{snapshot_dir}: invalid snapshot file paths (expected {TRACKED_FILES})"
        )
    for relative, digest in files.items():
        if not is_sha256(digest):
            raise PersonalError(
                f"{snapshot_dir}: invalid snapshot digest for {relative!r}"
            )
    if not isinstance(entry.get("reason"), str):
        raise PersonalError(f"{snapshot_dir}: invalid snapshot reason")
    return snapshot_dir, files, absent


def _snapshot_siblings(entry: dict[str, Any], snapshot_dir: Path) -> dict[str, str]:
    records = entry.get("siblings")
    if not isinstance(records, dict):
        raise PersonalError(f"{snapshot_dir}: invalid snapshot siblings")
    for name, digest in records.items():
        validate_slug(name, label=f"{snapshot_dir}: snapshot sibling name")
        if not is_sha256(digest):
            raise PersonalError(
                f"{snapshot_dir}: invalid snapshot sibling digest for {name!r}"
            )
    return records


def _snapshot_files(
    skill_dir: Path, entry: dict[str, Any]
) -> tuple[Path, dict[str, bytes | None]]:
    snapshot_dir, files, absent = _snapshot_layout(skill_dir, entry)
    restored: dict[str, bytes | None] = dict.fromkeys(absent)
    for relative, expected in files.items():
        restored[relative] = _read_snapshot_file(snapshot_dir, relative, expected)
    return snapshot_dir, restored


def ensure_evolution_state(
    skill_dir: Path, manifest: dict[str, Any], entry: dict[str, Any]
) -> dict[str, bytes | None]:
    files = read_tracked_files(skill_dir, allow_inactive=True)
    if entry.get("after_files") != _file_digests(files):
        raise PersonalError(f"{skill_dir}: tracked files were edited since adoption")
    if entry.get("after_state") != _snapshot_state_copy(manifest):
        raise PersonalError(f"{skill_dir}: skill configuration changed since adoption")
    return files


def _read_snapshot_file(snapshot_dir: Path, relative: str, digest: str) -> bytes:
    source = protected_path(snapshot_dir, relative)
    if not source.is_file():
        raise PersonalError(f"{snapshot_dir}: snapshot is missing {relative!r}")
    data = source.read_bytes()
    if sha256_bytes(data) != digest:
        raise PersonalError(f"{source}: snapshot digest mismatch for {relative!r}")
    return data


def _check_rollback_sibling_references(
    skill_dir: Path, kept_snapshots: list[dict[str, Any]], sibling_dirs: set[Path]
) -> None:
    root = skill_dir.parent
    retiring = {path.name for path in sibling_dirs} | {skill_dir.name}
    lexical_dirs = {Path(abspath(root / name)) for name in retiring - {skill_dir.name}}

    def targets_sibling(path: Path) -> bool:
        lexical, physical = Path(abspath(path)), path.resolve()
        return any(lexical.is_relative_to(item) for item in lexical_dirs) or any(
            physical.is_relative_to(item) for item in sibling_dirs
        )

    def needs_sibling(target: str, parents: set[Path]) -> bool:
        return any(targets_sibling(parent / target) for parent in parents)

    inspection = inspect_root(root)
    if inspection.get("scan_errors"):
        raise PersonalError(
            "cannot verify sibling dependencies before rollback: "
            + "; ".join(inspection["scan_errors"])
        )
    for reference in inspection["references"]:
        source = root / reference["source"]
        if source.relative_to(root).parts[0] in retiring:
            continue
        for key in ("lexical", "physical"):
            if targets_sibling(Path(reference[key])):
                raise PersonalError(
                    f"{source}: still needs snapshot sibling {reference['target']!r}"
                )

    directories = {root / skill["path"] for skill in inspection["skills"]}
    directories.update(
        directory
        for directory in root.iterdir()
        if manifest_path(directory).is_file() and not (directory / "SKILL.md").is_file()
    )
    for directory in sorted(directories):
        if directory.relative_to(root).parts[0] in retiring and directory != skill_dir:
            continue
        parents = {directory.parent, directory.resolve().parent}
        if directory == skill_dir:
            snapshots = kept_snapshots
        elif manifest_path(directory).is_file():
            path = protected_path(directory, MANIFEST_NAME)
            manifest = load_manifest(directory)
            if (directory / "SKILL.md").is_file():
                for name in _base_refs(manifest.get("base_refs"), f"{path}: base_refs"):
                    if needs_sibling(name, parents):
                        raise PersonalError(
                            f"{path}: still needs snapshot sibling {name!r}"
                        )
            snapshots = manifest.get("snapshots")
            if not isinstance(snapshots, list) or not all(
                isinstance(item, dict) for item in snapshots
            ):
                raise PersonalError(f"{path}: invalid snapshot records")
        else:
            continue
        for entry in snapshots:
            snapshot_dir, files, _ = _snapshot_layout(directory, entry)
            if "SKILL.md" not in files:
                continue  # A creation snapshot predates an entry and has no dependencies.
            refs = {
                (name, name)
                for name in _snapshot_state(entry, snapshot_dir)["base_refs"]
            }
            data = _read_snapshot_file(snapshot_dir, "SKILL.md", files["SKILL.md"])
            try:
                snapshot_text = data.decode("utf-8")
            except UnicodeError as error:
                raise PersonalError(
                    f"{snapshot_dir / 'SKILL.md'}: invalid snapshot UTF-8 ({error})"
                ) from error
            refs.update(
                (match[2], _clean_token(match[0]).removeprefix("../"))
                for match in REFERENCE_RE.finditer(snapshot_text)
                if match[1] == "../"
            )
            for name, target in sorted(refs):
                if needs_sibling(target, parents):
                    raise PersonalError(
                        f"{snapshot_dir}: rollback snapshot still needs sibling {name!r}"
                    )


def plan_snapshot(
    operation: PersonalWrite,
    skill_dir: Path,
    manifest: dict[str, Any],
    updated_manifest: dict[str, Any],
    reason: str,
    original: dict[str, bytes | None],
    *,
    staged: dict[Path, Path],
    evolution_files: dict[str, bytes | None] | None,
) -> dict[str, Any]:
    """Stage the before-image and publish it with any newly installed siblings."""
    root = skill_dir.parent
    sequence = manifest.get("next_snapshot", 1)
    snapshot_id = snapshot_id_for(sequence, skill_dir)
    snapshot_dir = protected_path(skill_dir, f"{SNAPSHOT_DIR}/{snapshot_id}")
    if snapshot_dir.exists():
        raise PersonalError(f"{snapshot_dir}: snapshot already exists")
    siblings: dict[str, str] = {}
    for target, payload in staged.items():
        expected = protected_path(
            root, validate_slug(target.name, label="sibling name")
        )
        if target != expected or target == skill_dir or target.exists():
            raise PersonalError(f"{target}: cannot install staged sibling")
        siblings[target.name] = package_digest(payload, ignore_pycache=True)
    entry: dict[str, Any] = {
        "id": snapshot_id,
        "reason": reason,
        "files": {
            rel: sha256_bytes(data)
            for rel, data in original.items()
            if data is not None
        },
        "absent": [rel for rel, data in original.items() if data is None],
        "siblings": siblings,
        "state": _snapshot_state_copy(manifest),
    }
    if evolution_files is not None:
        entry["after_files"] = _file_digests(evolution_files)
        entry["after_state"] = _snapshot_state_copy(updated_manifest)
    _snapshot_state(entry, snapshot_dir)
    snapshots = manifest.get("snapshots", [])
    if not isinstance(snapshots, list):
        raise PersonalError(f"{manifest_path(skill_dir)}: snapshots must be an array")
    updated_manifest["snapshots"] = [*snapshots, entry]
    updated_manifest["next_snapshot"] = sequence + 1
    snapshot_payload = operation.staging / ".new-snapshot"
    snapshot_payload.mkdir()
    for relative, data in original.items():
        if data is not None:
            target = snapshot_payload / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    if siblings:
        (snapshot_payload / "siblings.json").write_text(
            json.dumps(siblings, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
    operation.publish(staged, dict.fromkeys(staged))
    operation.publish({snapshot_dir: snapshot_payload}, {snapshot_dir: None})
    return entry


def _check_snapshot_contents(
    path: Path, files: dict[str, bytes | None], *, has_receipt: bool
) -> None:
    # Never recursively delete unrecorded data inside a historical snapshot.
    expected = {Path(relative) for relative, data in files.items() if data is not None}
    if has_receipt:
        expected.add(Path("siblings.json"))
    legacy = Path(f"{MANIFEST_NAME}.precommit")
    try:
        legacy_stat = (path / legacy).lstat()
    except FileNotFoundError:
        legacy_stat = None
    # Older HOA versions could leave this backup after a successful commit.
    # It is never a restoration source, and only the regular file is disposable.
    if legacy_stat is not None and stat.S_ISREG(legacy_stat.st_mode):
        expected.add(legacy)
    directories = {relative.parent for relative in expected} - {Path(".")}
    actual = {item.relative_to(path) for item in path.rglob("*")}
    if actual != expected | directories:
        raise PersonalError(
            f"{path}: snapshot contains unrecorded files or directories"
        )


def plan_snapshot_rollback(
    operation: PersonalWrite,
    skill_dir: Path,
    manifest: dict[str, Any],
    snapshot_id: str | None = None,
    *,
    evolution: bool = False,
) -> dict[str, Any]:
    if snapshot_id is not None:
        validate_slug(snapshot_id, label="snapshot ID")
    root = skill_dir.parent
    skill_dir = entry_path(root, skill_dir.name)
    verify_manifest(skill_dir, manifest)
    snapshots = manifest.get("snapshots")
    if not isinstance(snapshots, list) or not snapshots:
        raise PersonalError(
            f"{manifest_path(skill_dir)}: no rollback snapshot available"
        )
    if not all(isinstance(item, dict) for item in snapshots):
        raise PersonalError(f"{manifest_path(skill_dir)}: invalid snapshot record")
    ids = [validate_slug(item.get("id"), label="snapshot ID") for item in snapshots]
    if len(set(ids)) != len(ids):
        raise PersonalError(f"{manifest_path(skill_dir)}: duplicate snapshot IDs")
    selected_index = len(snapshots) - 1
    if snapshot_id is not None:
        if snapshot_id not in ids:
            raise PersonalError(
                f"{manifest_path(skill_dir)}: unknown snapshot {snapshot_id!r}"
            )
        selected_index = ids.index(snapshot_id)
    entry = snapshots[selected_index]
    if evolution:
        if selected_index != len(snapshots) - 1 or "after_files" not in entry:
            raise PersonalError(
                "evolve rollback requires the latest applied evolution snapshot"
            )
    elif any("after_files" in item for item in snapshots[selected_index:]):
        raise PersonalError(
            "evolution snapshots require `hoa personal evolve rollback --accept`"
        )
    kept_snapshots = snapshots[:selected_index]
    for item in kept_snapshots:
        snapshot_dir, _, _ = _snapshot_layout(skill_dir, item)
        _snapshot_state(item, snapshot_dir)
        _snapshot_siblings(item, snapshot_dir)
    retired: list[Path] = []
    restored: dict[str, bytes | None] = {}
    siblings: list[Path] = []
    sibling_digests: dict[Path, str] = {}
    for item in snapshots[selected_index:]:
        snapshot_dir, files = _snapshot_files(skill_dir, item)
        if not retired:
            restored = files
        retired.append(snapshot_dir)
        records = _snapshot_siblings(item, snapshot_dir)
        sibling_receipt = protected_path(snapshot_dir, "siblings.json")
        if records or sibling_receipt.exists():
            if not sibling_receipt.is_file() or records != json.loads(
                read_text_file(sibling_receipt)
            ):
                raise PersonalError(
                    f"{sibling_receipt}: snapshot sibling records do not match"
                )
        _check_snapshot_contents(
            snapshot_dir, files, has_receipt=sibling_receipt.is_file()
        )
        operation.retire_tree(snapshot_dir)
        for name, expected in records.items():
            target = protected_path(root, name)
            if target == skill_dir or target in siblings:
                raise PersonalError(
                    f"{target}: snapshot sibling digest mismatch or invalid record"
                )
            verify_sibling_digest(target, expected)
            siblings.append(target)
            sibling_digests[target] = expected
    state = _snapshot_state(entry, retired[0])
    updated_manifest = dict(manifest)
    for key in SNAPSHOT_STATE_KEYS:
        if key in state:
            updated_manifest[key] = state[key]
        else:
            updated_manifest.pop(key, None)
    updated_manifest["snapshots"] = kept_snapshots
    _validate_restored_manifest(updated_manifest, manifest_path(skill_dir))
    updated_manifest["rollbacks"] = [
        *updated_manifest["rollbacks"],
        {"snapshot_id": entry["id"], "reason": entry["reason"]},
    ]
    removed_dirs = {sibling.resolve() for sibling in siblings}
    if removed_dirs:
        _check_rollback_sibling_references(skill_dir, kept_snapshots, removed_dirs)

    findings = check_skills_root(
        root,
        restored={skill_dir / rel: data for rel, data in restored.items()},
        removed={*siblings, *retired},
        manifest_overrides={skill_dir: updated_manifest},
    )
    if findings:
        raise PersonalError(
            "rollback snapshot validation failed: " + "; ".join(findings)
        )
    for name in state["base_refs"] if restored["SKILL.md"] is not None else ():
        dependency = root / name
        resolved = dependency.resolve()
        if is_snapshot_path(resolved):
            raise PersonalError(
                f"{retired[0]}: snapshot base_refs {name!r} references internal {SNAPSHOT_DIR}"
            )
        if (
            dependency == skill_dir
            or any(resolved.is_relative_to(directory) for directory in removed_dirs)
            or not (dependency / "SKILL.md").is_file()
        ):
            raise PersonalError(
                f"{retired[0]}: invalid snapshot base_refs: missing sibling dependency {name!r}"
            )
    current = (
        ensure_evolution_state(skill_dir, manifest, entry)
        if evolution
        else read_tracked_files(skill_dir)
    )
    for sibling, digest in sibling_digests.items():
        operation.remove_sibling(sibling, digest)
    operation.update_entry(skill_dir, manifest, updated_manifest, current, restored)
    return {
        "snapshot": entry,
        "restored": sorted(rel for rel, data in restored.items() if data is not None),
        "removed_siblings": [path.name for path in siblings],
    }


@dataclass(frozen=True)
class RollbackTarget:
    directory: Path
    manifest: dict[str, Any]
    snapshot_id: str | None = None
    proposal_id: str | None = None


def rollback_skill_snapshot(
    dest: Path, select: Callable[[Path], RollbackTarget]
) -> dict[str, Any]:
    """Select, validate and roll back a snapshot under the same root lock."""
    from .mutation import run_personal_write

    def plan(operation: PersonalWrite) -> dict[str, Any]:
        target = select(operation.root)
        evolution = target.proposal_id is not None
        outcome = plan_snapshot_rollback(
            operation,
            target.directory,
            target.manifest,
            target.snapshot_id,
            evolution=evolution,
        )
        snapshot = outcome.pop("snapshot")
        result = {"ok": True, "snapshot_id": snapshot["id"], **outcome}
        if evolution:
            return {
                **result,
                "proposal_id": target.proposal_id,
                "target_skill": target.directory.name,
                "rolled_back": True,
            }
        return {
            **result,
            "name": target.directory.name,
            "skill_dir": str(target.directory),
            "reason": snapshot["reason"],
        }

    return run_personal_write(dest, "rollback", plan)


def rollback_skill(
    *, name: str, dest: Path, snapshot_id: str | None = None
) -> dict[str, Any]:
    def select(root: Path) -> RollbackTarget:
        skill_dir = entry_path(root, name)
        if not skill_dir.is_dir():
            raise PersonalError(f"{skill_dir}: personal skill directory does not exist")
        return RollbackTarget(skill_dir, load_manifest(skill_dir), snapshot_id)

    return rollback_skill_snapshot(dest, select)
