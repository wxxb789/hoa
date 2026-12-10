"""Redaction and frame detection for transcript snippets."""

import re
from collections.abc import Sequence
from datetime import datetime
from html.parser import HTMLParser, attrfind_tolerant, tagfind_tolerant
from itertools import islice
from pathlib import Path

from markdown_it import MarkdownIt

type RegexPatterns = Sequence[re.Pattern[str]]

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"), "<REDACTED_GH_TOKEN>"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "<REDACTED_GH_PAT>"),
    (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "<REDACTED_SK>"),
    (re.compile(r"AIza[0-9A-Za-z_-]{30,}"), "<REDACTED_API_KEY>"),
    (re.compile(r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._-]+"), r"\1<REDACTED_BEARER>"),
    (
        re.compile(r"(?i)(api[_-]?key|token|secret|password)(\s*[:=]\s*['\"]?)[A-Za-z0-9._/-]{16,}"),
        r"\1\2<REDACTED_SECRET>",
    ),
)

HARNESS_FRAME_RE = re.compile(
    r"\[Workflow harness — computed task\].*?The computed task text follows:\s*",
    re.DOTALL,
)
CODEX_FRAME_TAGS = frozenset({"INSTRUCTIONS", "environment_context"})
OMP_REMINDER_TAGS = frozenset({"system-reminder", "system-notice"})
_AGENTS_MD_HEADER_PREFIX = "# AGENTS.md instructions"
_HTML5_COMMENT_CLOSE_RE = re.compile(r"--!?>")
_HTML5_COMMENT_ABRUPT_RE = re.compile(r"-?>")
_INLINE_SCAN_STOP_RE = re.compile(r"[`<]")
_HTML_RAWTEXT_TAGS = frozenset({"script", "style"})
_HTML_RAWTEXT_OPEN_RE = re.compile(r"<(script|style)(?=[\t\n\r\f />])", re.IGNORECASE)
_HTML_RAWTEXT_CLOSE_RES: dict[str, re.Pattern[str]] = {
    tag: re.compile(rf"</{re.escape(tag)}[\t\n\r\f />]", re.IGNORECASE)
    for tag in (frozenset(getattr(HTMLParser, "CDATA_CONTENT_ELEMENTS", ())) | _HTML_RAWTEXT_TAGS)
}


def _find_html5_comment_end(src: str, start: int, end: int) -> int:
    """Return index right after closing `-->`, `--!>`, or abrupt `>`/`->` of `<!--` at `start`, or -1."""
    abrupt = _HTML5_COMMENT_ABRUPT_RE.match(src, start + 4, end)
    if abrupt:
        return abrupt.end()
    match = _HTML5_COMMENT_CLOSE_RE.search(src, start + 4, end)
    return match.end() if match else -1


def _match_open_rawtext_tag(src: str, pos: int, limit: int) -> tuple[str, int] | None:
    """If a non-self-closing `<script>`/`<style>` start tag begins at `src[pos]`, return `(tag, end)`."""
    m = _HTML_RAWTEXT_OPEN_RE.match(src, pos, limit)
    if not m:
        return None
    parser = HTMLParser(convert_charrefs=False)
    parser.rawdata = src[:limit]
    endpos = parser.check_for_whole_start_tag(pos)
    if endpos <= pos or src[pos:endpos].endswith("/>"):
        return None
    return m.group(1).lower(), endpos


