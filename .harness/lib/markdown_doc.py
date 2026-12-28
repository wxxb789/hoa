"""Markdown citations with source line numbers, shared by the link checks.

`check_skill_links` and `check_doc_hygiene` read the same facts out of a document: link and
image destinations, link reference definitions, inline code spans, and fenced or indented
code, each with its 1-based source line. This module parses once with CommonMark plus tables
and returns those facts; each check keeps only its own rules.

Destinations are returned raw, before markdown-it's URL normalization: `check_doc_hygiene`
reports the target as written. A check that wants markdown-it's normalized form calls
`normalize_link`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.common.normalize_url import normalizeLink as normalize_link
from markdown_it.rules_inline import StateInline
from markdown_it.token import Token

type _InlineRule = Callable[[StateInline, bool], bool]

__all__ = ["CodeBlock", "Document", "normalize_link", "parse"]

# Inline rules whose tokens need their source offset for line numbers.
_OFFSET_RULES = ("backticks", "link", "image", "autolink")


@dataclass(frozen=True)
class CodeBlock:
    """A fenced or indented code block; `line` is the line of its first content line."""

    line: int
    text: str
    # The fence's first info word, casefolded; empty for indented code and bare fences.
    dialect: str


@dataclass(frozen=True)
class Document:
    """Citations of one Markdown source; each entry is (1-based line, value)."""

    # Inline link and autolink destinations, including links in image descriptions.
    links: tuple[tuple[int, str], ...]
    # Image sources, including images nested in an image description.
    images: tuple[tuple[int, str], ...]
    # Link reference definitions, used or not, duplicate labels included.
    references: tuple[tuple[int, str], ...]
    # Inline code spans; a span that wraps is reported at its first line.
    code_spans: tuple[tuple[int, str], ...]
    code_blocks: tuple[CodeBlock, ...]


def _record_offsets(rule_fn: _InlineRule) -> _InlineRule:
    def wrapped(state: StateInline, silent: bool) -> bool:
        start = state.pos
        before = len(state.tokens)
        ok = rule_fn(state, silent)
        if ok and not silent:
            for token in state.tokens[before:]:
                token.meta.setdefault("src_pos", start)
        return ok

    return wrapped


def _parser() -> MarkdownIt:
    md = MarkdownIt("commonmark").enable("table")
    md.normalizeLink = lambda url: url
    for rule in md.inline.ruler.__rules__:
        if rule.name in _OFFSET_RULES:
            rule.fn = _record_offsets(rule.fn)
    md.inline.ruler.__cache__ = None
    return md


_MD = _parser()


class _Collector:
    def __init__(self) -> None:
        self.links: list[tuple[int, str]] = []
        self.images: list[tuple[int, str]] = []
        self.code_spans: list[tuple[int, str]] = []

    def walk(self, children: Sequence[Token], base: int, raw: str) -> None:
        """Visit inline tokens; `raw` is the source their offsets index, starting at `base`."""
        for child in children:
            pos = child.meta.get("src_pos")
            line = base + (raw.count("\n", 0, pos) if isinstance(pos, int) else 0)
            if child.type == "code_inline":
                self.code_spans.append((line, child.content))
            elif child.type == "link_open":
                self.links.append((line, str(child.attrGet("href") or "")))
            elif child.type == "image":
                self.images.append((line, str(child.attrGet("src") or "")))
            if child.children:
                self.walk(child.children, line, child.content or "")


def _definitions(env: dict) -> list[tuple[int, str]]:
    references = env.get("references")
    duplicates = env.get("duplicate_refs")
    found: list[tuple[int, str]] = []
    for ref in [
        *(references.values() if isinstance(references, dict) else ()),
        *(duplicates if isinstance(duplicates, list) else ()),
    ]:
        if isinstance(ref, dict):
            ref_map = ref.get("map")
            line = ref_map[0] + 1 if isinstance(ref_map, list) and ref_map else 1
            found.append((line, str(ref.get("href") or "")))
    return found


def parse(text: str) -> Document:
    """Parse Markdown source into its citations, in source order."""
    env: dict = {}
    inline = _Collector()
    blocks: list[CodeBlock] = []
    for token in _MD.parse(text, env):
        if token.type == "fence":
            info = (token.info or "").strip().split(None, 1)
            dialect = info[0].casefold() if info else ""
            first = token.map[0] + 2 if token.map else 1
            blocks.append(CodeBlock(first, token.content, dialect))
        elif token.type == "code_block":
            first = token.map[0] + 1 if token.map else 1
            blocks.append(CodeBlock(first, token.content, ""))
        elif token.type == "inline" and token.children:
            base = token.map[0] + 1 if token.map else 1
            inline.walk(token.children, base, token.content or "")
    return Document(
        links=tuple(inline.links),
        images=tuple(inline.images),
        references=tuple(_definitions(env)),
        code_spans=tuple(inline.code_spans),
        code_blocks=tuple(blocks),
    )
