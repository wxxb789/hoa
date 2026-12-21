"""Personal skill file primitives: frontmatter, ownership blocks, manifests, snapshots."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import copy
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
    normalized = normalize_newlines(body).strip("\n")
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


def create_snapshot(skill_dir: Path, manifest: dict[str, Any], reason: str) -> dict[str, Any]:
    sequence = int(manifest.get("next_snapshot", 1))
    snapshot_id = f"snap-{sequence:04d}"
    manifest["next_snapshot"] = sequence + 1
    snapshot_dir = skill_dir / SNAPSHOT_DIR / snapshot_id
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}
    absent: list[str] = []
    for relative in TRACKED_FILES:
        source = skill_dir / relative
        if source.is_file():
            data = source.read_bytes()
            target = snapshot_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            files[relative] = sha256_bytes(data)
        else:
            absent.append(relative)
    entry = {
        "id": snapshot_id,
        "reason": reason,
        "files": files,
        "absent": absent,
        "state": {
            "base_refs": copy.deepcopy(manifest.get("base_refs", [])),
            "triggers": copy.deepcopy(manifest.get("triggers", [])),
            "preferences": copy.deepcopy(manifest.get("preferences", [])),
            "blocks": copy.deepcopy(manifest.get("blocks", {})),
        },
    }
    manifest.setdefault("snapshots", []).append(entry)
    return entry


def rollback_snapshot(
    skill_dir: Path,
    manifest: dict[str, Any],
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    snapshots = manifest.get("snapshots")
    if not isinstance(snapshots, list) or not snapshots:
        raise PersonalError(f"{manifest_path(skill_dir)}: no rollback snapshot available")
    selected_index = len(snapshots) - 1
    if snapshot_id is not None:
        for index, entry in enumerate(snapshots):
            if isinstance(entry, dict) and entry.get("id") == snapshot_id:
                selected_index = index
                break
        else:
            raise PersonalError(
                f"{manifest_path(skill_dir)}: unknown snapshot {snapshot_id!r}"
            )
    entry = snapshots.pop(selected_index)
    snapshot_dir = skill_dir / SNAPSHOT_DIR / str(entry["id"])
    restored: list[str] = []
    files = entry.get("files", {})
    if not isinstance(files, dict):
        raise PersonalError(f"{manifest_path(skill_dir)}: malformed snapshot {entry.get('id')!r}")
    for relative, expected in files.items():
        source = snapshot_dir / relative
        if not source.is_file():
            raise PersonalError(
                f"{snapshot_dir}: snapshot {entry['id']!r} is missing {relative!r}"
            )
        data = source.read_bytes()
        if sha256_bytes(data) != expected:
            raise PersonalError(
                f"{source}: snapshot digest mismatch for {entry['id']!r} ({relative})"
            )
        write_path = skill_dir / relative
        atomic_write_bytes(write_path, data)
        restored.append(relative)
    for relative in entry.get("absent", []):
        target = skill_dir / relative
        if target.exists():
            target.unlink()
    state = entry.get("state")
    if isinstance(state, dict):
        for key in ("base_refs", "triggers", "preferences", "blocks"):
            if key in state:
                manifest[key] = copy.deepcopy(state[key])
    shutil.rmtree(snapshot_dir, ignore_errors=True)
    manifest.setdefault("rollbacks", []).append(
        {"snapshot_id": entry["id"], "reason": entry.get("reason", "")}
    )
    return {"snapshot": entry, "restored": sorted(restored)}
