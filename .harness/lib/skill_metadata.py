"""The curated skill catalog's YAML grammar, fields, and visibility rules."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from json import JSONDecoder
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, Node, ScalarNode

CATEGORIES = (
    "agent-equipment",
    "change-delivery",
    "practice-reflection",
    "repo-engineering",
    "research-writing",
    "verification",
)
AREAS = ("software-development", "work-management", "self-management")
TARGETS = ("runtime-agnostic", "repo-only", "claude-code", "codex", "opencode",
           "hermes", "pi", "kimi-code")
KINDS = ("controller", "stage", "mechanism", "entry")
HIDDEN_KEY = "disable-model-invocation"
FRONTMATTER_KEYS = frozenset(
    {"allowed-tools", "compatibility", "description", HIDDEN_KEY, "license", "metadata", "name"}
)
DESCRIPTION_MAX = 1024
VISIBLE_DESCRIPTION_MAX = 350

_STRING = "tag:yaml.org,2002:str"
_MAPPING = "tag:yaml.org,2002:map"
_REVISION_DECODER = JSONDecoder()
_LEGACY_INDEX = re.compile(r"<!--\s*index\s*:", re.IGNORECASE)
_EMPTY = MappingProxyType({})


def _frontmatter_span(
    text: str, *, allow_bom: bool = False, allow_trailing_whitespace: bool = False
) -> tuple[int, int]:
    start = int(allow_bom and text.startswith("\ufeff"))
    strip_chars = "\r\n \t" if allow_trailing_whitespace else "\r\n"
    lines = iter(text[start:].splitlines(keepends=True))
    opening = next(lines, "")
    if opening.rstrip(strip_chars) != "---":
        raise ValueError("missing frontmatter opening ---")
    offset = end = start + len(opening)
    for line in lines:
        if line.rstrip(strip_chars) == "---":
            return offset, end
        end += len(line)
    raise ValueError("missing frontmatter closing ---")


def extract_frontmatter(
    text: str, *, allow_bom: bool = False, allow_trailing_whitespace: bool = False
) -> str:
    """Return the exact text between frontmatter delimiters."""
    start, end = _frontmatter_span(
        text, allow_bom=allow_bom, allow_trailing_whitespace=allow_trailing_whitespace
    )
    return text[start:end]


class _StrictLoader(yaml.SafeLoader):
    def compose_node(self, parent: Node | None, index: object) -> Node | None:
        event = self.peek_event()
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None) is not None:
            raise yaml.YAMLError(f"YAML anchors and aliases are not allowed at {event.start_mark}")
        return super().compose_node(parent, index)


def _validate_keys(node: Node, location: str) -> None:
    if isinstance(node, MappingNode):
        keys = set()
        for key, value in node.value:
            if not isinstance(key, ScalarNode) or key.tag != _STRING or key.value == "<<":
                raise ValueError(f"ambiguous/merge key in {location}")
            if key.value in keys:
                raise ValueError(f"duplicate {location}.{key.value}")
            keys.add(key.value)
            child = key.value if location == "frontmatter" else f"{location}.{key.value}"
            _validate_keys(value, child)
    elif not isinstance(node, ScalarNode):
        for index, value in enumerate(node.value):
            _validate_keys(value, f"{location}[{index}]")


def _load_mapping(text: str, location: str) -> dict[str, Any]:
    loader = _StrictLoader(text)
    try:
        root = loader.get_single_node()
        if not isinstance(root, MappingNode) or root.tag != _MAPPING:
            raise ValueError(f"{location} must be a YAML mapping")
        _validate_keys(root, location)
        return loader.construct_document(root)
    finally:
        loader.dispose()


def _load_frontmatter(text: str, *, allow_retired_version: bool = False) -> dict[str, Any]:
    data = _load_mapping(text, "frontmatter")
    metadata = data.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be a YAML mapping")
    if not allow_retired_version and ("version" in data or "version" in metadata):
        raise ValueError("version is retired; use metadata.revision")
    return data


def parse_frontmatter(
    text: str, *, allow_bom: bool = False, allow_trailing_whitespace: bool = False
) -> tuple[str, Any]:
    """Extract and load frontmatter with the curated YAML grammar."""
    frontmatter = extract_frontmatter(
        text, allow_bom=allow_bom, allow_trailing_whitespace=allow_trailing_whitespace
    )
    return frontmatter, _load_frontmatter(frontmatter)


def _freeze(value: Any) -> Any:  # noqa: ANN401  JSON-shaped YAML in, read-only mirror out
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(map(_freeze, value))
    if isinstance(value, set):
        return frozenset(value)
    return value


def _string_fields(
    metadata: Mapping[str, Any], *, required: tuple[str, ...] = (), optional: tuple[str, ...]
) -> Mapping[str, str]:
    fields = {}
    for key in (*required, *optional):
        if key not in metadata:
            if key in required:
                raise ValueError(f"missing metadata.{key}")
            continue
        value = metadata[key]
        if not isinstance(value, str):
            raise ValueError(f"metadata.{key} must be a YAML string")
        fields[key] = value
    return MappingProxyType(fields)


def _revision(raw: str) -> int:
    try:
        revision, consumed = _REVISION_DECODER.raw_decode(raw)
    except (ValueError, RecursionError):
        revision, consumed = None, 0
    if type(revision) is not int or revision <= 0 or consumed != len(raw):
        raise ValueError(f"metadata.revision must be a positive integer string, got {raw!r}")
    return revision


def validate_axes(metadata: Mapping[str, str], source: Path) -> None:
    """Validate the catalog's shared axes, including library index entries."""
    for key, singular, allowed in (("areas", "area", AREAS), ("targets", "target", TARGETS)):
        for value in metadata[key].split(","):
            if value.strip() not in allowed:
                raise ValueError(f"unknown {singular} {value!r} in {source}")


