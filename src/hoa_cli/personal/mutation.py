"""Plan and execute Personal package and ledger writes under one root lock."""

from __future__ import annotations

import json
import stat
import tempfile
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Any

from ..io import (
    atomic_write_bytes,
    format_exception_with_notes,
    is_benign_cleanup_absence,
    remove_tree_readonly_safe,
    rename_with_retry,
)
from .skillfile import (
    MANIFEST_NAME,
    SNAPSHOT_DIR,
    SNAPSHOT_STATE_KEYS,
    TRACKED_FILES,
    PersonalError,
    _file_digests,
    _snapshot_files,
    _snapshot_layout,
    _snapshot_siblings,
    _snapshot_state,
    _snapshot_state_copy,
    _tracked_bytes,
    _validate_manifest_blocks,
    _validate_restored_manifest,
    _verify_sibling_digest,
    adapt_newlines,
    ensure_evolution_state,
    entry_path,
    is_snapshot_path,
    manifest_bytes,
    manifest_path,
    package_digest,
    protected_path,
    read_text_file,
    sha256_bytes,
    skill_writer_lock,
    snapshot_id_for,
    validate_slug,
    verify_manifest,
)


def _entry_stat(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _identity(st):
    return (st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode)) if st is not None else None


def _regular_bytes(path: Path) -> bytes | None:
    st = _entry_stat(path)
    if st is None:
        return None
    if not stat.S_ISREG(st.st_mode) or path.is_symlink():
        raise PersonalError(f"{path}: expected a physical regular file")
    return path.read_bytes()


@dataclass(frozen=True)
class _Tree:
    identity: tuple[int, int, int]
    digest: str
    ignore_pycache: bool

    @classmethod
    def read(cls, path: Path, *, package: bool) -> _Tree:
        return cls(
            _identity(path.lstat()),
            package_digest(path, ignore_pycache=package),
            package,
        )

    def check(self, path: Path) -> None:
        if (
            _identity(_entry_stat(path)) != self.identity
            or package_digest(path, ignore_pycache=self.ignore_pycache) != self.digest
        ):
            raise PersonalError(f"{path}: package or snapshot changed since planning")


@dataclass(frozen=True)
class _Move:
    source: Path
    target: Path
    tree: _Tree
    retired: bool

    def undo(self, path: Callable[[Path], Path]) -> None:
        source, target = path(self.source), path(self.target)
        origin = _identity(_entry_stat(source))
        placed = _identity(_entry_stat(target))
        if origin == self.tree.identity and placed != self.tree.identity:
            if self.retired and placed is not None:
                raise PersonalError(f"{target}: backup has unknown ownership")
            return  # The rename did not occur.
        if origin is not None or placed != self.tree.identity:
            raise PersonalError(
                f"{source}: cannot restore; destination or backup placement is uncertain ({target})"
            )
        if not self.retired:
            self.tree.check(target)  # A changed live candidate is not ours to remove.
        rename_with_retry(
            target, source
        )  # Restore the original, including any external edits.


@dataclass(frozen=True)
class _Edit:
    path: Path
    before: bytes | None
    before_identity: tuple[int, int, int] | None
    after: bytes | None
    staged: Path
    after_identity: tuple[int, int, int] | None
    backup: Path

    def apply(
        self, checked: Callable[[Path], Path], attempted: list[_Move | _Edit]
    ) -> None:
        path = checked(self.path)
        if (
            _identity(_entry_stat(path)) != self.before_identity
            or _regular_bytes(path) != self.before
        ):
            raise PersonalError(f"{path}: contents or ownership changed since planning")
        staged = checked(self.staged)
        if (
            _identity(_entry_stat(staged)) != self.after_identity
            or _regular_bytes(staged) != self.after
        ):
            raise PersonalError(f"{staged}: candidate changed since planning")
        attempted.append(self)
        if self.after is None:
            rename_with_retry(path, staged)
        else:
            rename_with_retry(staged, path, replace=True)

    def undo(self, checked: Callable[[Path], Path]) -> None:
        path, staged = checked(self.path), checked(self.staged)
        identity, actual = _identity(_entry_stat(path)), _regular_bytes(path)
        if identity == self.before_identity and actual == self.before:
            return
        if identity != self.after_identity or actual != self.after:
            raise PersonalError(
                f"{path}: changed independently; not overwritten during recovery"
            )
        if self.after is None:
            if (
                _identity(_entry_stat(staged)) != self.before_identity
                or _regular_bytes(staged) != self.before
            ):
                raise PersonalError(
                    f"{staged}: retired file changed placement or contents"
                )
            rename_with_retry(staged, path)
        elif self.before is None:
            if _entry_stat(staged) is not None:
                raise PersonalError(f"{staged}: candidate staging was repopulated")
            rename_with_retry(path, staged)
        else:
            backup = checked(self.backup)
            if _regular_bytes(backup) != self.before:
                raise PersonalError(f"{backup}: backup contents changed")
            # Keep the before-image in staging until all compensation succeeds.
            atomic_write_bytes(path, self.before)