def _in_open_rawtext_from_para(state, start_line: int, end_line: int) -> bool:
    """Return True if an earlier line in the same paragraph opened `<script>`/`<style>` closed at/after `start_line`."""
    para_start = start_line - 1
    while para_start >= 0:
        if state.bMarks[para_start] + state.tShift[para_start] >= state.eMarks[para_start]:
            para_start += 1
            break
        para_start -= 1
    para_start = max(0, para_start)
    if para_start >= start_line:
        return False
    prefix = state.src[state.bMarks[para_start] : state.bMarks[start_line]]
    low_prefix = prefix.lower()
    if "<script" not in low_prefix and "<style" not in low_prefix:
        return False
    cur = 0
    open_tag: str | None = None
    while cur < len(prefix):
        m = _HTML_RAWTEXT_OPEN_RE.search(prefix, cur)
        if not m:
            break
        res = _match_open_rawtext_tag(prefix, m.start(), len(prefix))
        if not res:
            cur = m.end()
            continue
        tag, tag_end = res
        cm = _HTML_RAWTEXT_CLOSE_RES[tag].search(prefix, tag_end)
        if cm:
            gt = prefix.find(">", cm.start())
            cur = (gt + 1) if gt != -1 else cm.end()
        else:
            open_tag = tag
            break
    if open_tag is None:
        return False
    tail_end = state.eMarks[end_line - 1]
    return bool(_HTML_RAWTEXT_CLOSE_RES[open_tag].search(state.src, state.bMarks[start_line], tail_end))


def _make_code_mask_md() -> MarkdownIt:
    """Block-only CommonMark parser for code-region masking (skips unused inline tokenization)."""
    md = MarkdownIt("commonmark").disable(["html_block", "inline"])

    def _closed_rawtext_block(state, start_line: int, end_line: int, silent: bool) -> bool:
        pos = state.bMarks[start_line] + state.tShift[start_line]
        if state.sCount[start_line] - state.blkIndent >= 4:
            return False
        limit = state.eMarks[end_line - 1]
        opened = _match_open_rawtext_tag(state.src, pos, limit)
        if not opened:
            return False
        tag, tag_end = opened
        close_m = _HTML_RAWTEXT_CLOSE_RES[tag].search(state.src, tag_end, limit)
        if not close_m:
            return False
        gt = state.src.find(">", close_m.start(), limit)
        close_end = (gt + 1) if gt != -1 else close_m.end()
        close_line = start_line
        while close_line + 1 < end_line and state.bMarks[close_line + 1] < close_end:
            close_line += 1
        # Single-line rawtext with trailing content stays inline so inline pass handles trailing tags.
        if close_line == start_line and state.src[close_end : state.eMarks[close_line]].strip():
            return False
        if silent:
            return True
        state.line = close_line + 1
        tok = state.push("html_rawtext_block", "", 0)
        tok.map = [start_line, close_line + 1]
        return True

    def _closed_comment_block(state, start_line: int, end_line: int, silent: bool) -> bool:
        pos = state.bMarks[start_line] + state.tShift[start_line]
        if state.sCount[start_line] - state.blkIndent >= 4:
            return False
        if not state.src.startswith("<!--", pos):
            return False
        if _in_open_rawtext_from_para(state, start_line, end_line):
            return False
        close_line: int | None = None
        close_end: int | None = None
        abrupt = _HTML5_COMMENT_ABRUPT_RE.match(state.src, pos + 4, state.eMarks[start_line])
        if abrupt:
            close_line = start_line
            close_end = abrupt.end()
        else:
            search_from = pos + 4
            for ln in range(start_line, end_line):
                ls = max(search_from, state.bMarks[ln]) if ln == start_line else state.bMarks[ln]
                le = state.eMarks[ln]
                match = _HTML5_COMMENT_CLOSE_RE.search(state.src, ls, le)
                if match:
                    close_line = ln
                    close_end = match.end()
                    break
        if close_line is None or close_end is None:
            return False
        # Single-line comment with trailing content on the same line stays inline so a same-line
        # frame opener after `-->` / `--!>` is not swallowed.
        if close_line == start_line and state.src[close_end : state.eMarks[close_line]].strip():
            return False
        if silent:
            return True
        state.line = close_line + 1
        tok = state.push("html_comment_block", "", 0)
        tok.map = [start_line, close_line + 1]
        tok.meta["comment_start_col"] = pos - state.bMarks[start_line]
        tok.meta["comment_end_col"] = close_end - state.bMarks[close_line]
        return True

    md.block.ruler.before(
        "fence",
        "html_rawtext_block",
        _closed_rawtext_block,
        {"alt": ["paragraph", "reference", "blockquote"]},
    )
    md.block.ruler.before(
        "fence",
        "html_comment_block",
        _closed_comment_block,
        {"alt": ["paragraph", "reference", "blockquote"]},
    )
    return md


