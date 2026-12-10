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


def _make_code_mask_md() -> MarkdownIt:
    """Block-only CommonMark parser for code-region masking (skips unused inline tokenization)."""
    return MarkdownIt("commonmark").disable(["html_block", "inline"])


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
    raw_norm = "".join(base_lines)
    chars = list(text)
    # Single O(N) left-to-right pre-scan masks closed HTML5 comments (`<!-- ... -->` / `--!>`)
    # and preserves closed `<script>`/`<style>` rawtext bodies (stopping at exact `>` of the
    # closing tag so trailing text/backticks on the closing line stay active), while respecting
    # fenced code blocks, inline backtick code spans (bounded by blank lines), and HTML start-tag
    # attributes. Zero backward rescanning; strictly O(N).
    comment_masked_lines: list[str] = list(base_lines)
    n_norm = len(raw_norm)
    if "<!--" in raw_norm or "<script" in raw_norm.lower() or "<style" in raw_norm.lower():
        norm_chars = list(raw_norm)
        raw_parser = HTMLParser(convert_charrefs=False)
        raw_parser.rawdata = raw_norm
        no_rawtext_close: set[str] = set()
        no_comment_close = False
        # Build line-start lookup once for O(1) fence detection at line starts.
        line_starts = [0]
        for ln_str in base_lines[:-1]:
            line_starts.append(line_starts[-1] + len(ln_str))
        # Walk line-by-line / char-by-char left to right without ever moving `i` backward.
        in_fence_char = ""
        in_fence_len = 0
        in_fence_indent = 0
        in_fence_bq = 0
        i = 0
        line_idx = 0
        num_lines = len(base_lines)

        def _advance_line_idx(pos: int) -> int:
            nonlocal line_idx
            while line_idx + 1 < num_lines and line_starts[line_idx + 1] <= pos:
                line_idx += 1
            return line_idx

        def _blank_both(start: int, end: int) -> None:
            for idx in range(start, end):
                if norm_chars[idx] != "\n":
                    norm_chars[idx] = " "
                if chars[idx] != "\n":
                    chars[idx] = " "

        # Track whether previous line can start an indented code block so 4-space code blocks
        # are skipped and cannot open fake comments or rawtext spans.
        prev_can_start_indented = True
        in_indented = False
        cached_para_end = -1
        unclosed_tick_lens: set[int] = set()

        while i < n_norm:
            # At line start, check CommonMark fenced code opener/closer (0..3 spaces + >=3 ` or ~).
            if i == 0 or raw_norm[i - 1] == "\n":
                _advance_line_idx(i)
                line_end = line_starts[line_idx] + len(base_lines[line_idx])
                p = i
                bq_depth = 0
                while True:
                    sp = 0
                    while p + sp < line_end and sp < 3 and raw_norm[p + sp] == " ":
                        sp += 1
                    if p + sp < line_end and raw_norm[p + sp] == ">":
                        p += sp + 1
                        if p < line_end and raw_norm[p] == " ":
                            p += 1
                        bq_depth += 1
                        continue
                    break
                if in_fence_char and bq_depth < in_fence_bq:
                    in_fence_char = ""
                    in_fence_len = 0
                    in_fence_indent = 0
                    in_fence_bq = 0
                lead_cols = 0
                q_lead = p
                while q_lead < line_end and raw_norm[q_lead] in (" ", "\t"):
                    lead_cols += (4 - (lead_cols % 4)) if raw_norm[q_lead] == "\t" else 1
                    q_lead += 1
                line_body = raw_norm[q_lead:line_end].rstrip("\r\n")
                if not line_body:
                    if not in_fence_char:
                        prev_can_start_indented = True
                    i = line_end
                    continue
                if not in_fence_char and lead_cols >= 4 and (prev_can_start_indented or in_indented):
                    in_indented = True
                    prev_can_start_indented = False
                    i = line_end
                    continue
                in_indented = False
                if q_lead < line_end and raw_norm[q_lead] in ("`", "~"):
                    fch = raw_norm[q_lead]
                    q = q_lead
                    while q < line_end and raw_norm[q] == fch:
                        q += 1
                    flen = q - q_lead
                    rest = raw_norm[q:line_end].rstrip("\r\n")
                    if in_fence_char:
                        if (
                            fch == in_fence_char
                            and flen >= in_fence_len
                            and lead_cols <= in_fence_indent + 3
                            and not rest.strip(" \t")
                        ):
                            in_fence_char = ""
                            in_fence_len = 0
                            in_fence_indent = 0
                            in_fence_bq = 0
                            prev_can_start_indented = True
                        i = line_end
                        continue
                    if flen >= 3 and (fch == "~" or "`" not in rest):
                        in_fence_char = fch
                        in_fence_len = flen
                        in_fence_indent = lead_cols
                        in_fence_bq = bq_depth
                        prev_can_start_indented = False
                        i = line_end
                        continue
                if in_fence_char:
                    i = line_end
                    continue
                prev_can_start_indented = line_body.startswith("#")
            if in_fence_char:
                nl = raw_norm.find("\n", i)
                i = (nl + 1) if nl != -1 else n_norm
                continue

            # Find next interesting token (` or < or \n) via regex/find.
            jm = _INLINE_SCAN_STOP_RE.search(raw_norm, i)
            if not jm:
                break
            next_pos = jm.start()
            # Stop at next line boundary first if a newline precedes `next_pos` so fence state tracks every line.
            nl = raw_norm.find("\n", i, next_pos)
            if nl != -1:
                i = nl + 1
                continue
            i = next_pos
            ch = raw_norm[i]
            if ch == "`":
                if _is_escaped_at(raw_norm, i):
                    i += 1
                    continue
                j = i
                while j < n_norm and raw_norm[j] == "`":
                    j += 1
                tick_len = j - i
                # CommonMark inline code spans never cross blank lines (`\n\n` or `\n[ \t]*\n`) or ATX headings.
                # Bound search to the current paragraph (stop at blank line or heading line).
                # Cache paragraph end so repeated unclosed backticks in the same paragraph stay O(N).
                if j >= cached_para_end:
                    para_end = j
                    while para_end < n_norm:
                        nl2 = raw_norm.find("\n", para_end)
                        if nl2 == -1:
                            para_end = n_norm
                            break
                        nxt = nl2 + 1
                        if nxt >= n_norm:
                            para_end = n_norm
                            break
                        nxt_nl = raw_norm.find("\n", nxt)
                        nxt_line = raw_norm[nxt : (nxt_nl if nxt_nl != -1 else n_norm)]
                        if not nxt_line.strip(" \t\r") or nxt_line.lstrip(" ").startswith("#"):
                            para_end = nxt
                            break
                        para_end = nxt
                    cached_para_end = para_end
                    unclosed_tick_lens.clear()
                else:
                    para_end = cached_para_end
                if tick_len in unclosed_tick_lens:
                    i = j
                    continue
                k = j
                closed = -1
                while k < para_end:
                    bt = raw_norm.find("`", k, para_end)
                    if bt == -1:
                        break
                    r = bt
                    while r < para_end and raw_norm[r] == "`":
                        r += 1
                    if r - bt == tick_len:
                        closed = r
                        break
                    k = r
                if closed != -1:
                    # Skip over the inline code span (markdown-it-py + inline pass will mask it).
                    i = closed
                else:
                    unclosed_tick_lens.add(tick_len)
                    i = j
                continue
            # ch == "<"
            if raw_norm.startswith("<!--", i):
                if not no_comment_close:
                    end_c = _find_html5_comment_end(raw_norm, i, n_norm)
                    if end_c != -1:
                        # Blank the comment in both `norm_chars` (so fences/backticks inside it
                        # never leak into Markdown block/inline parsing) and `chars`.
                        _blank_both(i, end_c)
                        i = end_c
                        continue
                    no_comment_close = True
                i += 1
                continue
            tag_end, tag_name, self_closing = _match_inline_html_start_tag(raw_parser, raw_norm, i)
            if tag_end != -1:
                if not self_closing and tag_name in _HTML_RAWTEXT_TAGS and tag_name not in no_rawtext_close:
                    close_m = _HTML_RAWTEXT_CLOSE_RES[tag_name].search(raw_norm, tag_end)
                    if close_m:
                        gt = raw_norm.find(">", close_m.start())
                        close_end = (gt + 1) if gt != -1 else close_m.end()
                        # Neutralize rawtext content in `norm_chars` (keeping exact length/newlines
                        # and stopping at exact `>` of `</script>`/`</style>`) so nothing inside
                        # rawtext (fences, `<!--`, backticks, blank lines) can affect Markdown parsing
                        # while any trailing text/inline-code after `</script>` stays untouched!
                        for idx in range(tag_end, close_m.start()):
                            if norm_chars[idx] != "\n":
                                norm_chars[idx] = " "
                            if chars[idx] != "\n":
                                chars[idx] = " "
                        i = close_end
                        prev_can_start_indented = False
                        continue
                    no_rawtext_close.add(tag_name)
                i = tag_end
                continue
            i += 1
        comment_masked_norm = "".join(norm_chars)
        comment_masked_lines = [comment_masked_norm[s:e] for s, e in line_spans]

    # First parse discovers block boundaries (including closed code fences, headings, thematic
    # breaks) so a standalone `<INSTRUCTIONS ...>` line immediately after a closed code fence
    # is recognized as a block opener for indented code detection.
    first_tokens = _CODE_MASK_MD.parse("".join(comment_masked_lines))
    block_end_lines: set[int] = {0}
    in_code_lines: set[int] = set()
    for tok in first_tokens:
        if tok.type in (
            "fence",
            "code_block",
            "heading_open",
            "heading_close",
            "hr",
        ) and tok.map:
            block_end_lines.add(tok.map[1])
            if tok.type in ("fence", "code_block"):
                in_code_lines.update(range(tok.map[0], tok.map[1]))

    parse_lines = list(comment_masked_lines)
    blanked_any = False
    prev_is_boundary = True
    for line_idx, (start, end) in enumerate(line_spans):
        if line_idx in in_code_lines:
            prev_is_boundary = (line_idx + 1) in block_end_lines
            continue
        raw_line = comment_masked_lines[line_idx]
        has_nl = raw_line.endswith("\n")
        body = raw_line[:-1] if has_nl else raw_line
        if (prev_is_boundary or line_idx in block_end_lines) and _is_standalone_start_frame_line(body, target_tags):
            parse_lines[line_idx] = "\n" if has_nl else ""
            blanked_any = True
            prev_is_boundary = True
            continue
        prev_is_boundary = (not body.strip()) or ((line_idx + 1) in block_end_lines)

    tokens = _CODE_MASK_MD.parse("".join(parse_lines)) if blanked_any else first_tokens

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
        elif tok.type == "inline" and tok.map:
            # CommonMark splits headings, lists, blockquotes, fences, and paragraphs into separate
            # `inline` tokens, so backtick runs never pair across block or heading boundaries.
            s, e = _span_for_lines(tok.map[0], tok.map[1])
            seg = "".join(chars[s:e])
            if "`" not in seg:
                continue
            inline_parser = HTMLParser(convert_charrefs=False)
            inline_parser.rawdata = seg
            no_rawtext_close: set[str] = set()
            unclosed_inline_ticks: set[int] = set()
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
                    if tick_len in unclosed_inline_ticks:
                        i = j
                        continue
                    k = j
                    closed = -1
                    while k < seg_len:
                        bt = seg.find("`", k)
                        if bt == -1:
                            break
                        r = bt
                        while r < seg_len and seg[r] == "`":
                            r += 1
                        if r - bt == tick_len:
                            closed = r
                            break
                        k = r
                    if closed != -1:
                        _blank(s + i, s + closed)
                        i = closed
                    else:
                        unclosed_inline_ticks.add(tick_len)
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
