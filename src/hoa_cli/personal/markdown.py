"""Map parsed CommonMark structure back to the original source."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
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


def structure(
    text: str, *, on_html_heading: Callable[[str], None] | None = None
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
        elif token.type == "html_block" and on_html_heading is not None:
            # HTML is opaque to CommonMark. Parse individual lines in isolation
            # to recognize ATX candidates without making them section targets.
            for line in StringIO(token.content):
                if "#" not in line:
                    continue
                candidates = parser.parse(line.lstrip(" \t"))
                for i, candidate in enumerate(candidates):
                    if candidate.type == "heading_open":
                        on_html_heading(candidates[i + 1].content)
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
