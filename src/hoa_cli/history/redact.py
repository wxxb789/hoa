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
    (
        re.compile(r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._-]+"),
        r"\1<REDACTED_BEARER>",
    ),
    (
        re.compile(
            r"(?i)(api[_-]?key|token|secret|password)"
            r"(\s*[:=]\s*['\"]?)[A-Za-z0-9._/-]{16,}"
        ),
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
_SETEXT_UNDERLINE_RE = re.compile(r"^[ ]{0,3}(?:=+|-+)[ \t]*\r?$")
_FENCE_LINE_RE = re.compile(r"^[ ]{0,3}(?:`{3,}|~{3,})")
_TAG_SIMPLE_END_RE = re.compile(r"<([A-Za-z][A-Za-z0-9:-]*)(?:[\t\n\r\f ]*/?)?>")
_HTML_RCDATA_TAGS = frozenset(
    getattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", ())
) | frozenset({"textarea", "title"})
# Rawtext and RCDATA treat embedded tags and Markdown delimiters as literal text.
_HTML_RAWTEXT_TAGS = frozenset({"script", "style"}) | _HTML_RCDATA_TAGS
_HTML_SPECIAL_TEXT_TAGS = (
    frozenset(getattr(HTMLParser, "CDATA_CONTENT_ELEMENTS", ())) | _HTML_RAWTEXT_TAGS
)
_HTML_RAWTEXT_CLOSE_RES: dict[str, re.Pattern[str]] = {
    tag: re.compile(rf"</{re.escape(tag)}[\t\n\r\f />]", re.IGNORECASE)
    for tag in _HTML_SPECIAL_TEXT_TAGS
}
_HTML_RAWTEXT_OPEN_HINTS = ("<script", "<style", "<textarea", "<title")


def _find_backtick_close(src: str, j: int, tick_len: int, limit: int) -> int:
    """Return index right after matching `tick_len`-backtick closer before `limit`, or -1."""
    k = j
    while (bt := src.find("`", k, limit)) != -1:
        r = bt
        while r < limit and src[r] == "`":
            r += 1
        if r - bt == tick_len:
            return r
        k = r
    return -1


def _scan_endtag_end(src: str, name_end: int) -> tuple[int, int]:
    """Scan `</tagname...>` from `name_end`, skipping quoted attributes and rejecting unquoted `<`.

    Returns `(end_pos, next_pos)`: on success `end_pos > 0`; on unquoted `<` at `i`, `(-1, i)`;
    on EOF (unclosed quote or missing `>`), `(-1, len(src))`.
    """
    n, i = len(src), name_end
    while i < n:
        ch = src[i]
        if ch == ">":
            return i + 1, i + 1
        if ch == "<":
            return -1, i
        if ch in "\t\n\r\f /":
            i += 1
            continue
        while i < n and src[i] not in "\t\n\r\f /=><":
            i += 1
        if i < n and src[i] == "<":
            return -1, i
        while i < n and src[i] in "\t\n\r\f ":
            i += 1
        if i < n and src[i] == "=":
            i += 1
            while i < n and src[i] in "\t\n\r\f ":
                i += 1
            if i < n and src[i] in ('"', "'"):
                end_q = src.find(src[i], i + 1)
                if end_q == -1:
                    return -1, n
                i = end_q + 1
            else:
                while i < n and src[i] not in "\t\n\r\f ><":
                    i += 1
                if i < n and src[i] == "<":
                    return -1, i
    return -1, n


def _find_rawtext_close_end(src: str, tag: str, start: int) -> int:
    """Return index right after closing `>` of `</tag...>` at/after `start`, or -1 if unclosed."""
    close_re = _HTML_RAWTEXT_CLOSE_RES.get(tag) or re.compile(
        rf"</{re.escape(tag)}[\t\n\r\f />]", re.IGNORECASE
    )
    n, pos = len(src), start
    while pos < n:
        m = close_re.search(src, pos)
        if not m:
            return -1
        end, next_pos = _scan_endtag_end(src, m.start() + 2 + len(tag))
        if end != -1:
            return end
        if next_pos >= n:
            return -1
        pos = max(m.end(), next_pos)
    return -1


def _find_html5_comment_end(src: str, start: int, end: int) -> int:
    """Return index right after closing `-->`, `--!>`, or abrupt `>`/`->` of `<!--` at `start`, or -1."""
    abrupt = _HTML5_COMMENT_ABRUPT_RE.match(src, start + 4, end)
    if abrupt:
        return abrupt.end()
    match = _HTML5_COMMENT_CLOSE_RE.search(src, start + 4, end)
    return match.end() if match else -1


def _advance_rawtext_cursor(state, target_pos: int) -> bool:
    """Advance forward-only O(N) cursor to `target_pos`; return True if inside closed rawtext/RCDATA."""
    env, src, n = state.env, state.src, len(state.src)
    if "rawtext_init" not in env:
        low = src.lower()
        env["rawtext_init"] = True
        env["has_rawtext"] = any(hint in low for hint in _HTML_RAWTEXT_OPEN_HINTS)
        env["rt_pos"] = env["rt_tok_idx"] = 0
        env["rt_spans"] = []
        env["rt_no_close"] = set()
        env["rt_no_comment"] = False
        env["rt_para_end"] = -1
        env["rt_unclosed_ticks"] = set()
        parser = HTMLParser(convert_charrefs=False)
        parser.rawdata = src
        env["rt_parser"] = parser
    if not env["has_rawtext"]:
        return False

    # Skip newly emitted code/comment blocks, including list-nested fences.
    tokens = state.tokens
    tok_idx = env["rt_tok_idx"]
    skip_ranges: list[tuple[int, int]] = env.setdefault("rt_skip_ranges", [])
    while tok_idx < len(tokens):
        tok = tokens[tok_idx]
        tok_idx += 1
        if tok.type == "html_comment_block" and "comment_abs_start" in tok.meta:
            t_start = int(tok.meta["comment_abs_start"])
            t_end = int(tok.meta["comment_abs_end"])
            if t_end > t_start:
                skip_ranges.append((t_start, t_end))
        elif tok.type in ("fence", "code_block") and tok.map:
            t_start = state.bMarks[tok.map[0]]
            t_end = state.eMarks[min(tok.map[1] - 1, len(state.eMarks) - 1)]
            if t_end > t_start:
                skip_ranges.append((t_start, t_end))
    env["rt_tok_idx"] = tok_idx
    skip_idx: int = env.get("rt_skip_idx", 0)
    rt_spans: list[tuple[int, int]] = env["rt_spans"]
    if rt_spans and rt_spans[-1][0] <= target_pos < rt_spans[-1][1]:
        return True

    parser = env["rt_parser"]
    no_close: set[str] = env["rt_no_close"]
    unclosed_ticks: set[int] = env["rt_unclosed_ticks"]
    para_end: int = env["rt_para_end"]

    i = env["rt_pos"]
    while i < target_pos and i < n:
        while skip_idx < len(skip_ranges) and skip_ranges[skip_idx][1] <= i:
            skip_idx += 1
        if skip_idx < len(skip_ranges) and skip_ranges[skip_idx][0] <= i:
            i = skip_ranges[skip_idx][1]
            continue
        next_skip_start = skip_ranges[skip_idx][0] if skip_idx < len(skip_ranges) else n
        step_cap = min(target_pos, next_skip_start)
        # Search directly to the next boundary; rescanning for LF per tag is quadratic.
        jm = _INLINE_SCAN_STOP_RE.search(src, i, step_cap)
        if not jm:
            i = step_cap
            continue
        i = jm.start()
        ch = src[i]
        if _is_escaped_at(src, i):
            i += 1
            continue
        if ch == "`":
            j = i
            while j < n and src[j] == "`":
                j += 1
            tick_len = j - i
            if j >= para_end:
                pe = j
                while pe < n:
                    nl2 = src.find("\n", pe)
                    if nl2 == -1:
                        pe = n
                        break
                    nxt = nl2 + 1
                    if nxt >= n:
                        pe = n
                        break
                    nxt_nl = src.find("\n", nxt)
                    nxt_line = src[nxt : (nxt_nl if nxt_nl != -1 else n)]
                    if (
                        not nxt_line.strip(" \t\r")
                        or nxt_line.lstrip(" ").startswith("#")
                        or _SETEXT_UNDERLINE_RE.match(nxt_line)
                        or _FENCE_LINE_RE.match(nxt_line)
                    ):
                        pe = nxt
                        break
                    pe = nxt
                para_end = pe
                unclosed_ticks.clear()
            if tick_len in unclosed_ticks:
                i = j
                continue
            closed = _find_backtick_close(src, j, tick_len, para_end)
            if closed != -1:
                i = closed
            else:
                unclosed_ticks.add(tick_len)
                i = j
            continue
        if src.startswith("<!--", i):
            if not env["rt_no_comment"]:
                end_c = _find_html5_comment_end(src, i, n)
                if end_c != -1:
                    i = end_c
                    continue
                env["rt_no_comment"] = True
            i += 1
            continue
        tag_end, tag, is_empty = _match_inline_html_start_tag(parser, src, i)
        if tag_end != -1:
            if not is_empty and tag in _HTML_RAWTEXT_TAGS and tag not in no_close:
                close_end = _find_rawtext_close_end(src, tag, tag_end)
                if close_end != -1:
                    rt_spans.append((tag_end, close_end))
                    i = close_end
                    continue
                no_close.add(tag)
            i = tag_end
            continue
        i += 1

    env["rt_pos"] = i
    env["rt_skip_idx"] = skip_idx
    env["rt_para_end"] = para_end
    return bool(rt_spans and rt_spans[-1][0] <= target_pos < rt_spans[-1][1])


def _make_code_mask_md() -> MarkdownIt:
    """Block-only CommonMark parser for code-region masking (skips unused inline tokenization)."""
    # Keep setext headings enabled to prevent backticks pairing across them.
    disabled = ["html_block", "inline", "reference", "table"]
    md = MarkdownIt("commonmark").disable(disabled)

    def _guard_fence_outside_rawtext(rule_fn):
        def _wrapped(state, start: int, end: int, silent: bool) -> bool:
            if state.env.get("has_rawtext", True):
                pos = state.bMarks[start] + state.tShift[start]
                if pos < state.eMarks[start] and state.src[pos] in "`~":
                    if _advance_rawtext_cursor(state, pos):
                        return False
            return rule_fn(state, start, end, silent)

        return _wrapped

    def _guard_code_outside_rawtext(rule_fn):
        def _wrapped(state, start: int, end: int, silent: bool) -> bool:
            if state.env.get("has_rawtext", True):
                if state.sCount[start] - state.blkIndent >= 4:
                    pos = state.bMarks[start] + state.tShift[start]
                    if _advance_rawtext_cursor(state, pos):
                        return False
            return rule_fn(state, start, end, silent)

        return _wrapped

    for rule in md.block.ruler.__rules__:
        if rule.name == "fence":
            rule.fn = _guard_fence_outside_rawtext(rule.fn)
        elif rule.name == "code":
            rule.fn = _guard_code_outside_rawtext(rule.fn)
    md.block.ruler.__cache__ = None

    def _closed_comment_block(state, start: int, end: int, silent: bool) -> bool:
        pos = state.bMarks[start] + state.tShift[start]
        if state.sCount[start] - state.blkIndent >= 4 or not state.src.startswith(
            "<!--", pos
        ):
            return False
        if _advance_rawtext_cursor(state, pos) or state.env.get(
            "no_block_comment_close"
        ):
            return False
        close_end = _find_html5_comment_end(state.src, pos, state.eMarks[end - 1])
        if close_end < 0:
            state.env["no_block_comment_close"] = True
            return False
        last = start
        while last + 1 < end and state.bMarks[last + 1] < close_end:
            last += 1
        if last == start and state.src[close_end : state.eMarks[last]].strip():
            return False
        if silent:
            return True
        state.line = last + 1
        tok = state.push("html_comment_block", "", 0)
        tok.map = [start, last + 1]
        tok.meta["comment_start_col"] = pos - state.bMarks[start]
        tok.meta["comment_end_col"] = close_end - state.bMarks[last]
        tok.meta["comment_abs_start"] = pos
        tok.meta["comment_abs_end"] = close_end
        return True

    alt = {"alt": ["paragraph", "reference", "blockquote"]}
    md.block.ruler.before("fence", "html_comment_block", _closed_comment_block, alt)
    return md


_CODE_MASK_MD = _make_code_mask_md()
EXIT_ERR_RE = re.compile(r"(?:Exit code|exit status|exited with code)[:\s]+([1-9]\d*)")
HIGH_SIGNAL_CMD_RE = re.compile(
    r"(?i)(memory|AGENTS\.md|CLAUDE\.md|gh\s+pr|git\s+worktree|git\s+branch|"
    r"tmux|doctor|install|junction|symlink|wsl|hook)"
)


class _FrameTagScanner(HTMLParser):
    """Collect exact-case frame tag spans via stdlib HTMLParser with malformed-tag/RCDATA guards."""

    def __init__(self, target_tags: frozenset[str], text: str) -> None:
        super().__init__(convert_charrefs=False)
        self._targets_exact = target_tags
        self._targets_lower = frozenset(tag.casefold() for tag in target_tags)
        self._text = text
        self._line_offsets = _lf_line_offsets(text)
        self._no_cdata_close: set[str] = set()
        self._no_gt = False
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
        # Normalize HTML5 closers across Python 3.12 and 3.13.x.
        end = _find_html5_comment_end(self.rawdata, i, len(self.rawdata))
        if end < 0:
            return i + 1
        if report:
            self.handle_comment(self.rawdata[i + 4 : end])
        return end

    def _has_malformed_angle(self, start: int) -> bool:
        if self._no_gt:
            return True
        lt = self.rawdata.find("<", start)
        gt = self.rawdata.find(">", start, lt if lt != -1 else len(self.rawdata))
        if gt < 0 and lt == -1:
            self._no_gt = True
        return gt < 0

    def parse_bogus_comment(self, i: int, report: int = 1) -> int:
        if self._has_malformed_angle(i + 2):
            return i + 1
        return max(i + 1, super().parse_bogus_comment(i, report=report))

    def parse_pi(self, i: int) -> int:
        if self._has_malformed_angle(i + 2):
            return i + 1
        return max(i + 1, super().parse_pi(i))

    def parse_html_declaration(self, i: int) -> int:
        rawdata = self.rawdata
        if rawdata[i : i + 9].lower() == "<!doctype" and self._has_malformed_angle(
            i + 9
        ):
            return i + 1
        if rawdata.startswith("<![CDATA[", i) and rawdata.find("]]>", i + 9) < 0:
            return i + 1
        try:
            k = super().parse_html_declaration(i)
        except AssertionError:
            return i + 1
        return (i + 1) if k < 0 else k

    def parse_endtag(self, i: int) -> int:
        # Normalize CDATA/RCDATA closers across Python versions, ignoring quoted `>`.
        tag = self.cdata_elem
        if tag is not None:
            close_re = _HTML_RAWTEXT_CLOSE_RES.get(tag)
            if close_re and close_re.match(self.rawdata, i):
                end_pos, next_pos = _scan_endtag_end(self.rawdata, i + 2 + len(tag))
                if end_pos != -1:
                    self.handle_endtag(tag)
                    self.clear_cdata_mode()
                    return end_pos
                # Resume after rejected quoted attributes, as in `_find_rawtext_close_end`.
                return max(i + 1, next_pos)
        # Malformed end tag like `</div class=oops\n<INSTRUCTIONS>` must not swallow the opener;
        # bounding at the next `<` keeps repeated incomplete closers strictly O(N).
        if self._has_malformed_angle(i + 2):
            return i + 1
        k = super().parse_endtag(i)
        return (i + 1) if k < 0 else k

    def parse_starttag(self, i: int) -> int:
        sm = _TAG_SIMPLE_END_RE.match(self.rawdata, i)
        if sm:
            name, end = sm.group(1), sm.end()
            if name not in self._targets_exact:
                if (
                    name.lower() in _HTML_SPECIAL_TEXT_TAGS
                    and self.rawdata[end - 2] != "/"
                ):
                    return super().parse_starttag(i)
                return end
        endpos = self.check_for_whole_start_tag(i)
        if endpos < 0:
            self.handle_data("<")
            return i + 1
        if endpos > i:
            raw = self.rawdata[i:endpos]
            m = tagfind_tolerant.match(raw, 1)
            if m and m.group(1) not in self._targets_exact:
                if _scan_starttag_attrs(raw, m.end())[0]:
                    self.handle_data("<")
                    return i + 1
        k = super().parse_starttag(i)
        return (i + 1) if k < 0 else k

    def set_cdata_mode(self, elem: str, *args: object, **kwargs: object) -> None:
        # Do not count a closer in the start tag's attributes.
        elem_low = elem.lower()
        if elem_low in self._no_cdata_close:
            return
        start_raw = self.get_starttag_text() or ""
        search_from = self._offset() + max(1, len(start_raw))
        if _find_rawtext_close_end(self._text, elem_low, search_from) != -1:
            super().set_cdata_mode(elem, *args, **kwargs)
            # Match HTML5 closing tags with attributes/whitespace (`</textarea foo>`) on Python 3.12 too.
            if not hasattr(self, "_escapable"):
                pattern = rf"</{re.escape(elem_low)}(?=[\t\n\r\f />])"
                self.interesting = re.compile(pattern, re.IGNORECASE)
        else:
            self._no_cdata_close.add(elem_low)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw = self.get_starttag_text() or ""
        m = tagfind_tolerant.match(raw, 1)
        if m and m.group(1) in self._targets_exact:
            start = self._offset()
            end = start + len(raw)
            self.events.append(("start", m.group(1).casefold(), start, end))
            return
        # Python 3.12 does not enter RCDATA mode automatically.
        if tag.lower() in _HTML_RCDATA_TAGS and not getattr(self, "cdata_elem", None):
            self.set_cdata_mode(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A self-closing tag never opens a frame or rawtext region.
        return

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
    while (nl := text.find("\n", pos)) != -1:
        pos = nl + 1
        offsets.append(pos)
    return offsets


def _lf_line_spans(text: str) -> list[tuple[int, int]]:
    """Return (start, end) slices of LF-delimited lines covering `text`."""
    spans: list[tuple[int, int]] = []
    start = 0
    while (nl := text.find("\n", start)) != -1:
        end = nl + 1
        spans.append((start, end))
        start = end
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _is_standalone_start_frame_line(body: str, target_tags: frozenset[str]) -> bool:
    """True iff `body` is 0..3 leading spaces + one complete target start tag parsed by HTMLParser."""
    stripped = body.lstrip(" ")
    if len(body) - len(stripped) > 3 or not stripped.startswith("<"):
        return False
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
    k = idx - 1
    while k >= 0 and seg[k] == "\\":
        k -= 1
    return (idx - 1 - k) % 2 == 1


def _scan_starttag_attrs(raw: str, start: int) -> tuple[bool, int]:
    """Scan attributes in `raw[start:]`; return `(has_unquoted_lt, attr_end)` matching HTMLParser."""
    k, n = start, len(raw)
    while k < n:
        am = attrfind_tolerant.match(raw, k)
        if not am:
            break
        aname, aval = am.group(1), am.group(3)
        quoted = aval and len(aval) >= 2 and aval[0] == aval[-1] and aval[0] in "\"'"
        if "<" in aname or (aval is not None and not quoted and "<" in aval):
            return True, k
        k = am.end()
    return False, k


def _match_inline_html_start_tag(
    parser: HTMLParser | None, seg: str, i: int
) -> tuple[int, str, bool]:
    """If a well-formed HTML start tag begins at `seg[i]`, return (endpos, tag_lower, self_closing)."""
    if i + 1 >= len(seg) or not seg[i + 1].isalpha():
        return -1, "", False
    sm = _TAG_SIMPLE_END_RE.match(seg, i)
    if sm:
        endpos = sm.end()
        return endpos, sm.group(1).lower(), seg[endpos - 2] == "/"
    if parser is None:
        return -1, "", False
    endpos = parser.check_for_whole_start_tag(i)
    if endpos <= i:
        return -1, "", False
    raw = seg[i:endpos]
    m = tagfind_tolerant.match(raw, 1)
    if not m:
        return -1, "", False
    has_lt, k = _scan_starttag_attrs(raw, m.end())
    if has_lt:
        return -1, "", False
    # Match HTMLParser.parse_starttag exactly: only an unconsumed `/>` tail (never an unquoted
    # attribute value ending in `/` like `<textarea source=dir/>`) is self-closing.
    end = raw[k:].strip()
    if end not in (">", "/>"):
        return -1, "", False
    return endpos, m.group(1).lower(), end == "/>"


def _mask_markdown_code(text: str, target_tags: frozenset[str]) -> str:
    """Replace CommonMark fenced/indented/inline code and comments with `_`, preserving length & `\\n`."""
    # Without Markdown code or escaped comments, HTMLParser alone suffices.
    if (
        "`" not in text
        and "~" not in text
        and "    " not in text
        and "\t" not in text
        and r"\<!--" not in text
    ):
        return text
    # Run masking in LF coordinates (`\r\n`->`\n`, bare `\r`->`" "`), then map back to original offsets.
    has_cr = "\r" in text
    orig_spans = _lf_line_spans(text) if has_cr else []
    work = text.replace("\r\n", "\n").replace("\r", " ") if has_cr else text
    line_spans = _lf_line_spans(work)
    if not line_spans:
        return text

    base_lines = [work[s:e] for s, e in line_spans]
    # Find CommonMark block boundaries before blanking standalone frame tags.
    first_env: dict[str, object] = {}
    first_tokens = _CODE_MASK_MD.parse(work, first_env)
    block_end_lines: set[int] = {0}
    in_code_lines: set[int] = set()
    for tok in first_tokens:
        if not tok.map:
            continue
        if tok.type in ("fence", "code_block", "html_comment_block"):
            block_end_lines.add(tok.map[1])
            if tok.type in ("fence", "code_block"):
                in_code_lines.update(range(tok.map[0], tok.map[1]))
        elif tok.type in ("heading_open", "heading_close", "hr"):
            block_end_lines.add(tok.map[1])
        if tok.type == "html_comment_block":
            # Trailing content on the closing line prevents a block boundary.
            l1 = tok.map[1] - 1
            c_end_abs = line_spans[l1][0] + int(tok.meta["comment_end_col"])
            if work[c_end_abs : line_spans[l1][1]].strip():
                block_end_lines.discard(tok.map[1])

    parse_lines = None
    prev_is_boundary = True
    for line_idx, raw_line in enumerate(base_lines):
        if line_idx in in_code_lines:
            prev_is_boundary = (line_idx + 1) in block_end_lines
            continue
        has_nl = raw_line.endswith("\n")
        body = raw_line[:-1] if has_nl else raw_line
        at_boundary = prev_is_boundary or line_idx in block_end_lines
        if at_boundary and _is_standalone_start_frame_line(body, target_tags):
            # Blank the opener without shifting offsets for the second parse.
            if parse_lines is None:
                parse_lines = base_lines.copy()
            parse_lines[line_idx] = (" " * len(body)) + ("\n" if has_nl else "")
            prev_is_boundary = True
            continue
        prev_is_boundary = (not body.strip()) or ((line_idx + 1) in block_end_lines)

    if parse_lines is not None:
        parse_env: dict[str, object] = {}
        tokens = _CODE_MASK_MD.parse("".join(parse_lines), parse_env)
    else:
        parse_env = first_env
        tokens = first_tokens

    chars: list[str] | None = None

    # Preserve length and LF without introducing Markdown indentation.
    def _mask(start: int, end: int) -> None:
        nonlocal chars
        if chars is None:
            chars = list(work)
        for idx in range(start, end):
            if chars[idx] != "\n":
                chars[idx] = "_"

    def _span_for_lines(l0: int, l1: int) -> tuple[int, int]:
        l0 = max(0, min(l0, len(line_spans) - 1))
        l1 = max(l0 + 1, min(l1, len(line_spans)))
        return line_spans[l0][0], line_spans[l1 - 1][1]

    # The rawtext cursor emits spans in source order.
    rawtext_spans: list[tuple[int, int]] = list(parse_env.get("rt_spans", ()))
    rt_idx = 0
    active_rawtext_end = -1
    no_close: set[str] = set(parse_env.get("rt_no_close", ()))

    def _scan_inline_range(s: int, e: int) -> None:
        nonlocal rt_idx, active_rawtext_end
        if s >= e or active_rawtext_end >= e:
            return
        seg = "".join(chars[s:e]) if chars is not None else work[s:e]
        if "`" not in seg and "<!--" not in seg:
            if "<" not in seg:
                return
            low_seg = seg.lower()
            if not any(hint in low_seg for hint in _HTML_RAWTEXT_OPEN_HINTS):
                return
        while rt_idx < len(rawtext_spans) and rawtext_spans[rt_idx][1] <= s:
            rt_idx += 1
        parser: HTMLParser | None = None
        unclosed_ticks: set[int] = set()
        no_comment_close = False
        i = max(0, active_rawtext_end - s)
        seg_len = len(seg)
        while i < seg_len:
            abs_pos = s + i
            while rt_idx < len(rawtext_spans) and rawtext_spans[rt_idx][1] <= abs_pos:
                rt_idx += 1
            if rt_idx < len(rawtext_spans) and rawtext_spans[rt_idx][0] <= abs_pos:
                # Skip to the rawtext closer, capped at this segment's end.
                i = min(seg_len, rawtext_spans[rt_idx][1] - s)
                continue
            jm = _INLINE_SCAN_STOP_RE.search(seg, i)
            if not jm:
                break
            i = jm.start()
            ch = seg[i]
            if _is_escaped_at(seg, i):
                if ch == "<" and seg.startswith("<!--", i):
                    # Hide the escaped comment opener from HTMLParser.
                    _mask(s + i, s + i + 1)
                i += 1
                continue
            if ch == "`":
                j = i
                while j < seg_len and seg[j] == "`":
                    j += 1
                tick_len = j - i
                if tick_len in unclosed_ticks:
                    i = j
                    continue
                closed = _find_backtick_close(seg, j, tick_len, seg_len)
                if closed != -1:
                    _mask(s + i, s + closed)
                    i = closed
                else:
                    unclosed_ticks.add(tick_len)
                    i = j
                continue
            if seg.startswith("<!--", i):
                if not no_comment_close:
                    end_c = _find_html5_comment_end(seg, i, seg_len)
                    if end_c != -1:
                        _mask(s + i, s + end_c)
                        i = end_c
                        continue
                    no_comment_close = True
            else:
                tag_end, tag, is_empty = _match_inline_html_start_tag(parser, seg, i)
                if parser is None and tag_end == -1 and i + 1 < seg_len:
                    if seg[i + 1].isalpha():
                        parser = HTMLParser(convert_charrefs=False)
                        parser.rawdata = seg
                        tag_end, tag, is_empty = _match_inline_html_start_tag(
                            parser, seg, i
                        )
                if tag_end != -1:
                    if (
                        not is_empty
                        and tag in _HTML_RAWTEXT_TAGS
                        and tag not in no_close
                    ):
                        close_end = _find_rawtext_close_end(work, tag, s + tag_end)
                        if close_end != -1:
                            if close_end > active_rawtext_end:
                                active_rawtext_end = close_end
                            i = min(seg_len, close_end - s)
                            continue
                        no_close.add(tag)
                    i = tag_end
                    continue
            i += 1

    for tok in tokens:
        if tok.type in ("fence", "code_block") and tok.map:
            s, e = _span_for_lines(tok.map[0], tok.map[1])
            _mask(s, e)
        elif tok.type == "html_comment_block" and tok.map:
            l0, l1 = tok.map[0], tok.map[1] - 1
            c_start = line_spans[l0][0] + int(tok.meta["comment_start_col"])
            c_end = line_spans[l1][0] + int(tok.meta["comment_end_col"])
            _mask(c_start, c_end)
            # Also scan for inline code and escaped comments after the closer.
            closing_line_end = line_spans[l1][1]
            if c_end < closing_line_end:
                _scan_inline_range(c_end, closing_line_end)
        elif tok.type == "inline" and tok.map:
            # Scan each inline token separately so backticks cannot pair across blocks.
            s, e = _span_for_lines(tok.map[0], tok.map[1])
            _scan_inline_range(s, e)

    if chars is None:
        return text
    lf_masked = "".join(chars)
    if not has_cr:
        return lf_masked
    restored: list[str] = []
    for (os0, oe0), (ls0, le0) in zip(orig_spans, line_spans, strict=True):
        orig_line, lf_orig, lf_mask = text[os0:oe0], work[ls0:le0], lf_masked[ls0:le0]
        if lf_mask == lf_orig:
            restored.append(orig_line)
            continue
        body_len = len(lf_mask) - lf_mask.endswith("\n")
        restored.append(
            "".join(
                "_" if (lf_mask[k] == "_" and lf_orig[k] != "_") else orig_line[k]
                for k in range(body_len)
            )
            + orig_line[body_len:]
        )
    return "".join(restored)


def _find_tagged_frame_ranges(
    text: str,
    target_tags: frozenset[str],
    *,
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

    if stack:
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


def strip_omp_reminders(text: str) -> str:
    """Strip `<system-reminder>` / `<system-notice>` frames (handling nested/embedded tags)."""
    ranges = _find_tagged_frame_ranges(text, OMP_REMINDER_TAGS, strip_trailing_ws=True)
    return _remove_spans(text, [(start, end) for _, start, end in ranges])


def strip_codex_frames(text: str) -> str:
    """Strip Codex `<INSTRUCTIONS>` / `<environment_context>` frames and `# AGENTS.md instructions` preambles."""
    if not text:
        return ""
    frame_ranges = _find_tagged_frame_ranges(text, CODEX_FRAME_TAGS)
    remove_ranges: list[tuple[int, int]] = [
        (start, end) for _, start, end in frame_ranges
    ]
    instr_starts = {start for tag, start, _ in frame_ranges if tag == "instructions"}

    # Drop the header before a frame, or the remaining legacy unframed preamble.
    n = len(text)
    frame_idx = 0
    num_frames = len(frame_ranges)
    for line_start, line_end in _lf_line_spans(text):
        while frame_idx < num_frames and frame_ranges[frame_idx][2] <= line_start:
            frame_idx += 1
        if frame_idx < num_frames and frame_ranges[frame_idx][1] <= line_start:
            continue
        line = text[line_start:line_end].lstrip(" \t")
        if not line.startswith(_AGENTS_MD_HEADER_PREFIX):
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
                out = out[match.end() :].lstrip()
                changed = True
        if not changed or not out:
            break
    return out


def matches_high_signal(command: str, extra_high_signal: RegexPatterns = ()) -> bool:
    return bool(HIGH_SIGNAL_CMD_RE.search(command)) or any(
        pattern.search(command) for pattern in extra_high_signal
    )


def text_blocks(content: object) -> str:
    if not isinstance(content, list):
        return content if isinstance(content, str) else str(content or "")
    return "\n".join(
        item if isinstance(item, str) else str(item.get("text", ""))
        for item in content
        if isinstance(item, str)
        or (isinstance(item, dict) and item.get("type") == "text")
    )


_text_blocks = text_blocks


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
        get = inputs.get
        desc = str(get("description") or get("subagent_type") or get("context") or "")
        return f"{name}({desc[:85].replace(chr(10), ' ')})"
    return f"{name}({','.join(islice(inputs, 3))})"


def _dir_allowed(
    names: str | Sequence[str],
    allow_re: re.Pattern[str] | None,
    deny_re: re.Pattern[str] | None,
) -> bool:
    if isinstance(names, str):
        names = (names,)
    if deny_re and any(deny_re.search(name) for name in names):
        return False
    return allow_re is None or any(allow_re.search(name) for name in names)


def _modified_since(path: Path, since: datetime | None) -> bool:
    return since is None or path.stat().st_mtime >= since.timestamp()