_CODE_MASK_MD = _make_code_mask_md()
EXIT_ERR_RE = re.compile(r"(?:Exit code|exit status|exited with code)[:\s]+([1-9]\d*)")
HIGH_SIGNAL_CMD_RE = re.compile(
    r"(?i)(memory|AGENTS\.md|CLAUDE\.md|gh\s+pr|git\s+worktree|git\s+branch|"
    r"tmux|doctor|install|junction|symlink|wsl|hook)"
)


class _FrameTagScanner(HTMLParser):
    """Collect exact-case frame tag spans and closed HTML comments using stdlib HTMLParser.

    Relies on HTMLParser's own HTML5 tokenization for comments, quoted/unquoted attributes, and
    `<script>`/`<style>` CDATA regions while safely handling malformed `<![...]` marked sections,
    unclosed comments/PIs/declarations/tags, unclosed CDATA tags, and malformed non-frame tags.
    """

    def __init__(self, target_tags: frozenset[str], text: str) -> None:
        super().__init__(convert_charrefs=False)
        self._targets_exact = target_tags
        self._targets_lower = frozenset(tag.casefold() for tag in target_tags)
        self._text = text
        # HTMLParser.getpos() counts line breaks strictly by '\n' (LF).
        self._line_offsets = _lf_line_offsets(text)
        self._no_cdata_close: set[str] = set()
        self.events: list[tuple[str, str, int, int]] = []

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._line_offsets[line - 1] + col

    def parse_marked_section(self, i: int, report: int = 1) -> int:
        try:
            k = super().parse_marked_section(i, report=report)
        except AssertionError:
            return i + 1
        return (i + 1) if k < 0 else k

    def parse_comment(self, i: int, report: bool = True) -> int:
        # Handle HTML5 `--!>` and abrupt (`>`/`->`) closers explicitly so Python 3.12 and 3.13.0
        # match Python 3.13.x+; unclosed `<!--` advances past only `<` (i + 1).
        end = _find_html5_comment_end(self.rawdata, i, len(self.rawdata))
        if end < 0:
            return i + 1
        if report:
            self.handle_comment(self.rawdata[i + 4 : end])
        return end

    def parse_bogus_comment(self, i: int, report: int = 1) -> int:
        gt = self.rawdata.find(">", i + 2)
        if gt < 0 or "<" in self.rawdata[i + 2 : gt]:
            return i + 1
        k = super().parse_bogus_comment(i, report=report)
        return (i + 1) if k < 0 else k

    def parse_pi(self, i: int) -> int:
        gt = self.rawdata.find(">", i + 2)
        if gt < 0 or "<" in self.rawdata[i + 2 : gt]:
            return i + 1
        k = super().parse_pi(i)
        return (i + 1) if k < 0 else k

    def parse_html_declaration(self, i: int) -> int:
        rawdata = self.rawdata
        if rawdata[i : i + 9].lower() == "<!doctype":
            gt = rawdata.find(">", i + 9)
            if gt < 0 or "<" in rawdata[i + 9 : gt]:
                return i + 1
        elif rawdata.startswith("<![CDATA[", i):
            if rawdata.find("]]>", i + 9) < 0:
                return i + 1
        try:
            k = super().parse_html_declaration(i)
        except AssertionError:
            return i + 1
        return (i + 1) if k < 0 else k

    def parse_endtag(self, i: int) -> int:
        # Malformed end tag like `</div class=oops\n<INSTRUCTIONS>` must not swallow the opener.
        gt = self.rawdata.find(">", i + 2)
        if gt < 0 or "<" in self.rawdata[i + 2 : gt]:
            return i + 1
        k = super().parse_endtag(i)
        return (i + 1) if k < 0 else k

    def parse_starttag(self, i: int) -> int:
        endpos = self.check_for_whole_start_tag(i)
        if endpos < 0:
            # Unclosed start tag or unclosed quoted attribute (e.g. `<div attr="unclosed\n<INSTRUCTIONS>`)
            # advances past only `<` so scanning resumes at `i + 1`.
            self.handle_data("<")
            return i + 1
        if endpos > i:
            raw = self.rawdata[i:endpos]
            m = tagfind_tolerant.match(raw, 1)
            if m and m.group(1) not in self._targets_exact:
                # Use HTMLParser's own attribute tokenizer: if an unclosed non-frame start tag
                # (e.g. `<div class=unclosed\n<INSTRUCTIONS>`) swallowed an unquoted `<`, skip
                # past just `<` so HTMLParser still parses the real frame tag after it.
                k = m.end()
                while k < len(raw):
                    am = attrfind_tolerant.match(raw, k)
                    if not am:
                        break
                    aname, aval = am.group(1), am.group(3)
                    aval_unquoted = aval is not None and not (
                        len(aval) >= 2 and aval[0] in ('"', "'") and aval[0] == aval[-1]
                    )
                    if "<" in aname or (aval_unquoted and "<" in aval):
                        self.handle_data("<")
                        return i + 1
                    k = am.end()
        k = super().parse_starttag(i)
        return (i + 1) if k < 0 else k

    def set_cdata_mode(self, elem: str, *args: object, **kwargs: object) -> None:
        # Only enter rawtext/CDATA mode when a matching closing tag actually exists ahead;
        # an unclosed `<script>` example inside a frame must not swallow `</INSTRUCTIONS>`.
        # Forwarding `*args, **kwargs` stays compatible across CPython 3.12 / 3.13.0 / 3.13.x+.
        elem_low = elem.lower()
        if elem_low in self._no_cdata_close:
            return
        close_re = _HTML_RAWTEXT_CLOSE_RES.get(elem_low) or re.compile(
            rf"</{re.escape(elem_low)}[\t\n\r\f />]",
            re.IGNORECASE,
        )
        if close_re.search(self._text, self._offset() + 1):
            super().set_cdata_mode(elem, *args, **kwargs)
        else:
            self._no_cdata_close.add(elem_low)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw = self.get_starttag_text() or ""
        m = tagfind_tolerant.match(raw, 1)
        if m and m.group(1) in self._targets_exact:
            start = self._offset()
            self.events.append(("start", m.group(1).casefold(), start, start + len(raw)))

    def handle_endtag(self, tag: str) -> None:
        low = tag.casefold()
        if low in self._targets_lower:
            start = self._offset()
            gt = self._text.find(">", start)
            end = (gt + 1) if gt != -1 else start + len(f"</{tag}>")
            raw = self._text[start:end]
            m = tagfind_tolerant.match(raw, 2)
            if m and m.group(1) in self._targets_exact:
                self.events.append(("end", m.group(1).casefold(), start, end))