class PersonalWrite:
    """The planned Personal package moves, tracked edits and final manifest publication.

    The root lock coordinates HOA writers, not external editors. Recovery is for
    exceptions/interrupts in this process, not crash or power-loss atomicity.
    """

    def __init__(self, root: Path, verb: str, *, write: bool):
        self.root = root
        self.verb = verb
        self.write = write
        self._staging: Path | None = None
        self._staging_identity = None
        self._moves: list[_Move] = []
        self._edits: list[_Edit] = []
        self._retire: dict[Path, _Tree] = {}
        self._attempted: list[_Move | _Edit] = []
        self._parents: dict[Path, tuple[int, int, int]] = {}
        self._uncertain_parent: Path | None = None
        self._committed = False

    @property
    def staging(self) -> Path:
        if self._staging is None:
            self._staging = Path(
                tempfile.mkdtemp(
                    prefix=f".hoa-{self.verb}-", dir=self.root if self.write else None
                )
            )
            self._staging_identity = _identity(self._staging.lstat())
        return self._staging

    def _checked_path(self, path: Path) -> Path:
        return protected_path(self.root, str(path.relative_to(self.root)))

    def publish(
        self, staged: dict[Path, Path], expected: dict[Path, str | None]
    ) -> None:
        for target, payload in staged.items():
            if (digest := expected[target]) is not None:
                original = _Tree.read(target, package=True)
                if original.digest != digest:
                    raise PersonalError(f"{target}: destination changed since staging")
                backup = self.staging / ".previous" / target.name
                backup.parent.mkdir(exist_ok=True)
                self._moves.append(_Move(target, backup, original, retired=True))
            self._moves.append(
                _Move(payload, target, _Tree.read(payload, package=True), retired=False)
            )

    def remove_sibling(self, path: Path, expected_digest: str) -> None:
        _verify_sibling_digest(path, expected_digest, label=path)
        self._moves.append(
            _Move(
                path,
                self.staging / path.name,
                _Tree.read(path, package=False),
                retired=True,
            )
        )

    def retire_snapshot(
        self, path: Path, files: dict[str, bytes | None], *, has_receipt: bool
    ) -> None:
        # Never recursively delete unrecorded data inside a historical snapshot.
        expected = {
            Path(relative) for relative, data in files.items() if data is not None
        }
        if has_receipt:
            expected.add(Path("siblings.json"))
        legacy = Path(f"{MANIFEST_NAME}.precommit")
        legacy_stat = _entry_stat(path / legacy)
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
        self._retire[path] = _Tree.read(path, package=False)

    def update_entry(
        self,
        directory: Path,
        manifest: dict[str, Any] | None,
        updated: dict[str, Any],
        before: dict[str, bytes | None],
        after: dict[str, bytes | None],
    ) -> None:
        mpath = manifest_path(directory)
        old_manifest = _regular_bytes(mpath)
        if (json.loads(old_manifest) if old_manifest is not None else None) != manifest:
            raise PersonalError(f"{mpath}: manifest changed since planning")
        # The manifest is always last. Replace edits from the private candidate
        # directory to bind recovery to file identity, not merely equal bytes.
        changes = (
            (relative, data, after[relative]) for relative, data in before.items()
        )
        candidates = self.staging / ".candidate"
        previous = self.staging / ".current"
        for relative, original, candidate in (
            *changes,
            (MANIFEST_NAME, old_manifest, manifest_bytes(updated)),
        ):
            if original == candidate:
                continue
            path, staged, backup = (
                directory / relative,
                candidates / relative,
                previous / relative,
            )
            identity = _identity(_entry_stat(path))
            if _regular_bytes(path) != original:
                raise PersonalError(f"{path}: contents changed since planning")
            staged.parent.mkdir(parents=True, exist_ok=True)
            after_identity = None
            if candidate is not None:
                atomic_write_bytes(staged, candidate)
                after_identity = _identity(staged.lstat())
            if original is not None:
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_bytes(original)
            self._edits.append(
                _Edit(
                    path, original, identity, candidate, staged, after_identity, backup
                )
            )

    def _mkdir(self, path: Path) -> None:
        if path == self.root or path.is_dir():
            return
        self._mkdir(path.parent)
        self._uncertain_parent = path
        path.mkdir()
        self._parents[path] = _identity(path.lstat())
        self._uncertain_parent = None

    def _apply(self) -> None:
        for move in self._moves:
            source, target = (
                self._checked_path(move.source),
                self._checked_path(move.target),
            )
            if _entry_stat(target) is not None:
                raise PersonalError(f"{target}: destination appeared concurrently")
            move.tree.check(source)
            self._mkdir(target.parent)
            self._attempted.append(move)
            rename_with_retry(source, target)
            move.tree.check(target)
        for edit in self._edits:
            path = self._checked_path(edit.path)
            self._mkdir(path.parent)
            edit.apply(self._checked_path, self._attempted)
        self._committed = bool(self._attempted)

    def _recover(self) -> list[str]:
        errors = []
        if self._uncertain_parent is not None:
            path = self._uncertain_parent
            try:
                if _entry_stat(path) is not None:
                    errors.append(f"{path}: directory ownership is uncertain")
            except BaseException as error:
                errors.append(f"{path}: {format_exception_with_notes(error)}")
        for action in reversed(self._attempted):
            try:
                action.undo(self._checked_path)
            except BaseException as error:
                location = action.source if isinstance(action, _Move) else action.path
                errors.append(f"{location}: {format_exception_with_notes(error)}")
        for directory, identity in reversed(list(self._parents.items())):
            try:
                if _identity(_entry_stat(directory)) == identity and not any(
                    directory.iterdir()
                ):
                    directory.rmdir()
            except BaseException as error:
                errors.append(f"{directory}: {format_exception_with_notes(error)}")
        return errors

    def _cleanup(self, *, recovering: bool = False) -> list[str]:
        warnings = []
        retired = self._retire.items() if self._committed else ()
        for path, tree in chain(((self._staging, None),), retired):
            if path is None:
                continue
            try:
                if tree is None:
                    if _identity(_entry_stat(path)) != self._staging_identity:
                        raise PersonalError(
                            f"{path}: staging ownership is no longer provable"
                        )
                    if self._committed:
                        for action in self._moves:
                            if action.retired:
                                action.tree.check(self._checked_path(action.target))
                else:
                    path = self._checked_path(path)
                    tree.check(path)
                remove_tree_readonly_safe(path)
            except BaseException as error:
                if not is_benign_cleanup_absence(error):
                    warnings.append(f"{path}: {format_exception_with_notes(error)}")
                if isinstance(error, KeyboardInterrupt) and not recovering:
                    if self.write:
                        error.personal_write_status = WriteStatus(
                            "committed-with-cleanup-failure"
                            if self._committed
                            else "not-committed",
                            path,
                            tuple(warnings),
                        )
                    for warning in warnings[:-1]:
                        error.add_note(warning)
                    error.add_note(f"cleanup interrupted at {path}")
                    raise
        return warnings


