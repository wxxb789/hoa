"""Protect present and historical package references when rolling back composition."""

from os.path import abspath
from pathlib import Path
from typing import Any

from .graph import REFERENCE_RE, _clean_token, inspect_root
from .skillfile import (
    MANIFEST_NAME,
    PersonalError,
    _base_refs,
    _read_snapshot_file,
    _snapshot_layout,
    _snapshot_state,
    load_manifest,
    manifest_path,
    protected_path,
)


def check_rollback_sibling_references(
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