def _lf_line_offsets(text: str) -> list[int]:
    """Return 0-based start offset of every LF-delimited line (matching HTMLParser.getpos)."""
    offsets = [0]
    pos = 0
    while True:
        nl = text.find("\n", pos)
        if nl == -1:
            break
        offsets.append(nl + 1)
        pos = nl + 1
    return offsets


def _lf_line_spans(text: str) -> list[tuple[int, int]]:
    """Return (start, end) slices of LF-delimited lines covering `text`."""
    offsets = _lf_line_offsets(text)
    n = len(text)
    spans: list[tuple[int, int]] = []
    for idx, start in enumerate(offsets):
        end = offsets[idx + 1] if idx + 1 < len(offsets) else n
        if start < end:
            spans.append((start, end))
    return spans


def _is_standalone_start_frame_line(body: str, target_tags: frozenset[str]) -> bool:
    """True iff `body` is 0..3 leading spaces + one complete target start tag parsed by HTMLParser."""
    stripped = body.lstrip(" ")
    if len(body) - len(stripped) > 3 or not stripped.startswith("<"):
        return False
    # Fast reject: avoid instantiating HTMLParser on ordinary HTML lines like `<span>...</span>`.
    m = tagfind_tolerant.match(stripped, 1)
    if not m or m.group(1) not in target_tags:
        return False
    scanner = _FrameTagScanner(target_tags, stripped)
    scanner.feed(stripped)
    scanner.close()
    if len(scanner.events) != 1:
        return False
    kind, _, start, end = scanner.events[0]
    return kind == "start" and start == 0 and not stripped[end:].strip(" \t\r")