@dataclass(frozen=True)
class WriteStatus:
    status: str
    recovery_path: Path | None = None
    details: tuple[str, ...] = ()

    def fields(self) -> dict[str, Any]:
        result = {"status": self.status}
        if self.recovery_path is not None:
            result["recovery_path"] = str(self.recovery_path)
        if self.details:
            result[
                "cleanup_warnings"
                if self.status != "needs-manual-recovery"
                else "recovery_errors"
            ] = list(self.details)
        return result


def run_personal_write(
    root: Path,
    verb: str,
    plan: Callable[[PersonalWrite], dict[str, Any] | Callable[[], dict[str, Any]]],
    *,
    create: bool = False,
    write: bool = True,
) -> dict[str, Any]:
    operation = PersonalWrite(Path(root).resolve(), verb, write=write)
    status = None
    try:
        with (
            skill_writer_lock(operation.root, create=create) if write else nullcontext()
        ):
            try:
                result = plan(operation)
                if write:
                    operation._apply()
            except BaseException as error:
                if operation._committed:
                    raise
                recovery = operation._recover()
                details = recovery or operation._cleanup(recovering=True)
                if write:
                    status = WriteStatus(
                        "needs-manual-recovery" if recovery else "not-committed",
                        operation._staging if details else None,
                        tuple(details),
                    )
                    error.personal_write_status = status
                    for detail in details:
                        error.add_note(
                            f"{status.status}: {status.recovery_path}: {detail}"
                        )
                raise
            warnings = operation._cleanup()
            status = WriteStatus(
                "committed-with-cleanup-failure"
                if operation._committed and warnings
                else "committed"
                if operation._committed
                else "unchanged",
                None,
                tuple(warnings),
            )
            if callable(result):
                result = result()
            if write or warnings:
                result.update(status.fields())
            return result
    except BaseException as error:
        if write and not hasattr(error, "personal_write_status"):
            if operation._committed:
                if status is None:
                    warning = "post-commit cleanup did not report completion"
                    status = WriteStatus(
                        "committed-with-cleanup-failure", operation._staging, (warning,)
                    )
                    error.add_note(
                        f"{warning}; inspect {operation._staging} before retrying"
                    )
                error.personal_write_status = status
            else:
                error.personal_write_status = WriteStatus("not-committed")
        raise


