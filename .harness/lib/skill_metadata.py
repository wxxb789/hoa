"""Read custom-skill catalog metadata from SKILL.md YAML frontmatter.

PyYAML supplies the parsed nodes, so duplicate, merge and aliased keys are
rejected instead of silently resolved. Install dependencies with `uv sync`.
"""
from __future__ import annotations

from json import JSONDecoder
from pathlib import Path
from typing import Any

import yaml
from yaml.nodes import MappingNode, ScalarNode

STRING = "tag:yaml.org,2002:str"
MAPPING = "tag:yaml.org,2002:map"
_REVISION_DECODER = JSONDecoder()


def extract_frontmatter(
    text: str,
    *,
    allow_bom: bool = False,
    allow_trailing_whitespace: bool = False,
) -> str:
    """Return raw YAML frontmatter between opening and closing `---` lines.

    Raises ValueError('missing frontmatter opening ---') or
    ValueError('missing frontmatter closing ---') on malformed delimiters.
    """
    if allow_bom and text.startswith("\ufeff"):
        text = text[1:]
    strip_chars = "\r\n \t" if allow_trailing_whitespace else "\r\n"
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip(strip_chars) != "---":
        raise ValueError("missing frontmatter opening ---")
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip(strip_chars) == "---":
            return "".join(lines[1:index])
    raise ValueError("missing frontmatter closing ---")


def parse_frontmatter(
    text: str,
    *,
    allow_bom: bool = False,
    allow_trailing_whitespace: bool = False,
) -> tuple[str, Any]:
    """Extract and safe-load YAML frontmatter as (frontmatter_text, parsed_data)."""
    frontmatter = extract_frontmatter(
        text, allow_bom=allow_bom, allow_trailing_whitespace=allow_trailing_whitespace
    )
    return frontmatter, yaml.safe_load(frontmatter)


def _frontmatter(text: str, source: Path) -> tuple[str, int]:
    start = 1 if text.startswith("\ufeff") else 0
    lines = text[start:].splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        raise ValueError(f"missing YAML frontmatter in {source}")
    offset = start + len(lines[0])
    end = offset
    for line in lines[1:]:
        if line.rstrip() == "---":
            return text[offset:end], offset
        end += len(line)
    raise ValueError(f"unterminated YAML frontmatter in {source}")


def _mapping(node, location: str, source: Path) -> dict:
    if not isinstance(node, MappingNode) or node.tag != MAPPING:
        raise ValueError(f"{location} must be a YAML mapping in {source}")
    fields = {}
    previous = -1
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.tag != STRING or key.value == "<<":
            raise ValueError(f"ambiguous/merge key in {location} in {source}")
        if key.value in fields:
            raise ValueError(f"duplicate {location}.{key.value} in {source}")
        if key.start_mark.index < previous:
            raise ValueError(f"aliased key in {location} in {source}")
        previous = key.end_mark.index
        fields[key.value] = (key, value)
    return fields


def _value(mapping, fields: dict, key: str, location: str, source: Path):
    if key not in fields:
        raise ValueError(f"missing {location}.{key} in {source}")
    key_node, value = fields[key]
    position = next(i for i, (candidate, _) in enumerate(mapping.value)
                    if candidate is key_node)
    limit = (mapping.value[position + 1][0].start_mark.index
             if position + 1 < len(mapping.value) else mapping.end_mark.index)
    if value.start_mark.index < key_node.end_mark.index or value.end_mark.index > limit:
        raise ValueError(f"aliased {location}.{key} is not editable in {source}")
    return key_node, value


def catalog_metadata(text: str, source: Path) -> dict[str, str]:
    """Read the custom catalog fields, preserving CSV scalar values verbatim."""
    frontmatter, _ = _frontmatter(text, source)
    try:
        root = yaml.compose(frontmatter, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise ValueError(f"invalid YAML frontmatter in {source}: {error}") from error
    fields = _mapping(root, "frontmatter", source)
    _, metadata = _value(root, fields, "metadata", "frontmatter", source)
    metadata_fields = _mapping(metadata, "metadata", source)
    if "version" in fields or "version" in metadata_fields:
        raise ValueError(f"version is retired; "
                         f"use metadata.revision in {source}")
    values = {}
    for key in ("revision", "areas", "targets", "summary", "summary_zh"):
        if key in ("summary", "summary_zh") and key not in metadata_fields:
            continue
        _, value = _value(metadata, metadata_fields, key, "metadata", source)
        if not isinstance(value, ScalarNode) or value.tag != STRING:
            raise ValueError(f"metadata.{key} must be a YAML string in {source}")
        values[key] = value.value
    raw_revision = values["revision"]
    try:
        # A standalone JSON integer has the catalog's decimal spelling. Require
        # the parser to consume the whole YAML string, including any suffix.
        revision, consumed = _REVISION_DECODER.raw_decode(raw_revision)
    except (ValueError, RecursionError):
        revision, consumed = None, 0
    if type(revision) is not int or revision <= 0 or consumed != len(raw_revision):
        raise ValueError(f"metadata.revision must be a positive integer string, "
                         f"got {raw_revision!r} in {source}")
    return values