def _is_escaped_at(seg: str, idx: int) -> bool:
    bs = 0
    k = idx - 1
    while k >= 0 and seg[k] == "\\":
        bs += 1
        k -= 1
    return (bs % 2) == 1


def _match_inline_html_start_tag(
    parser: HTMLParser,
    seg: str,
    i: int,
) -> tuple[int, str, bool]:
    """If a well-formed HTML start tag begins at `seg[i]`, return (endpos, tag_lower, self_closing).

    Reuses a single HTMLParser instance pre-bound to `seg` to keep scanning O(N).
    """
    if i + 1 >= len(seg) or not seg[i + 1].isalpha():
        return -1, "", False
    endpos = parser.check_for_whole_start_tag(i)
    if endpos <= i:
        return -1, "", False
    raw = seg[i:endpos]
    m = tagfind_tolerant.match(raw, 1)
    if not m:
        return -1, "", False
    k = m.end()
    while k < len(raw):
        am = attrfind_tolerant.match(raw, k)
        if not am:
            break
        aname, aval = am.group(1), am.group(3)
        aval_unquoted = aval is not None and not (
            len(aval) >= 2 and aval[0] in ('"', "'") and aval[0] == aval[-1]
        )
        if "<" in aname or (aval_unquoted and "<" in aval):
            return -1, "", False
        k = am.end()
    return endpos, m.group(1).lower(), raw.endswith("/>")


