"""Personal skill file primitives: frontmatter, ownership blocks, manifests, snapshots."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..io import (
    advisory_file_lock,
    atomic_write_bytes,
    format_exception_with_notes,
    is_benign_cleanup_absence,
    path_entry_exists,
    remove_tree_readonly_safe,
    rename_with_retry,
)

DEFAULT_CAPABILITIES = (
    "core-design",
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
AUXILIARY_DIR_NAMES = frozenset({"scripts", "assets", "references", "tests", "agents"})
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$")
BLOCK_MARKER_RE = re.compile(r"<!--\s*hoa:block:(?:begin|end)\b")
BLOCK_RE = re.compile(
    r"<!--\s*hoa:block:begin\s+(?P<id>[a-z0-9-]+)\s+owner=(?P<owner>user|managed)\s+"
    r"sha256=(?P<sha>[0-9a-f]{64})\s*-->"
    r"\n(?P<body>.*?)"
    r"\n<!--\s*hoa:block:end\s+(?P=id)\s*-->",
    re.DOTALL,
)
BLOCK_OWNERS = {"capabilities": "managed", "triggers": "user", "preferences": "user"}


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
    if name in AUXILIARY_DIR_NAMES:
        raise PersonalError(
            f"invalid {label} {name!r}: reserved skill subdirectory name"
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
        if (
            current.is_symlink()
            or current.is_junction()
            or current.resolve() != expected
        ):
            raise PersonalError(
                f"{current}: linked path is not an isolated path under {root}"
            )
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


def split_frontmatter(text: str, source: Path) -> tuple[dict[str, Any], str, str]:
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
                raise PersonalError(
                    f"{source}: invalid YAML frontmatter ({error})"
                ) from error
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
        replacements.append(
            (block.start, block.end, render_block(block_id, owner, body))
        )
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
    before = "".join(lines[:body_start])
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


def read_openai_policy(
    path: Path, *, contents: bytes | None = None
) -> tuple[bool | None, str | None]:
    try:
        if contents is None:
            text = path.read_text(encoding="utf-8")
        else:
            text = contents.decode("utf-8")
        data = yaml.safe_load(text)
    except FileNotFoundError as error:
        if not (path.is_symlink() or path.is_junction()):
            return None, None
        return None, f"{path}: unreadable policy sidecar ({error})"
    except (OSError, yaml.YAMLError) as error:
        return None, f"{path}: invalid YAML ({error})"
    if not isinstance(data, dict):
        return None, f"{path}: expected a YAML mapping"
    if "policy" not in data:
        return None, None
    policy = data["policy"]
    if not isinstance(policy, dict):
        return None, f"{path}: policy must be a YAML mapping"
    if "allow_implicit_invocation" not in policy:
        return None, None
    value = policy["allow_implicit_invocation"]
    if not isinstance(value, bool):
        return None, (
            f"{path}: policy.allow_implicit_invocation must be a boolean, got {value!r}"
        )
    return value, None


def manifest_path(skill_dir: Path) -> Path:
    return skill_dir / MANIFEST_NAME


def is_snapshot_path(path: Path) -> bool:
    return any(part.casefold() == SNAPSHOT_DIR for part in path.parts)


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
    _validate_manifest_blocks(manifest.get("blocks"), f"{path}: manifest blocks")
    return manifest


def save_manifest(skill_dir: Path, manifest: dict[str, Any]) -> None:
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_bytes(manifest_path(skill_dir), payload.encode("utf-8"))


@contextmanager
def skill_writer_lock(root: Path, *, create: bool = False) -> Iterator[None]:
    """Serialize skill and sibling writes on the destination filesystem."""
    root = root.resolve()
    if create:
        root.mkdir(parents=True, exist_ok=True)
    if not root.is_dir():
        raise PersonalError(f"{root}: skills root does not exist or is not a directory")
    lock = protected_path(root, ".hoa-skill.lock")
    with advisory_file_lock(
        lock,
        on_lock_error=lambda error: PersonalError(
            f"cannot lock skills root {root}: {error}"
        ),
    ):
        yield


def verify_manifest(skill_dir: Path, expected: dict[str, Any]) -> None:
    if load_manifest(skill_dir) != expected:
        raise PersonalError(f"{skill_dir}: manifest changed since it was read")


def package_digest(
    directory: Path,
    *,
    replacements: dict[str, bytes] | None = None,
    ignored: tuple[str, ...] = (),
    ignore_pycache: bool = False,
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
        if ignore_pycache and path.name == "__pycache__" and path.is_dir():
            validate_pycache_dir(path)
            continue
        relative = path.relative_to(directory).as_posix()
        try:
            key = relative.encode("utf-8") + b"\0"
        except UnicodeEncodeError as err:
            raise PersonalError(
                f"{path}: non-UTF-8 path name in skill package"
            ) from err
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


def validate_pycache_dir(directory: Path) -> None:
    """Ensure a skipped __pycache__ directory contains only regular .pyc/.pyo files."""
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink() or entry.is_junction():
            raise PersonalError(f"{entry}: linked path in skill package")
        if not entry.is_file() or entry.suffix not in (".pyc", ".pyo"):
            raise PersonalError(
                f"{entry}: unexpected non-bytecode entry inside __pycache__"
            )


def _verify_sibling_digest(directory: Path, expected: str, *, label: Path) -> None:
    matched = False
    pycache_error: PersonalError | None = None
    try:
        matched = package_digest(directory, ignore_pycache=True) == expected
    except PersonalError as err:
        if "unexpected non-bytecode entry inside __pycache__" not in str(err):
            raise
        pycache_error = err
    if not matched and package_digest(directory) != expected:
        if pycache_error is not None:
            raise pycache_error
        raise PersonalError(
            f"{label}: snapshot sibling digest mismatch or invalid record"
        )


def _tracked_bytes(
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


def _restore_files(skill_dir: Path, files: dict[str, bytes | None]) -> None:
    for relative, data in files.items():
        path = skill_dir / relative
        if data is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write_bytes(path, data)


def _restore_files_if_changed(
    skill_dir: Path, files: dict[str, bytes | None]
) -> list[str]:
    """Best-effort restore tracked files whose on-disk state differs; return per-file errors."""
    errors: list[str] = []
    for relative, expected in files.items():
        path = skill_dir / relative
        try:
            if expected is None:
                if path_entry_exists(path):
                    path.unlink(missing_ok=True)
                continue
            try:
                if path.read_bytes() == expected:
                    continue
            except FileNotFoundError:
                pass
            atomic_write_bytes(path, expected)
        except BaseException as err:
            errors.append(f"files ({relative}): {err}")
    return errors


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


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and SHA256_RE.fullmatch(value) is not None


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


def _validate_manifest_blocks(blocks: object, where: str) -> None:
    if not isinstance(blocks, dict):
        raise PersonalError(f"{where} must be an object")
    if "capabilities" not in blocks:
        raise PersonalError(f"{where}.capabilities is required")
    for block_id, record in blocks.items():
        if (
            not isinstance(block_id, str)
            or not re.fullmatch(r"[a-z0-9-]+", block_id)
            or not isinstance(record, dict)
        ):
            raise PersonalError(f"{where}: invalid block entry {block_id!r}")
        owner = record.get("owner")
        if owner not in ("user", "managed") or owner != BLOCK_OWNERS.get(
            block_id, owner
        ):
            raise PersonalError(f"{where}.{block_id}.owner is invalid: {owner!r}")
        if not _is_sha256(record.get("sha256")):
            raise PersonalError(f"{where}.{block_id}.sha256 must be a SHA-256 digest")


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
    _validate_manifest_blocks(state["blocks"], f"{source}: snapshot state.blocks")
    active = state.get("active_proposals", [])
    if not isinstance(active, list) or not all(_is_sha256(digest) for digest in active):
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
            not _is_sha256(adoption.get("record_sha256"))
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


def commit_skill_change(
    skill_dir: Path,
    manifest: dict[str, Any],
    updated_manifest: dict[str, Any],
    reason: str,
    *,
    skill_text: str | None = None,
    newline: str = "\n",
    staged: dict[Path, Path] | None = None,
    evolution_files: dict[str, bytes | None] | None = None,
    expected_files: dict[str, bytes | None] | None = None,
) -> dict[str, Any]:
    """Publish a validated change under the caller's skills-root writer lock."""
    root = skill_dir.parent
    skill_dir = entry_path(root, skill_dir.name)
    _validate_manifest_blocks(
        updated_manifest.get("blocks"), f"{manifest_path(skill_dir)}: manifest blocks"
    )
    evolution = evolution_files is not None
    if skill_dir.exists() or not evolution:
        verify_manifest(skill_dir, manifest)
    original = _tracked_bytes(skill_dir, allow_inactive=evolution)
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
    present = snapshot_dir.parent.exists()
    created = []
    parent = skill_dir
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    changed = {rel: data for rel, data in candidate.items() if data != original[rel]}
    m_path = manifest_path(skill_dir)
    try:
        original_manifest_bytes: bytes | None = m_path.read_bytes()
    except FileNotFoundError:
        original_manifest_bytes = None
    snapshot_owned = False
    siblings_mutated = False
    files_mutated = False
    manifest_mutated = False
    try:
        try:
            snapshot_dir.mkdir(parents=True)
        except FileExistsError:
            raise
        else:
            snapshot_owned = True
        for relative, data in original.items():
            if data is not None:
                target = snapshot_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        manifest_backup = snapshot_dir / f"{MANIFEST_NAME}.precommit"
        if original_manifest_bytes is not None:
            manifest_backup.write_bytes(original_manifest_bytes)
        if siblings:
            (snapshot_dir / "siblings.json").write_text(
                json.dumps(siblings, sort_keys=True) + "\n",
                encoding="utf-8",
                newline="\n",
            )
        siblings_mutated = True
        for target, payload in staged.items():
            rename_with_retry(payload, target)
        files_mutated = True
        _restore_files(skill_dir, changed)
        manifest_mutated = True
        save_manifest(skill_dir, updated_manifest)
    except BaseException as exc:
        restore_errors: list[str] = []
        if manifest_mutated:
            try:
                if original_manifest_bytes is None:
                    m_path.unlink(missing_ok=True)
                else:
                    try:
                        unchanged = m_path.read_bytes() == original_manifest_bytes
                    except FileNotFoundError:
                        unchanged = False
                    if not unchanged:
                        atomic_write_bytes(m_path, original_manifest_bytes)
            except BaseException as err:
                restore_errors.append(f"manifest: {err}")
        if files_mutated:
            restore_errors.extend(
                _restore_files_if_changed(
                    skill_dir, {relative: original[relative] for relative in changed}
                )
            )
        if siblings_mutated:
            for target, payload in reversed(list(staged.items())):
                try:
                    if path_entry_exists(target) and not path_entry_exists(payload):
                        quarantine = snapshot_dir / ".quarantine"
                        quarantine.mkdir(exist_ok=True)
                        reverted = quarantine / target.name
                        rename_with_retry(target, reverted)
                        if (
                            package_digest(reverted, ignore_pycache=True)
                            != siblings[target.name]
                        ):
                            restore_errors.append(
                                f"sibling {target.name}: modified concurrently during commit; "
                                f"preserved at {reverted}"
                            )
                        else:
                            rename_with_retry(reverted, payload)
                except BaseException as err:
                    restore_errors.append(f"sibling {target.name}: {err}")
        if restore_errors:
            exc.add_note(
                f"commit recovery incomplete; preserved snapshot at {snapshot_dir} "
                f"({'; '.join(restore_errors)})"
            )
        else:
            if snapshot_owned:
                try:
                    shutil.rmtree(snapshot_dir)
                except FileNotFoundError:
                    pass
                except BaseException as err:
                    exc.add_note(
                        f"commit rolled back cleanly, but failed to remove temporary snapshot "
                        f"at {snapshot_dir}: {err}"
                    )
            elif not isinstance(exc, FileExistsError):
                # Ownership is uncertain when mkdir was interrupted before returning:
                # remove only if empty so an external process's data is never deleted.
                try:
                    snapshot_dir.rmdir()
                except FileNotFoundError:
                    pass
                except BaseException as err:
                    exc.add_note(
                        f"commit recovery could not remove snapshot directory "
                        f"{snapshot_dir}: {err}"
                    )
            if not present:
                try:
                    snapshot_dir.parent.rmdir()
                except OSError:
                    pass
                except BaseException as err:
                    exc.add_note(
                        f"commit recovery interrupted while removing empty snapshot parent "
                        f"{snapshot_dir.parent}: {err}"
                    )
            if (
                files_mutated
                and "agents/openai.yaml" in changed
                and original["agents/openai.yaml"] is None
                and skill_dir in created
            ):
                agents = skill_dir / "agents"
                try:
                    agents.rmdir()
                except OSError:
                    pass
                except BaseException as err:
                    exc.add_note(
                        f"commit recovery interrupted while removing empty agents directory "
                        f"{agents}: {err}"
                    )
            for directory in created:
                try:
                    directory.rmdir()
                except OSError:
                    pass
                except BaseException as err:
                    exc.add_note(
                        f"commit recovery interrupted while removing empty directory "
                        f"{directory}: {err}"
                    )
        raise
    try:
        manifest_backup.unlink(missing_ok=True)
    except OSError as err:
        return {**entry, "cleanup_warnings": [f"{manifest_backup}: {err}"]}
    except BaseException as exc:
        exc.add_note(
            f"commit already persisted to {skill_dir}, but post-commit cleanup of "
            f"{manifest_backup} was interrupted"
        )
        raise
    return entry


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
        if not _is_sha256(digest):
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
        if not _is_sha256(digest):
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
    files = _tracked_bytes(skill_dir, allow_inactive=True)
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


