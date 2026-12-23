"""Personal skill file primitives: frontmatter, ownership blocks, manifests, snapshots."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

import yaml

from ..io import advisory_file_lock, atomic_write_bytes
from .markdown import Marker, section_span, structure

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
MUST_HOLD_HEADING = "must-hold rules"
PROTECTED_HEADING_RE = re.compile(
    r"\b(?:must|mandatory|required|rules?|safety|security|guard\w*|gates?|checks?|"
    r"verification|validation|ci|continuous integration|tests?|lint\w*|reviews?|"
    r"oracles?|approvals?|sign[- ]offs?|permission|authorization|preflight|constraints?|"
    r"stop|never|destructive)\b",
    re.IGNORECASE,
)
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


def _frontmatter_bounds(text: str, source: Path) -> tuple[int, int, int]:
    lines = StringIO(text, newline="")
    opening = lines.readline()
    if opening.removeprefix("\ufeff").strip() != "---":
        raise PersonalError(f"{source}: missing YAML frontmatter opening ---")
    start = end = len(opening)
    for line in lines:
        if line.strip() == "---":
            return start, end, end + len(line)
        end += len(line)
    raise PersonalError(f"{source}: missing YAML frontmatter closing ---")


def split_frontmatter(text: str, source: Path) -> tuple[dict[str, Any], str, str]:
    """Return (frontmatter mapping, raw frontmatter text, body) for a LF-normalized SKILL.md."""
    start, end, body = _frontmatter_bounds(text, source)
    frontmatter_text = normalize_newlines(text[start:end])
    try:
        data = yaml.safe_load(frontmatter_text)
    except yaml.YAMLError as error:
        raise PersonalError(f"{source}: invalid YAML frontmatter ({error})") from error
    if not isinstance(data, dict):
        raise PersonalError(f"{source}: frontmatter must be a YAML mapping")
    return data, frontmatter_text, normalize_newlines(text[body:])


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


def section_body(text: str, heading: str) -> str | None:
    bounds = section_span(text, heading)
    return text[bounds[0] : bounds[1]] if bounds is not None else None


def editable_structure(text: str, source: Path) -> list[Marker]:
    def reject_protected_heading(title: str, block: str) -> None:
        # A closed HTML example can contain source comments like '# run tests'.
        # Only the canonical instruction heading is ambiguous even there.
        protected = (
            " ".join(title.split()).casefold() == MUST_HOLD_HEADING
            if block == "literal_html"
            else PROTECTED_HEADING_RE.search(title)
        )
        if protected:
            context = {
                "literal_html": "an HTML block",
                "opaque_html": "an HTML block",
                "paragraph_open": "a paragraph",
                "fence": "a fenced code block",
                "code_block": "an indented code block",
            }[block]
            raise PersonalError(
                f"{source}: protected heading {title!r} is inside {context}; "
                "place the heading outside the block on its own line, separated by a blank line"
            )

    return structure(text, on_absorbed_heading=reject_protected_heading)


def _section_newline(text: str, body_start: int) -> str:
    # The heading's last physical line determines the inserted material's EOL.
    if body_start and text[body_start - 1] == "\n":
        return "\r\n" if text[body_start - 2 : body_start] == "\r\n" else "\n"
    if body_start and text[body_start - 1] == "\r":
        return "\r"
    return detect_newline(text)


def replace_section_body(text: str, heading: str, new_body: str, source: Path) -> str:
    bounds = section_span(text, heading)
    if bounds is None:
        raise PersonalError(f"{source}: target section {heading!r} not found")
    start, end = bounds
    newline = _section_newline(text, start)
    before, after = text[:start], text[end:]
    if not before.endswith(("\n", "\r")):
        before += newline
    block = (
        newline
        + adapt_newlines(normalize_newlines(new_body).strip("\n"), newline)
        + newline
    )
    if after and not after.startswith(("\n", "\r")):
        block += newline
    return before + block + after


def append_to_section(text: str, heading: str, addition: str, source: Path) -> str:
    bounds = section_span(text, heading)
    if bounds is None:
        raise PersonalError(f"{source}: target section {heading!r} not found")
    return append_section_body(text, addition, *bounds)


def append_section_body(text: str, addition: str, start: int, end: int) -> str:
    newline = _section_newline(text, start)
    insertion = start + len(text[start:end].rstrip("\r\n"))
    prefix = (
        newline
        if insertion == start and text[:start].endswith(("\n", "\r"))
        else newline * 2
    )
    # Keep any existing terminator intact, including a mixed or bare-CR one.
    # A following block needs a blank line or it can merge into the addition.
    eol = (
        2
        if text.startswith("\r\n", insertion)
        else int(text.startswith(("\n", "\r"), insertion))
    )
    resume = insertion + eol
    suffix = text[insertion:resume] or newline
    if end < len(text) and not text.startswith(("\n", "\r"), resume):
        suffix *= 2
    content = adapt_newlines(normalize_newlines(addition).strip("\n"), newline)
    return text[:insertion] + prefix + content + suffix + text[resume:]


def insert_block_in_section(
    text: str,
    heading: str,
    block_text: str,
    source: Path,
) -> str:
    # This caller passes a whole SKILL.md, not just its CommonMark body.
    _, _, offset = _frontmatter_bounds(text, source)
    body = text[offset:]
    bounds = section_span(body, heading, markers=editable_structure(body, source))
    if bounds is None:
        newline = _section_newline(text, len(text))
        return (
            text.rstrip("\r\n")
            + newline * 2
            + f"## {heading}"
            + newline * 2
            + adapt_newlines(block_text, newline)
            + newline
        )
    start, end = bounds
    return append_section_body(text, block_text, offset + start, offset + end)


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
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise PersonalError(f"{path}: unreadable manifest ({error})") from error
    return parse_manifest(raw, skill_dir)


def parse_manifest(raw: str, skill_dir: Path) -> dict[str, Any]:
    path = manifest_path(skill_dir)
    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as error:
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


def manifest_bytes(manifest: dict[str, Any]) -> bytes:
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return payload.encode("utf-8")


def save_manifest(skill_dir: Path, manifest: dict[str, Any]) -> None:
    atomic_write_bytes(manifest_path(skill_dir), manifest_bytes(manifest))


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


class _UnexpectedPycacheEntry(PersonalError):
    """The entry counts as package content rather than disposable bytecode."""


def validate_pycache_dir(directory: Path) -> None:
    """Ensure a skipped __pycache__ directory contains only regular .pyc/.pyo files."""
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink() or entry.is_junction():
            raise PersonalError(f"{entry}: linked path in skill package")
        if not entry.is_file() or entry.suffix not in (".pyc", ".pyo"):
            raise _UnexpectedPycacheEntry(
                f"{entry}: unexpected non-bytecode entry inside __pycache__"
            )


def _verify_sibling_digest(directory: Path, expected: str, *, label: Path) -> None:
    matched = False
    pycache_error: PersonalError | None = None
    try:
        matched = package_digest(directory, ignore_pycache=True) == expected
    except _UnexpectedPycacheEntry as err:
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