def _mask_markdown_code(text: str, target_tags: frozenset[str]) -> str:
    """Replace CommonMark fenced blocks, indented code blocks, and inline code spans with spaces.

    Uses markdown-it-py (with HTML blocks disabled so frame tags do not swallow nested Markdown)
    and preserves exact length and every `\\n` so character offsets and LF lines stay identical.
    """
    if (
        "`" not in text
        and "~" not in text
        and "    " not in text
        and "\t" not in text
        and "<!--" not in text
    ):
        return text
    line_spans = _lf_line_spans(text)
    if not line_spans:
        return text

    def _norm_line(raw_line: str) -> str:
        has_nl = raw_line.endswith("\n")
        body = raw_line[:-1] if has_nl else raw_line
        # Keep CRLF line endings intact but neutralize bare CR so markdown-it-py line indices
        # stay 1-to-1 with LF line offsets.
        if body.endswith("\r"):
            clean = body[:-1].replace("\r", " ") + "\r"
        else:
            clean = body.replace("\r", " ")
        return clean + ("\n" if has_nl else "")

    base_lines = [_norm_line(text[s:e]) for s, e in line_spans]
    # First parse discovers block boundaries (including closed code fences, headings, thematic
    # breaks, and closed block comments) so a standalone `<INSTRUCTIONS ...>` line immediately
    # after a closed code fence is recognized as a block opener for indented code detection.
    first_tokens = _CODE_MASK_MD.parse("".join(base_lines))
    block_end_lines: set[int] = {0}
    in_code_lines: set[int] = set()
    for tok in first_tokens:
        if tok.type in (
            "fence",
            "code_block",
            "html_rawtext_block",
            "html_comment_block",
            "heading_open",
            "heading_close",
            "hr",
        ) and tok.map:
            block_end_lines.add(tok.map[1])
            if tok.type in ("fence", "code_block", "html_rawtext_block"):
                in_code_lines.update(range(tok.map[0], tok.map[1]))

    parse_lines = list(base_lines)
    blanked_any = False
    prev_is_boundary = True
    for line_idx, (start, end) in enumerate(line_spans):
        if line_idx in in_code_lines:
            prev_is_boundary = (line_idx + 1) in block_end_lines
            continue
        raw_line = text[start:end]
        has_nl = raw_line.endswith("\n")
        body = raw_line[:-1] if has_nl else raw_line
        if (prev_is_boundary or line_idx in block_end_lines) and _is_standalone_start_frame_line(body, target_tags):
            parse_lines[line_idx] = "\n" if has_nl else ""
            blanked_any = True
            prev_is_boundary = True
            continue
        prev_is_boundary = (not body.strip()) or ((line_idx + 1) in block_end_lines)

    tokens = _CODE_MASK_MD.parse("".join(parse_lines)) if blanked_any else first_tokens

    chars = list(text)

    def _blank(start: int, end: int) -> None:
        for idx in range(start, end):
            if chars[idx] != "\n":
                chars[idx] = " "

    def _span_for_lines(l0: int, l1: int) -> tuple[int, int]:
        l0 = max(0, min(l0, len(line_spans) - 1))
        l1 = max(l0 + 1, min(l1, len(line_spans)))
        return line_spans[l0][0], line_spans[l1 - 1][1]

    for tok in tokens:
        if tok.type in ("fence", "code_block") and tok.map:
            s, e = _span_for_lines(tok.map[0], tok.map[1])
            _blank(s, e)
        elif tok.type == "html_comment_block" and tok.map:
            l0, l1 = tok.map[0], tok.map[1] - 1
            c_start = line_spans[l0][0] + int(tok.meta["comment_start_col"])
            c_end = line_spans[l1][0] + int(tok.meta["comment_end_col"])
            _blank(c_start, c_end)
        elif tok.type == "inline" and tok.map:
            # CommonMark splits headings, lists, blockquotes, fences, and paragraphs into separate
            # `inline` tokens, so backtick runs never pair across block or heading boundaries.
            s, e = _span_for_lines(tok.map[0], tok.map[1])
            seg = "".join(chars[s:e])
            if "`" not in seg:
                continue
            # Single O(N) left-to-right pass honoring CommonMark equal precedence between backtick
            # code spans, closed HTML5 comments (`-->` / `--!>`), and HTML start tags/rawtext:
            # - `` `<!--` `` and `` `-->` `` are masked as code spans first (never forming a fake comment)
            # - closed `<script>...</script>` / `<style>...</style>` are skipped whole so a literal
            #   `<!--` inside them cannot open a comment masking a following frame
            # - `<span title="<!--">` advances past its attribute without opening a comment
            # - `<!-- ` -->` masks backticks inside a real comment so they don't open a code span
            inline_parser = HTMLParser(convert_charrefs=False)
            inline_parser.rawdata = seg
            no_rawtext_close: set[str] = set()
            i = 0
            seg_len = len(seg)
            while i < seg_len:
                jm = _INLINE_SCAN_STOP_RE.search(seg, i)
                if not jm:
                    break
                i = jm.start()
                ch = seg[i]
                if ch == "`":
                    # CommonMark: a backtick preceded by an odd run of backslashes is escaped literal text.
                    if _is_escaped_at(seg, i):
                        i += 1
                        continue
                    j = i
                    while j < seg_len and seg[j] == "`":
                        j += 1
                    tick_len = j - i
                    k = j
                    closed = -1
                    while k < seg_len:
                        if seg[k] == "`":
                            r = k
                            while r < seg_len and seg[r] == "`":
                                r += 1
                            if r - k == tick_len:
                                closed = r
                                break
                            k = r
                        else:
                            k += 1
                    if closed != -1:
                        _blank(s + i, s + closed)
                        i = closed
                    else:
                        i = j
                    continue
                if ch == "<":
                    if seg.startswith("<!--", i):
                        end_c = _find_html5_comment_end(seg, i, seg_len)
                        if end_c != -1:
                            _blank(s + i, s + end_c)
                            i = end_c
                            continue
                    else:
                        tag_end, tag_name, self_closing = _match_inline_html_start_tag(inline_parser, seg, i)
                        if tag_end != -1:
                            if not self_closing and tag_name in _HTML_RAWTEXT_TAGS and tag_name not in no_rawtext_close:
                                close_m = _HTML_RAWTEXT_CLOSE_RES[tag_name].search(seg, tag_end)
                                if close_m:
                                    gt = seg.find(">", close_m.start())
                                    i = (gt + 1) if gt != -1 else close_m.end()
                                    continue
                                no_rawtext_close.add(tag_name)
                            i = tag_end
                            continue
                i += 1

    return "".join(chars)