def rollback_snapshot(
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
    changed = {rel: data for rel, data in restored.items() if data != current[rel]}
    m_path = manifest_path(skill_dir)
    original_manifest_bytes = m_path.read_bytes()
    staging_root = Path(tempfile.mkdtemp(prefix=".hoa-rollback-", dir=root))
    siblings_mutated = False
    files_mutated = False
    manifest_mutated = False
    try:
        current_backup_dir = staging_root / ".current"
        current_backup_dir.mkdir()
        (current_backup_dir / MANIFEST_NAME).write_bytes(original_manifest_bytes)
        for rel, data in current.items():
            if data is not None:
                backup_file = current_backup_dir / rel
                backup_file.parent.mkdir(parents=True, exist_ok=True)
                backup_file.write_bytes(data)
        siblings_mutated = True
        for sibling in siblings:
            staged_sibling = staging_root / sibling.name
            rename_with_retry(sibling, staged_sibling)
            _verify_sibling_digest(
                staged_sibling, sibling_digests[sibling], label=sibling
            )
        files_mutated = True
        _restore_files(skill_dir, changed)
        manifest_mutated = True
        save_manifest(skill_dir, updated_manifest)
    except BaseException as exc:
        if not siblings_mutated:
            try:
                remove_tree_readonly_safe(staging_root)
            except BaseException as err:
                if not is_benign_cleanup_absence(err):
                    exc.add_note(
                        f"rollback aborted before mutations, but failed to remove temporary staging "
                        f"at {staging_root}: {format_exception_with_notes(err)}"
                    )
            raise
        restore_errors: list[str] = []
        if manifest_mutated:
            try:
                try:
                    unchanged = m_path.read_bytes() == original_manifest_bytes
                except FileNotFoundError:
                    unchanged = False
                if not unchanged:
                    atomic_write_bytes(m_path, original_manifest_bytes)
            except BaseException as err:
                restore_errors.append(f"manifest: {err}")
        for sibling in reversed(siblings):
            backup_path = staging_root / sibling.name
            try:
                if not path_entry_exists(backup_path):
                    continue
                if path_entry_exists(sibling):
                    restore_errors.append(
                        f"sibling {sibling.name}: target path already exists during restore"
                    )
                    continue
                rename_with_retry(backup_path, sibling)
            except BaseException as err:
                restore_errors.append(f"sibling {sibling.name}: {err}")
        if files_mutated:
            restore_errors.extend(
                _restore_files_if_changed(
                    skill_dir, {rel: current[rel] for rel in changed}
                )
            )
        if restore_errors:
            exc.add_note(
                f"rollback recovery incomplete; preserved staging backup at {staging_root} "
                f"({'; '.join(restore_errors)})"
            )
        else:
            try:
                remove_tree_readonly_safe(staging_root)
            except BaseException as err:
                if not is_benign_cleanup_absence(err):
                    exc.add_note(
                        f"rollback recovered cleanly, but failed to remove temporary staging "
                        f"at {staging_root}: {format_exception_with_notes(err)}"
                    )
        raise
    cleanup_warnings: list[str] = []
    preserve_staged_siblings = False
    try:
        for sibling in siblings:
            staged_sibling = staging_root / sibling.name
            try:
                if path_entry_exists(staged_sibling):
                    _verify_sibling_digest(
                        staged_sibling, sibling_digests[sibling], label=sibling
                    )
            except (PersonalError, OSError) as err:
                preserve_staged_siblings = True
                cleanup_warnings.append(
                    f"{staged_sibling}: unable to verify staged sibling before cleanup ({err}); "
                    f"preserved staging at {staging_root}"
                )
        if not preserve_staged_siblings:
            try:
                remove_tree_readonly_safe(staging_root)
            except OSError as err:
                if not is_benign_cleanup_absence(err):
                    cleanup_warnings.append(
                        f"{staging_root}: {format_exception_with_notes(err)}"
                    )
        for snapshot_dir in retired:
            try:
                shutil.rmtree(snapshot_dir)
            except OSError as err:
                cleanup_warnings.append(
                    f"{snapshot_dir}: {format_exception_with_notes(err)}"
                )
    except BaseException as exc:
        exc.add_note(
            f"rollback committed to {skill_dir}, but post-rollback cleanup was interrupted; "
            f"staging path {staging_root} or retired snapshots may remain partially cleaned"
        )
        raise
    result: dict[str, Any] = {
        "snapshot": entry,
        "restored": sorted(rel for rel, data in restored.items() if data is not None),
        "removed_siblings": [path.name for path in siblings],
    }
    if cleanup_warnings:
        result["cleanup_warnings"] = cleanup_warnings
    return result
