"""Personal skill file primitives: frontmatter, ownership blocks, and manifests."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

import yaml

from ..io import atomic_write_bytes
from ..markdown import Marker, section_span, structure
from ..markdown import normalize_newlines as normalize_newlines
from ..skill_rules import MUST_HOLD_HEADING, PROTECTED_HEADING_RE
from ..skill_rules import AUXILIARY_DIR_NAMES as AUXILIARY_DIR_NAMES
from ..skill_rules import SLUG_RE as SLUG_RE
from ..skill_rules import PersonalError as PersonalError
from ..skill_rules import validate_slug as validate_slug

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
SHA256_RE = re.compile(r"[0-9a-f]{64}")
ABSORBED_GATE_HEADINGS = frozenset({MUST_HOLD_HEADING, "verification gate"})
BLOCK_MARKER_RE = re.compile(r"<!--\s*hoa:block:(?:begin|end)\b")
BLOCK_RE = re.compile(
    r"<!--\s*hoa:block:begin\s+(?P<id>[a-z0-9-]+)\s+owner=(?P<owner>user|managed)\s+"
    r"sha256=(?P<sha>[0-9a-f]{64})\s*-->"
    r"\n(?P<body>.*?)"
    r"\n<!--\s*hoa:block:end\s+(?P=id)\s*-->",
    re.DOTALL,
)
BLOCK_OWNERS = {"capabilities": "managed", "triggers": "user", "preferences": "user"}


@dataclass(frozen=True)
class Block:
    id: str
    owner: str
    marker_sha: str
    body: str
    start: int
    end: int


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


class _FrontmatterLoader(yaml.SafeLoader):
    def compose_node(self, parent: yaml.Node | None, index: object) -> yaml.Node | None:
        event = self.peek_event()
        if (
            isinstance(event, yaml.AliasEvent)
            or getattr(event, "anchor", None) is not None
        ):
            raise yaml.YAMLError(
                f"YAML anchors and aliases are not allowed at {event.start_mark}"
            )
        return super().compose_node(parent, index)

    def compose_mapping_node(self, anchor: str | None) -> yaml.MappingNode:
        node = super().compose_mapping_node(anchor)
        keys = set()
        for key, _ in node.value:
            if (
                not isinstance(key, yaml.ScalarNode)
                or key.tag != "tag:yaml.org,2002:str"
                or key.value == "<<"
            ):
                raise yaml.YAMLError(f"ambiguous/merge key at {key.start_mark}")
            if key.value in keys:
                raise yaml.YAMLError(
                    f"duplicate YAML key {key.value!r} at {key.start_mark}"
                )
            keys.add(key.value)
        return node


def split_frontmatter(text: str, source: Path) -> tuple[dict[str, Any], str, str]:
    """Return (frontmatter mapping, raw frontmatter text, body) for a LF-normalized SKILL.md."""
    start, end, body = _frontmatter_bounds(text, source)
    frontmatter_text = normalize_newlines(text[start:end])
    try:
        data = yaml.load(frontmatter_text, Loader=_FrontmatterLoader)
    except (yaml.YAMLError, RecursionError) as error:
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


def replace_block_body(
    body: str, block: Block, updated: str
) -> tuple[str, dict[str, str]]:
    """Replace one block's body and hash token, keeping its original ownership markers."""
    marker = BLOCK_RE.match(body, block.start)
    assert marker is not None  # parse_blocks found this same span.
    digest = sha256_text(updated)
    return (
        body[: marker.start("sha")]
        + digest
        + body[marker.end("sha") : marker.start("body")]
        + updated
        + body[marker.end("body") :],
        {"owner": block.owner, "sha256": digest},
    )


def section_body(text: str, heading: str) -> str | None:
    bounds = section_span(text, heading)
    return text[bounds[0] : bounds[1]] if bounds is not None else None


def editable_structure(text: str, source: Path) -> list[Marker]:
    def reject_protected_heading(title: str, block: str) -> None:
        # A non-heading token may contain arbitrary text. Only these named gate
        # sections are ambiguous there; actual headings still use full gate policy.
        if " ".join(title.casefold().split()) in ABSORBED_GATE_HEADINGS:
            context = {
                "html_block": "an HTML block",
                "paragraph_open": "a paragraph",
                "code_block": "an indented code block",
            }[block]
            raise PersonalError(
                f"{source}: protected heading {title!r} is inside {context}; "
                "place the heading outside the block on its own line, separated by a blank line"
            )

    return structure(text, on_absorbed_heading=reject_protected_heading)


def protected_structure(text: str, source: Path) -> list[tuple[str, str]]:
    """Capture headings and gate bodies; neither may change during a proposal."""
    markers = editable_structure(text, source)
    result = []
    for index, marker in enumerate(markers):
        gate = ""
        if marker.kind == "heading" and PROTECTED_HEADING_RE.search(marker.title):
            end = next(
                (
                    following.start
                    for following in markers[index + 1 :]
                    if following.kind == "heading"
                    and following.level <= marker.level
                    and following.nesting <= marker.nesting
                ),
                len(text),
            )
            gate = text[marker.end : end]
        # Appending at EOF may terminate the last marker's line without changing the block.
        source_text = (
            text[marker.start : marker.end].removesuffix("\n").removesuffix("\r")
        )
        result.append((source_text, gate))
    return result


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
    validate_manifest_blocks(manifest.get("blocks"), f"{path}: manifest blocks")
    return manifest


def manifest_bytes(manifest: dict[str, Any]) -> bytes:
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return payload.encode("utf-8")


def save_manifest(skill_dir: Path, manifest: dict[str, Any]) -> None:
    atomic_write_bytes(manifest_path(skill_dir), manifest_bytes(manifest))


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


class UnexpectedPycacheEntry(PersonalError):
    """The entry counts as package content rather than disposable bytecode."""


def validate_pycache_dir(directory: Path) -> None:
    """Ensure a skipped __pycache__ directory contains only regular .pyc/.pyo files."""
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink() or entry.is_junction():
            raise PersonalError(f"{entry}: linked path in skill package")
        if not entry.is_file() or entry.suffix not in (".pyc", ".pyo"):
            raise UnexpectedPycacheEntry(
                f"{entry}: unexpected non-bytecode entry inside __pycache__"
            )


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and SHA256_RE.fullmatch(value) is not None


def validate_manifest_blocks(blocks: object, where: str) -> None:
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
        if not is_sha256(record.get("sha256")):
            raise PersonalError(f"{where}.{block_id}.sha256 must be a SHA-256 digest")