def _find_tagged_frame_ranges(
    text: str,
    target_tags: frozenset[str],
    *,
    strip_unclosed: bool,
    strip_trailing_ws: bool = False,
) -> list[tuple[str, int, int]]:
    """Find exact (tag_lower, start, end) spans of target frames via masked HTMLParser depth tracking."""
    if not text or "<" not in text:
        return []
    masked = _mask_markdown_code(text, target_tags)
    if "<" not in masked:
        return []

    scanner = _FrameTagScanner(target_tags, masked)
    scanner.feed(masked)
    scanner.close()
    if not scanner.events:
        return []

    remove_ranges: list[tuple[str, int, int]] = []
    stack: list[tuple[str, int]] = []

    for kind, tag, start, end in scanner.events:
        if kind == "start":
            stack.append((tag, start))
        elif kind == "end" and stack:
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx][0] == tag:
                    frame_tag, frame_start = stack[idx]
                    del stack[idx:]
                    if not stack:
                        frame_end = end
                        if strip_trailing_ws:
                            while frame_end < len(text) and text[frame_end].isspace():
                                frame_end += 1
                        remove_ranges.append((frame_tag, frame_start, frame_end))
                    break

    if strip_unclosed and stack:
        remove_ranges.append((stack[0][0], stack[0][1], len(text)))
    return remove_ranges


