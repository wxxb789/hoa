"""Map parsed CommonMark structure back to the original source."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from html.parser import HTMLParser
from io import StringIO


@dataclass(frozen=True)
class Marker:
    kind: str
    start: int
    end: int
    nesting: int
    title: str = ""
    level: int = 0


@cache
def _parser():
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark")


class _LiteralHTML(HTMLParser):
    """Recognize explicitly closed raw-text, preformatted, and comment examples."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tag = None
        self.closed = False

    def handle_starttag(self, tag, attrs):
        if self.tag is None:
            self.tag = tag

    def handle_endtag(self, tag):
        if tag == self.tag and tag in {"script", "style", "textarea", "pre"}:
            self.closed = True

    def handle_comment(self, data):
        if self.tag is None:
            self.tag = "comment"
            self.closed = True


def _absorbed_headings(parser, content: str):
    previous = ""
    for line in StringIO(content, newline=""):
        current = line.lstrip(" \t")
        if "#" in current:
            tokens = parser.parse(current)
            for index, token in enumerate(tokens):
                if token.type == "heading_open":
                    yield tokens[index + 1].content
        if previous and current.startswith(("-", "=")):
            tokens = parser.parse(previous + current)
            for index, token in enumerate(tokens):
                if token.type == "heading_open" and not token.markup.startswith("#"):
                    yield tokens[index + 1].content
        previous = current


def structure(
    text: str, *, on_absorbed_heading: Callable[[str, str], None] | None = None
) -> list[Marker]:
    """Use block token maps, not rendered Markdown or normalized string offsets."""
    offsets = [0]
    for line in StringIO(text, newline=""):
        offsets.append(offsets[-1] + len(line))
    parser = _parser()
    tokens = parser.parse(text)
    markers = []
    for index, token in enumerate(tokens):
        if token.map is None:
            continue
        start, end = (offsets[line] for line in token.map)
        if token.type == "heading_open":
            markers.append(
                Marker(
                    "heading",
                    start,
                    end,
                    token.level,
                    tokens[index + 1].content,
                    int(token.tag[1:]),
                )
            )
        elif token.type in ("hr", "fence", "code_block"):
            markers.append(Marker(token.type, start, end, token.level))
        if on_absorbed_heading is not None and token.type in (
            "html_block",
            "paragraph_open",
            "fence",
            "code_block",
        ):
            # Reparse heading candidates out of their absorbing block, but
            # never include them in the section ranges.
            content = (
                tokens[index + 1].content
                if token.type == "paragraph_open"
                else token.content
            )
            block = token.type
            for title in _absorbed_headings(parser, content):
                if block == "html_block":
                    literal = _LiteralHTML()
                    try:
                        literal.feed(content)
                    except AssertionError:
                        # HTMLParser rejects unknown marked sections even in raw HTML.
                        block = "opaque_html"
                    else:
                        block = "literal_html" if literal.closed else "opaque_html"
                on_absorbed_heading(title, block)
    return markers


def section_span(
    text: str, heading: str, *, markers: list[Marker] | None = None
) -> tuple[int, int] | None:
    """Body offsets for the first top-level heading, up to a peer or ancestor heading."""
    title = heading.strip().lstrip("#").strip()
    start = None
    level = 0
    for marker in structure(text) if markers is None else markers:
        if marker.kind != "heading" or marker.nesting:
            continue
        if start is None:
            if marker.title == title:
                start, level = marker.end, marker.level
        elif marker.level <= level:
            return start, marker.start
    return (start, len(text)) if start is not None else None