def _catalog_fields(text: str, data: Mapping[str, Any], source: Path) -> Mapping[str, str]:
    if _LEGACY_INDEX.search(text):
        raise ValueError(f"legacy HTML index annotations are not allowed in {source}; "
                         "use frontmatter metadata.areas, metadata.targets, and metadata.revision")
    try:
        fields = _string_fields(data.get("metadata", {}), required=("revision", "areas", "targets"),
                                optional=("summary", "summary_zh"))
        _revision(fields["revision"])
    except ValueError as error:
        raise ValueError(f"{error} in {source}") from error
    validate_axes(fields, source)
    return fields


def historical_revision(text: str, source: Path) -> int:
    """Read a Git base blob, which may predate revision or still carry version."""
    try:
        frontmatter = extract_frontmatter(text, allow_bom=True, allow_trailing_whitespace=True)
        data = _load_frontmatter(frontmatter, allow_retired_version=True)
        revision = data.get("metadata", {}).get("revision", 0)
        if type(revision) is int and revision >= 0:
            return revision
        if isinstance(revision, str):
            return _revision(revision)
        raise ValueError(f"invalid historical metadata.revision {revision!r}")
    except (ValueError, yaml.YAMLError, RecursionError) as error:
        raise ValueError(f"{source}: {error}") from error


def _implicit_policy(source: Path) -> bool | None:
    path = source.parent / "agents" / "openai.yaml"
    if not path.is_file():
        return None
    try:
        data = _load_mapping(path.read_text(encoding="utf-8"), "openai.yaml")
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as error:
        raise ValueError(f"{path}: invalid YAML ({error})") from error
    policy = data.get("policy", {})
    if not isinstance(policy, dict):
        raise ValueError(f"{path}: policy must be a YAML mapping")
    key = "allow_implicit_invocation"
    implicit = policy.get(key)
    if key in policy and not isinstance(implicit, bool):
        raise ValueError(f"{path}: policy.{key} must be a boolean, got {implicit!r}")
    return implicit


def _visibility_findings(source: Path, hidden: bool, implicit: bool | None) -> tuple[str, ...]:
    if hidden and implicit is not False:
        return (f"{source}: {HIDDEN_KEY}: true needs agents/openai.yaml with "
                "policy.allow_implicit_invocation: false (Codex ignores the flag)",)
    if implicit is False and not hidden:
        return (f"{source}: agents/openai.yaml sets policy.allow_implicit_invocation: false; "
                f"add {HIDDEN_KEY}: true",)
    return ()


