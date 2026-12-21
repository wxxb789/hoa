"""Conservative, exact editing for explicit skill proposal actions."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .proposal import PROTECTED_HEADING_RE, STRUCTURE_RE, _proposed_text, _structure
from .skillfile import (
    BLOCK_OWNERS,
    BLOCK_RE,
    HEADING_RE,
    Block,
    PersonalError,
    parse_blocks,
    section_body,
    sha256_text,
    split_frontmatter,
)

_GATE_TEXT = re.compile(
    r"\b(?:must|shall|never|cannot|always|only|unless|until|before|without|if|otherwise|"
    r"require\w*|need\w*|enforce\w*|confirm\w*|ensure\w*|ask|stop|fail\w*|refuse\w*|"
    r"no|not|forbid\w*|prevent\w*|safety|security|secret\w*|credential\w*|risk\w*|"
    r"permission\w*|authori[sz]\w*|approv\w*|consent|review\w*|verif\w*|validat\w*|"
    r"test\w*|check\w*|lint\w*|ci|continuous integration|oracles?|sign[- ]offs?|"
    r"audit\w*|scan\w*|diagnos\w*|inspect\w*|"
    r"gates?|polic\w*|rules?|delet\w*|publish\w*|writ\w*|"
    r"merge\w*|deploy\w*|push\w*|remov\w*|production|external|destruct\w*|side.effect\w*)\b",
    re.IGNORECASE,
)
_ELIGIBLE_SECTIONS = frozenset(
    {"preferences", "triggers", "notes", "examples", "background"}
)
_PLAIN_LINE = re.compile(r"(?:- )?[\w][\w ,.!?;:'’/()\-]*\Z")
_PREFERENCE_TEXT = re.compile(
    r"(?:(?:Report|Summarize|List|Describe|Present|Format|Group|Organize) "
    r"[\w ,.!?;:'’/()\-]+|(?:Prefer|Use) (?:concise|short|detailed|plain|Markdown|"
    r"English|bullet|numbered|a table|tables|headings)[\w ,.!?;:'’/()\-]*)\Z",
    re.IGNORECASE,
)


def _eligible_removal(text: str, section: str, path: Path) -> None:
    if section.casefold() not in _ELIGIBLE_SECTIONS:
        raise PersonalError(f"{path}: cannot safely remove instructions in {section!r}")
    for line in text.splitlines():
        if not line:
            continue
        if (
            _GATE_TEXT.search(line)
            or not _PLAIN_LINE.fullmatch(line)
            or (
                section.casefold() != "triggers"
                and not _PREFERENCE_TEXT.fullmatch(line.removeprefix("- "))
            )
        ):
            raise PersonalError(
                f"{path}: target contains protected or unclassified instructions"
            )


def _section_span(body: str, name: str, path: Path) -> tuple[int, int]:
    markers = list(STRUCTURE_RE.finditer(body))
    hits = [m for m in markers if m["atx"] and m["title"].strip() == name]
    if len(hits) != 1:
        raise PersonalError(
            f"{path}: target section {name!r} must match exactly one heading"
        )
    heading = hits[0]
    heading_start = body.rfind("\n", 0, heading.start()) + 1
    if HEADING_RE.fullmatch(body[heading_start : heading.end()]) is None:
        raise PersonalError(
            f"{path}: target heading {name!r} must be an ordinary Markdown heading"
        )
    start = heading.end() + (body[heading.end() : heading.end() + 1] == "\n")
    end = next(
        (m.start() for m in markers if m.start() >= start and m is not heading),
        len(body),
    )
    return start, end


def _append(body: str, start: int, end: int, markdown: str) -> str:
    insertion = start + len(body[start:end].rstrip("\n"))
    prefix = "\n\n" if insertion > start or not body[:start].endswith("\n") else "\n"
    tail = body[insertion:]
    suffix = "\n" if not tail or not tail.startswith("\n") else ""
    return body[:insertion] + prefix + markdown.strip("\n") + suffix + tail


def _replace_block_body(
    body: str, block: Block, updated: str
) -> tuple[str, dict[str, str]]:
    marker = BLOCK_RE.match(body, block.start)
    assert marker is not None
    digest = sha256_text(updated)
    return (
        body[: marker.start("sha")]
        + digest
        + body[marker.end("sha") : marker.start("body")]
        + updated
        + body[marker.end("body") :],
        {"owner": block.owner, "sha256": digest},
    )


def _replace_exact(
    body: str,
    start: int,
    end: int,
    section: str,
    target: str,
    replacement: str,
    blocks: dict[str, Block],
    path: Path,
) -> tuple[str, dict[str, dict[str, str]]]:
    _eligible_removal(target, section, path)
    needle = re.escape(target.removesuffix("\n"))
    matches = list(re.finditer(rf"(?m)^{needle}$", body[start:end]))
    if len(matches) != 1:
        raise PersonalError(
            f"{path}: exact target Markdown must occur once as complete lines in {section!r}"
        )
    left, right = (start + offset for offset in matches[0].span())
    if target.endswith("\n") and body[right : right + 1] != "\n":
        raise PersonalError(f"{path}: exact target Markdown line ending does not match")
    if body[right : right + 1] == "\n" and body[right + 1 : right + 2] in (" ", "\t"):
        raise PersonalError(
            f"{path}: target has an indented continuation that must remain attached"
        )
    for block in blocks.values():
        if left >= block.end or right <= block.start:
            continue
        marker = BLOCK_RE.match(body, block.start)
        assert marker is not None
        begin, finish = marker.span("body")
        if block.owner != "user" or left < begin or right > finish:
            raise PersonalError(
                f"{path}: cannot edit managed content or cross ownership markers"
            )
        if not replacement:
            if right < finish:
                right += 1
            elif left > begin:
                left -= 1
        updated = body[begin:left] + replacement + body[right:finish]
        edited, block_record = _replace_block_body(body, block, updated)
        return edited, {block.id: block_record}
    if not replacement and body[right : right + 1] == "\n":
        right += 1
    return body[:left] + replacement + body[right:], {}


def edit_markdown(
    record: dict[str, Any], text: str, path: Path, manifest: dict[str, Any]
) -> tuple[str, dict[str, dict[str, str]], dict[str, str]]:
    _, _, body = split_frontmatter(text, path)
    blocks = parse_blocks(body, path)
    for block in blocks.values():
        if block.owner != BLOCK_OWNERS.get(block.id, block.owner):
            raise PersonalError(f"{path}: invalid ownership for block {block.id!r}")
    action = record.get("action")
    section = record["target_section"]
    if action is None:
        updated, block_changes, placement = _proposed_text(
            record,
            body,
            blocks=blocks,
            skill_md=path,
            manifest=manifest,
            adopt_user_blocks=False,
        )
        if placement["mode"] == "replace" and updated != body:
            old = section_body(body, section) or ""
            if old.strip():
                raise PersonalError(
                    f"{path}: use action 'replace' with exact target_markdown for existing content"
                )
    elif action == "promote_to_check":
        return text, {}, {"mode": "check"}
    else:
        if PROTECTED_HEADING_RE.search(section):
            raise PersonalError(
                f"{path}: cannot edit protected gate section {section!r}"
            )
        start, end = _section_span(body, section, path)
        markdown = record["proposed_markdown"]
        if action == "add":
            updated, block_changes, placement = (
                _append(body, start, end, markdown),
                {},
                {"mode": "append"},
            )
        else:
            target = record["target_markdown"] if action == "replace" else markdown
            replacement = markdown.strip("\n") if action == "replace" else ""
            if replacement:
                _eligible_removal(replacement, section, path)
            updated, block_changes = _replace_exact(
                body, start, end, section, target, replacement, blocks, path
            )
            placement = {"mode": action}
    if _structure(updated, protect_checks=True) != _structure(
        body, protect_checks=True
    ):
        raise PersonalError(
            f"{path}: proposal changes headings or protected gate content"
        )
    parse_blocks(updated, path)
    return text[: len(text) - len(body)] + updated, block_changes, placement
