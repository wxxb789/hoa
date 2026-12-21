"""Personal skill file primitives: frontmatter, ownership blocks, manifests, snapshots."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..io import atomic_write_bytes

DEFAULT_CAPABILITIES = (
    "define-goal",
    "gdd",
    "hoa-skill-create",
    "spec-convergence",
    "verification-probes",
)
MANIFEST_NAME = ".hoa-skill-manifest.json"
SNAPSHOT_DIR = ".hoa-snapshots"
MANIFEST_SCHEMA = "hoa.personal-skill.v1"
TRACKED_FILES = ("SKILL.md", "agents/openai.yaml")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$")
BLOCK_MARKER_RE = re.compile(r"<!--\s*hoa:block:(?:begin|end)\b")
BLOCK_RE = re.compile(
    r"<!--\s*hoa:block:begin\s+(?P<id>[a-z0-9-]+)\s+owner=(?P<owner>user|managed)\s+"
    r"sha256=(?P<sha>[0-9a-f]{64})\s*-->"
    r"\n(?P<body>.*?)"
    r"\n<!--\s*hoa:block:end\s+(?P=id)\s*-->",
    re.DOTALL,
)


class PersonalError(ValueError):
    """Fail-closed error for personal skill authoring and validation."""


@dataclass(frozen=True)
class Block:
    id: str
    owner: str
    marker_sha: str
    body: str
    start: int
    end: int


def validate_slug(name: str, *, label: str = "skill name") -> str:
    if not isinstance(name, str) or not SLUG_RE.fullmatch(name):
        raise PersonalError(
            f"invalid {label} {name!r}: expected kebab-case lowercase slug ([a-z0-9-])"
        )
    return name


def protected_path(root: Path, relative: str) -> Path:
    """Reject linked components below the operator-selected root, even if dangling."""
    tail = Path(relative)
    if tail.anchor or not tail.parts or ".." in tail.parts:
        raise PersonalError(f"{relative!r}: expected a relative path under {root}")
    path = root / tail
    base = root.resolve()
    current = root
    expected = base
    for index, part in enumerate(tail.parts):
        current /= part
        expected /= part
        if current.is_symlink() or current.is_junction() or current.resolve() != expected:
            raise PersonalError(f"{current}: linked path is not an isolated path under {root}")
        if index < len(tail.parts) - 1 and current.exists() and not current.is_dir():
            raise PersonalError(f"{current}: expected a directory")
    return path


def entry_path(dest: Path, name: str) -> Path:
    validate_slug(name)
    if len(name) > 64:
        raise PersonalError(f"invalid skill name {name!r}: at most 64 characters")
    dest = Path(dest)
    skill_dir = protected_path(dest, name)
    for relative in (*TRACKED_FILES, MANIFEST_NAME, SNAPSHOT_DIR):
        protected_path(dest, f"{name}/{relative}")
    return skill_dir


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def adapt_newlines(text_lf: str, newline: str) -> str:
    if newline == "\n":
        return text_lf
    return text_lf.replace("\n", newline)


def sha256_text(text: str) -> str:
    return hashlib.sha256(normalize_newlines(text).encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_text_file(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def write_text_file(path: Path, text_lf: str, newline: str = "\n") -> None:
    atomic_write_bytes(path, adapt_newlines(text_lf, newline).encode("utf-8"))


def split_frontmatter(
    text: str, source: Path
) -> tuple[dict[str, Any], str, str]:
    """Return (frontmatter mapping, raw frontmatter text, body) for a LF-normalized SKILL.md."""
    raw = normalize_newlines(text)
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise PersonalError(f"{source}: missing YAML frontmatter opening ---")
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            frontmatter_text = "".join(lines[1:index])
            body = "".join(lines[index + 1 :])
            try:
                data = yaml.safe_load(frontmatter_text)
            except yaml.YAMLError as error:
                raise PersonalError(f"{source}: invalid YAML frontmatter ({error})") from error
            if not isinstance(data, dict):
                raise PersonalError(f"{source}: frontmatter must be a YAML mapping")
            return data, frontmatter_text, body
    raise PersonalError(f"{source}: missing YAML frontmatter closing ---")


def parse_blocks(text: str, source: Path) -> dict[str, Block]:
    raw = normalize_newlines(text)
    blocks: dict[str, Block] = {}
    for match in BLOCK_RE.finditer(raw):
        block_id = match.group("id")
        if block_id in blocks:
            raise PersonalError(f"{source}: duplicate ownership block {block_id!r}")
        blocks[block_id] = Block(
            id=block_id,
            owner=match.group("owner"),
            marker_sha=match.group("sha"),
            body=match.group("body"),
            start=match.start(),
            end=match.end(),
        )
    markers = len(BLOCK_MARKER_RE.findall(raw))
    if markers != len(blocks) * 2:
        raise PersonalError(
            f"{source}: malformed hoa ownership block markers "
            f"({markers} marker(s) for {len(blocks)} complete block(s))"
        )
    return blocks


def render_block(block_id: str, owner: str, body: str) -> str:
    if owner not in ("user", "managed"):
        raise PersonalError(f"invalid ownership block owner {owner!r} for {block_id!r}")
    normalized = normalize_newlines(body)
    digest = sha256_text(normalized)
    return (
        f"<!-- hoa:block:begin {block_id} owner={owner} sha256={digest} -->\n"
        f"{normalized}\n"
        f"<!-- hoa:block:end {block_id} -->"
    )


def apply_block_updates(
    text: str,
    updates: dict[str, tuple[str, str]],
    source: Path,
) -> str:
    """Replace or refresh ownership blocks in LF-normalized text."""
    raw = normalize_newlines(text)
    blocks = parse_blocks(raw, source)
    replacements: list[tuple[int, int, str]] = []
    for block_id, (owner, body) in updates.items():
        if block_id not in blocks:
            raise PersonalError(f"{source}: missing ownership block {block_id!r}")
        block = blocks[block_id]
        if block.owner != owner:
            raise PersonalError(
                f"{source}: ownership block {block_id!r} has owner {block.owner!r}, "
                f"expected {owner!r}"
            )
        replacements.append((block.start, block.end, render_block(block_id, owner, body)))
    for start, end, rendered in sorted(replacements, reverse=True):
        raw = raw[:start] + rendered + raw[end:]
    return raw


def find_section(text: str, heading: str) -> tuple[int, int, int] | None:
    """Line indexes (heading, body_start, body_end) for a Markdown heading name."""
    raw = normalize_newlines(text)
    lines = raw.splitlines(keepends=True)
    target = heading.strip().lstrip("#").strip()
    start: int | None = None
    level = 0
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line.rstrip("\n"))
        if not match:
            continue
        if start is None:
            if match.group(2).strip() == target:
                start = index
                level = len(match.group(1))
        elif len(match.group(1)) <= level:
            return start, start + 1, index
    if start is not None:
        return start, start + 1, len(lines)
    return None


def section_body(text: str, heading: str) -> str | None:
    raw = normalize_newlines(text)
    bounds = find_section(raw, heading)
    if bounds is None:
        return None
    lines = raw.splitlines(keepends=True)
    _, body_start, body_end = bounds
    return "".join(lines[body_start:body_end])


def replace_section_body(text: str, heading: str, new_body: str, source: Path) -> str:
    raw = normalize_newlines(text)
    bounds = find_section(raw, heading)
    if bounds is None:
        raise PersonalError(f"{source}: target section {heading!r} not found")
    lines = raw.splitlines(keepends=True)
    heading_index, body_start, body_end = bounds
    normalized_body = normalize_newlines(new_body).strip("\n")
    before = "".join(lines[: body_start])
    after = "".join(lines[body_end:])
    if heading_index == len(lines) - 1:
        before = before.rstrip("\n") + "\n"
    block = f"\n{normalized_body}\n"
    if after and not after.startswith("\n"):
        block += "\n"
    if not after:
        block = f"\n{normalized_body}\n"
        return before + block
    return before + block + after


def append_to_section(text: str, heading: str, addition: str, source: Path) -> str:
    raw = normalize_newlines(text)
    bounds = find_section(raw, heading)
    if bounds is None:
        raise PersonalError(f"{source}: target section {heading!r} not found")
    lines = raw.splitlines(keepends=True)
    _, _body_start, body_end = bounds
    body = "".join(lines[:body_end]).rstrip("\n")
    addition_normalized = normalize_newlines(addition).strip("\n")
    tail = "".join(lines[body_end:])
    combined = f"{body}\n\n{addition_normalized}\n"
    if tail and not tail.startswith("\n"):
        combined += "\n"
    return combined + tail


def insert_block_in_section(
    text: str,
    heading: str,
    block_text: str,
    source: Path,
) -> str:
    bounds = find_section(text, heading)
    if bounds is None:
        raw = normalize_newlines(text).rstrip("\n")
        return f"{raw}\n\n## {heading}\n\n{block_text}\n"
    raw = normalize_newlines(text)
    lines = raw.splitlines(keepends=True)
    _, _body_start, body_end = bounds
    body = "".join(lines[:body_end]).rstrip("\n")
    tail = "".join(lines[body_end:])
    combined = f"{body}\n\n{block_text}\n"
    if tail and not tail.startswith("\n"):
        combined += "\n"
    return combined + tail


def read_openai_policy(path: Path) -> tuple[bool | None, str | None]:
    if not path.is_file():
        return None, None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        return None, f"{path}: invalid YAML ({error})"
    policy = data.get("policy") if isinstance(data, dict) else None
    value = policy.get("allow_implicit_invocation") if isinstance(policy, dict) else None
    if value is None:
        return None, None
    if not isinstance(value, bool):
        return None, (
            f"{path}: policy.allow_implicit_invocation must be a boolean, got {value!r}"
        )
    return value, None


def manifest_path(skill_dir: Path) -> Path:
    return skill_dir / MANIFEST_NAME


def new_manifest(
    *,
    name: str,
    base_refs: list[str],
    triggers: list[str],
    preferences: list[str],
    blocks: dict[str, dict[str, str]],
) -> dict[str, Any]:
    return {
        "schema_version": MANIFEST_SCHEMA,
        "name": name,
        "base_refs": base_refs,
        "triggers": triggers,
        "preferences": preferences,
        "blocks": blocks,
        "snapshots": [],
        "next_snapshot": 1,
        "proposal_adoptions": [],
        "recurrence": {},
        "rollbacks": [],
    }


def load_manifest(skill_dir: Path) -> dict[str, Any]:
    path = manifest_path(skill_dir)
    if not path.is_file():
        raise PersonalError(f"{path}: missing personal skill manifest")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PersonalError(f"{path}: unreadable manifest ({error})") from error
    if not isinstance(manifest, dict):
        raise PersonalError(f"{path}: manifest must be a JSON object")
    if manifest.get("schema_version") != MANIFEST_SCHEMA:
        raise PersonalError(
            f"{path}: unsupported schema_version {manifest.get('schema_version')!r}; "
            f"expected {MANIFEST_SCHEMA!r}"
        )
    if manifest.get("name") != skill_dir.name:
        raise PersonalError(
            f"{path}: manifest name {manifest.get('name')!r} does not match "
            f"directory {skill_dir.name!r}"
        )
    if not isinstance(manifest.get("blocks"), dict):
        raise PersonalError(f"{path}: manifest blocks must be an object")
    return manifest


def save_manifest(skill_dir: Path, manifest: dict[str, Any]) -> None:
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_bytes(manifest_path(skill_dir), payload.encode("utf-8"))


def package_digest(
    directory: Path,
    *,
    replacements: dict[str, bytes] | None = None,
    ignored: tuple[str, ...] = (),
) -> str:
    """Hash exact package contents, without following any links in a removable tree."""
    if not directory.is_dir() or directory.is_symlink() or directory.is_junction():
        raise PersonalError(f"{directory}: expected a physical skill directory")
    digest = hashlib.sha256()
    pending = sorted(directory.iterdir(), reverse=True)
    while pending:
        path = pending.pop()
        if path.name in ignored:
            continue
        if path.is_symlink() or path.is_junction():
            raise PersonalError(f"{path}: linked path in skill package")
        relative = path.relative_to(directory).as_posix()
        key = relative.encode("utf-8") + b"\0"
        if path.is_file():
            if replacements and relative in replacements:
                file_digest = hashlib.sha256(replacements[relative])
            else:
                with path.open("rb") as stream:
                    file_digest = hashlib.file_digest(stream, "sha256")
            digest.update(b"F" + key + file_digest.digest())
        elif path.is_dir():
            digest.update(b"D" + key)
            pending.extend(sorted(path.iterdir(), reverse=True))
        else:
            raise PersonalError(f"{path}: expected a regular file or directory")
    return digest.hexdigest()


def _tracked_bytes(skill_dir: Path) -> dict[str, bytes | None]:
    result: dict[str, bytes | None] = {}
    for relative in TRACKED_FILES:
        source = skill_dir / relative
        if source.is_file():
            result[relative] = source.read_bytes()
        elif relative == "SKILL.md" or source.exists():
            raise PersonalError(f"{source}: expected a regular file")
        else:
            result[relative] = None
    return result


def _restore_files(skill_dir: Path, files: dict[str, bytes | None]) -> None:
    for relative, data in files.items():
        path = skill_dir / relative
        if data is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write_bytes(path, data)


SNAPSHOT_STATE_KEYS = ("base_refs", "triggers", "preferences", "blocks", "active_proposals")


def commit_skill_change(
    skill_dir: Path,
    manifest: dict[str, Any],
    updated_manifest: dict[str, Any],
    reason: str,
    *,
    skill_text: str,
    newline: str,
    staged: dict[Path, Path] | None = None,
) -> dict[str, Any]:
    """Publish a validated change; undo file and package changes on a failed save."""
    root = skill_dir.parent
    skill_dir = entry_path(root, skill_dir.name)
    original = _tracked_bytes(skill_dir)
    sequence = manifest.get("next_snapshot", 1)
    if type(sequence) is not int or sequence < 1:
        raise PersonalError(f"{manifest_path(skill_dir)}: invalid next_snapshot {sequence!r}")
    snapshot_id = f"snap-{sequence:04d}"
    snapshot_dir = protected_path(skill_dir, f"{SNAPSHOT_DIR}/{snapshot_id}")
    if snapshot_dir.exists():
        raise PersonalError(f"{snapshot_dir}: snapshot already exists")
    staged = staged or {}
    siblings: dict[str, str] = {}
    for target, payload in staged.items():
        expected = protected_path(root, validate_slug(target.name, label="sibling name"))
        if target != expected or target == skill_dir or target.exists():
            raise PersonalError(f"{target}: cannot install staged sibling")
        siblings[target.name] = package_digest(payload)
    entry: dict[str, Any] = {
        "id": snapshot_id,
        "reason": reason,
        "files": {rel: sha256_bytes(data) for rel, data in original.items() if data is not None},
        "absent": [rel for rel, data in original.items() if data is None],
        "siblings": siblings,
        "state": {
            key: copy.deepcopy(manifest[key]) for key in SNAPSHOT_STATE_KEYS if key in manifest
        },
    }
    snapshots = manifest.get("snapshots", [])
    if not isinstance(snapshots, list):
        raise PersonalError(f"{manifest_path(skill_dir)}: snapshots must be an array")
    updated_manifest["snapshots"] = [*snapshots, entry]
    updated_manifest["next_snapshot"] = sequence + 1
    present = snapshot_dir.parent.exists()
    snapshot_dir.mkdir(parents=True)
    installed: list[Path] = []
    written = False
    try:
        for relative, data in original.items():
            if data is not None:
                target = snapshot_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        if siblings:
            (snapshot_dir / "siblings.json").write_text(
                json.dumps(siblings, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
            )
        for target, payload in staged.items():
            payload.rename(target)
            installed.append(target)
        new_bytes = adapt_newlines(skill_text, newline).encode("utf-8")
        if new_bytes != original["SKILL.md"]:
            atomic_write_bytes(skill_dir / "SKILL.md", new_bytes)
            written = True
        save_manifest(skill_dir, updated_manifest)
    except Exception:
        if written:
            atomic_write_bytes(skill_dir / "SKILL.md", original["SKILL.md"])
        for target in reversed(installed):
            target.rename(staged[target])
        shutil.rmtree(snapshot_dir)
        if not present:
            snapshot_dir.parent.rmdir()
        raise
    return entry


def _snapshot_files(skill_dir: Path, entry: dict[str, Any]) -> tuple[Path, dict[str, bytes | None]]:
    snapshot_id = validate_slug(entry.get("id"), label="snapshot ID")
    snapshot_dir = protected_path(skill_dir, f"{SNAPSHOT_DIR}/{snapshot_id}")
    files = entry.get("files")
    absent = entry.get("absent")
    if (not isinstance(files, dict) or not isinstance(absent, list)
            or any(relative not in TRACKED_FILES for relative in [*files, *absent])
            or sorted([*files, *absent]) != sorted(TRACKED_FILES)
            or "SKILL.md" not in files):
        raise PersonalError(f"{snapshot_dir}: invalid snapshot file paths (expected {TRACKED_FILES})")
    restored: dict[str, bytes | None] = dict.fromkeys(absent)
    for relative, expected in files.items():
        source = protected_path(snapshot_dir, relative)
        if not source.is_file():
            raise PersonalError(f"{snapshot_dir}: snapshot {snapshot_id!r} is missing {relative!r}")
        data = source.read_bytes()
        if sha256_bytes(data) != expected:
            raise PersonalError(f"{source}: snapshot digest mismatch for {snapshot_id!r} ({relative})")
        restored[relative] = data
    return snapshot_dir, restored


def rollback_snapshot(
    skill_dir: Path,
    manifest: dict[str, Any],
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    if snapshot_id is not None:
        validate_slug(snapshot_id, label="snapshot ID")
    root = skill_dir.parent
    skill_dir = entry_path(root, skill_dir.name)
    snapshots = manifest.get("snapshots")
    if not isinstance(snapshots, list) or not snapshots:
        raise PersonalError(f"{manifest_path(skill_dir)}: no rollback snapshot available")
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
    retired: list[Path] = []
    restored: dict[str, bytes | None] = {}
    siblings: list[Path] = []
    for item in snapshots[selected_index:]:
        snapshot_dir, files = _snapshot_files(skill_dir, item)
        if not retired:
            restored = files
        retired.append(snapshot_dir)
        records = item.get("siblings", {})
        if not isinstance(records, dict):
            raise PersonalError(f"{snapshot_dir}: invalid snapshot siblings")
        sibling_receipt = protected_path(snapshot_dir, "siblings.json")
        if records or sibling_receipt.exists():
            if not sibling_receipt.is_file() or records != json.loads(read_text_file(sibling_receipt)):
                raise PersonalError(f"{sibling_receipt}: snapshot sibling records do not match")
        for name, expected in records.items():
            target = protected_path(root, validate_slug(name, label="sibling name"))
            if target == skill_dir or target in siblings or package_digest(target) != expected:
                raise PersonalError(f"{target}: snapshot sibling digest mismatch or invalid record")
            siblings.append(target)
    if siblings:
        from .graph import inspect_root

        removed = {path.name for path in siblings}
        retiring = removed | {skill_dir.name}
        for reference in inspect_root(root)["references"]:
            if reference["target"] in removed and reference["source"].split("/", 1)[0] not in retiring:
                raise PersonalError(
                    f"{root / reference['source']}: still needs snapshot sibling {reference['target']!r}"
                )
    state = entry.get("state")
    if not isinstance(state, dict) or not set(SNAPSHOT_STATE_KEYS[:-1]) <= state.keys():
        raise PersonalError(f"{retired[0]}: invalid snapshot state")
    updated_manifest = copy.deepcopy(manifest)
    for key in SNAPSHOT_STATE_KEYS:
        if key in state:
            updated_manifest[key] = copy.deepcopy(state[key])
        else:
            updated_manifest.pop(key, None)
    updated_manifest["snapshots"] = snapshots[:selected_index]
    updated_manifest.setdefault("rollbacks", []).append(
        {"snapshot_id": entry["id"], "reason": entry.get("reason", "")}
    )
    current = _tracked_bytes(skill_dir)
    changed = {rel: data for rel, data in restored.items() if data != current[rel]}
    moved: list[Path] = []
    with tempfile.TemporaryDirectory(prefix=".hoa-rollback-", dir=root) as staging:
        staging_root = Path(staging)
        try:
            for sibling in siblings:
                sibling.rename(staging_root / sibling.name)
                moved.append(sibling)
            _restore_files(skill_dir, changed)
            save_manifest(skill_dir, updated_manifest)
        except Exception:
            for sibling in reversed(moved):
                (staging_root / sibling.name).rename(sibling)
            _restore_files(skill_dir, {rel: current[rel] for rel in changed})
            raise
    for snapshot_dir in retired:
        shutil.rmtree(snapshot_dir)
    return {
        "snapshot": entry,
        "restored": sorted(rel for rel, data in restored.items() if data is not None),
        "removed_siblings": [path.name for path in siblings],
    }