@dataclass(frozen=True)
class ParsedSkill:
    """Immutable snapshot of a skill and its independently validated metadata views."""

    path: Path
    raw_bytes: bytes = b""
    text: str = ""
    frontmatter_text: str | None = None
    frontmatter_span: tuple[int, int] | None = None  # Character offsets in text.
    data: Mapping[str, Any] = field(default_factory=lambda: _EMPTY)
    error: str | None = None
    catalog: Mapping[str, str] = field(default_factory=lambda: _EMPTY)
    catalog_error: str | None = None
    contract: Mapping[str, str] = field(default_factory=lambda: _EMPTY)
    contract_error: str | None = None
    hidden: bool = False
    implicit: bool | None = None
    policy_error: str | None = None

    def require_data(self) -> Mapping[str, Any]:
        if self.error is not None:
            raise ValueError(self.error)
        return self.data

    def require_catalog(self) -> Mapping[str, str]:
        if self.catalog_error is not None:
            raise ValueError(self.catalog_error)
        self.require_data()
        return self.catalog

    def require_contract(self) -> Mapping[str, str]:
        if self.contract_error is not None:
            raise ValueError(self.contract_error)
        self.require_data()
        return self.contract

    def findings(self) -> list[str]:
        if self.error is not None:
            return [self.error]
        source = self.path
        findings = [f"{source}: unsupported frontmatter key {key!r}; expected "
                    f"one of {', '.join(sorted(FRONTMATTER_KEYS))}"
                    for key in self.data if key not in FRONTMATTER_KEYS]
        for key in ("name", "description"):
            value = self.data.get(key)
            if not isinstance(value, str) or not value.strip():
                findings.append(f"{source}: {key} must be a non-empty string")
        name = self.data.get("name")
        if isinstance(name, str) and name != source.parent.name:
            findings.append(f"{source}: name {name!r} does not match directory {source.parent.name!r}")
        description = self.data.get("description")
        cap = DESCRIPTION_MAX if self.hidden else VISIBLE_DESCRIPTION_MAX
        if isinstance(description, str) and len(description) > cap:
            kind = "hidden" if self.hidden else "model-visible"
            findings.append(f"{source}: description is {len(description)} characters; "
                            f"cap for a {kind} skill is {cap}")
        hidden_flag = self.data.get(HIDDEN_KEY)
        if HIDDEN_KEY in self.data and not isinstance(hidden_flag, bool):
            findings.append(f"{source}: {HIDDEN_KEY} must be a YAML boolean, got {hidden_flag!r}")
        if self.policy_error is not None:
            findings.append(self.policy_error)
        else:
            findings.extend(_visibility_findings(source, self.hidden, self.implicit))
        if self.catalog_error is not None:
            findings.append(self.catalog_error)
        return findings


def _parse_skill(source: Path, raw: bytes) -> ParsedSkill:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        return ParsedSkill(source, raw, error=f"{source}: invalid UTF-8 ({error})")
    try:
        start, end = _frontmatter_span(text)
    except ValueError as error:
        catalog_error = None
        if _LEGACY_INDEX.search(text):
            try:
                _catalog_fields(text, _EMPTY, source)
            except ValueError as legacy_error:
                catalog_error = str(legacy_error)
        return ParsedSkill(source, raw, text, error=f"{source}: {error}", catalog_error=catalog_error)
    frontmatter = text[start:end]
    try:
        data = _load_frontmatter(frontmatter)
    except (ValueError, yaml.YAMLError, RecursionError) as error:
        return ParsedSkill(source, raw, text, frontmatter, (start, end),
                           error=f"{source}: invalid YAML frontmatter ({error})")
    catalog = contract = _EMPTY
    catalog_error = contract_error = policy_error = None
    implicit = None
    try:
        catalog = _catalog_fields(text, data, source)
    except ValueError as error:
        catalog_error = str(error)
    try:
        contract = _string_fields(data.get("metadata", {}), optional=("kind", "consumes", "produces"))
    except ValueError as error:
        contract_error = f"{error} in {source}"
    try:
        implicit = _implicit_policy(source)
    except ValueError as error:
        policy_error = str(error)
    return ParsedSkill(source, raw, text, frontmatter, (start, end), _freeze(data),
                       catalog=catalog, catalog_error=catalog_error, contract=contract,
                       contract_error=contract_error, hidden=data.get(HIDDEN_KEY) is True,
                       implicit=implicit, policy_error=policy_error)


def read_skill(source: Path, *, text: str | None = None) -> ParsedSkill:
    """Read one manifest (or supplied text) and validate its metadata once."""
    try:
        raw = source.read_bytes() if text is None else text.encode("utf-8")
    except OSError as error:
        return ParsedSkill(source, error=f"{source}: cannot read ({error})")
    return _parse_skill(source, raw)