def _remove_spans(text: str, remove_ranges: list[tuple[int, int]]) -> str:
    if not remove_ranges:
        return text
    merged: list[tuple[int, int]] = []
    for start, end in sorted(remove_ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    out: list[str] = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            out.append(text[cursor:start])
        cursor = end
    if cursor < len(text):
        out.append(text[cursor:])
    return "".join(out)


def _strip_tagged_frames(
    text: str,
    target_tags: frozenset[str],
    *,
    strip_unclosed: bool,
    strip_trailing_ws: bool = False,
) -> str:
    """Strip balanced (and optionally unclosed) tagged frame blocks using HTMLParser depth tracking."""
    ranges = _find_tagged_frame_ranges(
        text,
        target_tags,
        strip_unclosed=strip_unclosed,
        strip_trailing_ws=strip_trailing_ws,
    )
    return _remove_spans(text, [(start, end) for _, start, end in ranges])


def strip_omp_reminders(text: str) -> str:
    """Strip `<system-reminder>` / `<system-notice>` frames (handling nested/embedded tags)."""
    return _strip_tagged_frames(text, OMP_REMINDER_TAGS, strip_unclosed=True, strip_trailing_ws=True)


def strip_codex_frames(text: str) -> str:
    """Strip Codex `<INSTRUCTIONS>` / `<environment_context>` frames and `# AGENTS.md instructions` preambles."""
    if not text:
        return ""
    frame_ranges = _find_tagged_frame_ranges(text, CODEX_FRAME_TAGS, strip_unclosed=True)
    remove_ranges: list[tuple[int, int]] = [(start, end) for _, start, end in frame_ranges]
    instr_starts = {start for tag, start, _ in frame_ranges if tag == "instructions"}

    def _inside_frame(pos: int) -> bool:
        return any(start <= pos < end for _, start, end in frame_ranges)

    # Associate `# AGENTS.md instructions` headers directly with parsed `<INSTRUCTIONS>` spans
    # on the original string:
    # - if only whitespace separates the header line from a parsed `<INSTRUCTIONS>` frame start,
    #   remove `[header_start, frame_start)` alongside the frame;
    # - otherwise, this is a legacy unframed AGENTS.md block: drop `[header_start, len(text))`.
    n = len(text)
    for line_start, line_end in _lf_line_spans(text):
        if _inside_frame(line_start):
            continue
        if not text[line_start:line_end].lstrip(" \t").startswith(_AGENTS_MD_HEADER_PREFIX):
            continue
        ws_end = line_end
        while ws_end < n and text[ws_end].isspace():
            ws_end += 1
        if ws_end in instr_starts:
            remove_ranges.append((line_start, ws_end))
        else:
            remove_ranges.append((line_start, n))
            break

    return _remove_spans(text, remove_ranges)


def redact_text(text: str, extra_patterns: RegexPatterns | None = None) -> str:
    if not text:
        return ""
    out = HARNESS_FRAME_RE.sub("[Delegated workflow task] ", text)
    for pattern, replacement in SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    for pattern in extra_patterns or ():
        out = pattern.sub("<REDACTED_SCOPE>", out)
    return out


_MAX_PREFIX_STRIP_PASSES = 16


def strip_user_prefixes(text: str, prefix_patterns: RegexPatterns = ()) -> str:
    """Strip configured leading prefixes from user prompt text (bounded passes)."""
    out = text.lstrip()
    if not out or not prefix_patterns:
        return out
    for _ in range(_MAX_PREFIX_STRIP_PASSES):
        changed = False
        for pattern in prefix_patterns:
            match = pattern.match(out)
            if match and match.end() > 0:
                out = out[match.end():].lstrip()
                changed = True
        if not changed or not out:
            break
    return out


def matches_high_signal(command: str, extra_high_signal: RegexPatterns = ()) -> bool:
    return bool(HIGH_SIGNAL_CMD_RE.search(command)) or any(pattern.search(command) for pattern in extra_high_signal)


def _text_blocks(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item if isinstance(item, str) else str(item.get("text", ""))
            for item in content
            if isinstance(item, str) or (isinstance(item, dict) and item.get("type") == "text")
        )
    return str(content or "")


def _summarize_tool(name: str, inputs: object) -> str:
    if not isinstance(inputs, dict):
        return name
    low = name.lower()
    if low == "bash":
        cmd = str(inputs.get("command", "")).strip().replace("\n", " ; ")
        return f"{name}({cmd[:130]})"
    if low in ("read", "edit", "write", "multiedit"):
        path = str(inputs.get("file_path") or inputs.get("path") or "")
        return f"{name}({path[-85:]})"
    if low in ("agent", "task"):
        desc = str(inputs.get("description") or inputs.get("subagent_type") or inputs.get("context") or "")
        return f"{name}({desc[:85].replace(chr(10), ' ')})"
    return f"{name}({','.join(islice(inputs, 3))})"


def _dir_allowed(names: str | Sequence[str], allow_re: re.Pattern[str] | None, deny_re: re.Pattern[str] | None) -> bool:
    if isinstance(names, str):
        names = (names,)
    if deny_re and any(deny_re.search(name) for name in names):
        return False
    return allow_re is None or any(allow_re.search(name) for name in names)


def _modified_since(path: Path, since: datetime | None) -> bool:
    return since is None or path.stat().st_mtime >= since.timestamp()