def plan_skill_change(
    operation: PersonalWrite,
    skill_dir: Path,
    manifest: dict[str, Any],
    updated_manifest: dict[str, Any],
    reason: str,
    *,
    skill_text: str | None = None,
    newline: str = "\n",
    staged: dict[Path, Path] | None = None,
    expected_skill_bytes: bytes | None = None,
    evolution_files: dict[str, bytes | None] | None = None,
    expected_files: dict[str, bytes | None] | None = None,
) -> dict[str, Any]:
    """Stage a validated skill change and its new snapshot."""
    root = skill_dir.parent
    skill_dir = entry_path(root, skill_dir.name)
    _validate_manifest_blocks(
        updated_manifest.get("blocks"), f"{manifest_path(skill_dir)}: manifest blocks"
    )
    evolution = evolution_files is not None
    original_manifest_exists = skill_dir.exists() or not evolution
    if original_manifest_exists:
        verify_manifest(skill_dir, manifest)
    original = _tracked_bytes(skill_dir, allow_inactive=evolution)
    if (
        expected_skill_bytes is not None
        and original["SKILL.md"] != expected_skill_bytes
    ):
        raise PersonalError(f"{skill_dir}: skill text changed since planning")
    if evolution_files is not None:
        if set(evolution_files) != set(TRACKED_FILES) or expected_files != original:
            raise PersonalError(
                f"{skill_dir}: tracked files changed since the evolution was planned"
            )
        candidate = evolution_files
    else:
        assert skill_text is not None
        candidate = {
            **original,
            "SKILL.md": adapt_newlines(skill_text, newline).encode("utf-8"),
        }
    sequence = manifest.get("next_snapshot", 1)
    snapshot_id = snapshot_id_for(sequence, skill_dir)
    snapshot_dir = protected_path(skill_dir, f"{SNAPSHOT_DIR}/{snapshot_id}")
    if snapshot_dir.exists():
        raise PersonalError(f"{snapshot_dir}: snapshot already exists")
    staged = staged or {}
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
    if evolution:
        entry["after_files"] = _file_digests(candidate)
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
    operation.update_entry(
        skill_dir,
        manifest if original_manifest_exists else None,
        updated_manifest,
        original,
        candidate,
    )
    return entry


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
        operation.retire_snapshot(
            snapshot_dir, files, has_receipt=sibling_receipt.is_file()
        )
        for name, expected in records.items():
            target = protected_path(root, name)
            if target == skill_dir or target in siblings:
                raise PersonalError(
                    f"{target}: snapshot sibling digest mismatch or invalid record"
                )
            _verify_sibling_digest(target, expected, label=target)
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
        from .snapshot_dependencies import check_rollback_sibling_references

        check_rollback_sibling_references(skill_dir, kept_snapshots, removed_dirs)

    from .graph import check_skills_root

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
        else _tracked_bytes(skill_dir)
    )
    for sibling, digest in sibling_digests.items():
        operation.remove_sibling(sibling, digest)
    operation.update_entry(skill_dir, manifest, updated_manifest, current, restored)
    return {
        "snapshot": entry,
        "restored": sorted(rel for rel, data in restored.items() if data is not None),
        "removed_siblings": [path.name for path in siblings],
    }
