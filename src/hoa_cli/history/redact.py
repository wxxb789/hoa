"""Redaction and frame detection for transcript snippets."""

import re
from collections.abc import Sequence
from datetime import datetime
from html.parser import HTMLParser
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
_ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_GENERIC_HTML_TAG_RE = re.compile(r"</?([A-Za-z][A-Za-z0-9:._-]*)(?=[\s/>])")
_HTML_RAWTEXT_TAGS = frozenset({"script", "style"})


def _make_code_mask_md() -> MarkdownIt:
    """CommonMark parser for code-region masking with HTML blocks disabled except closed comments."""
    md = MarkdownIt("commonmark").disable(["html_block", "html_inline"])

    def _closed_comment_block(state, start_line: int, end_line: int, silent: bool) -> bool:
        pos = state.bMarks[start_line] + state.tShift[start_line]
        if state.sCount[start_line] - state.blkIndent >= 4:
            return False
        if not state.src.startswith("<!--", pos):
            return False
        search_from = pos + 4
        close_line: int | None = None
        close_end: int | None = None
        for ln in range(start_line, end_line):
            ls = max(search_from, state.bMarks[ln]) if ln == start_line else state.bMarks[ln]
            le = state.eMarks[ln]
            hit = state.src.find("-->", ls, le)
            if hit != -1:
                close_line = ln
                close_end = hit + 3
                break
        if close_line is None or close_end is None:
            return False
        # Single-line comment with trailing content on the same line stays inline so a same-line
        # frame opener after `-->` is not swallowed.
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

    def _closed_comment_inline(state, silent: bool) -> bool:
        pos = state.pos
        if not state.src.startswith("<!--", pos):
            return False
        end = state.src.find("-->", pos + 4, state.posMax)
        if end == -1:
            return False
        if not silent:
            tok = state.push("html_comment_inline", "", 0)
            tok.content = state.src[pos : end + 3]
        state.pos = end + 3
        return True

    md.block.ruler.before(
        "fence",
        "html_comment_block",
        _closed_comment_block,
        {"alt": ["paragraph", "reference", "blockquote"]},
    )
    md.inline.ruler.before("backticks", "html_comment_inline", _closed_comment_inline)
    return md


_CODE_MASK_MD = _make_code_mask_md()
EXIT_ERR_RE = re.compile(r"(?:Exit code|exit status|exited with code)[:\s]+([1-9]\d*)")
HIGH_SIGNAL_CMD_RE = re.compile(
    r"(?i)(memory|AGENTS\.md|CLAUDE\.md|gh\s+pr|git\s+worktree|git\s+branch|"
    r"tmux|doctor|install|junction|symlink|wsl|hook)"
)


class _FrameTagScanner(HTMLParser):
    """Collect exact character spans of named XML/HTML frame tags using stdlib HTMLParser."""

    def __init__(self, target_tags: frozenset[str], masked_text: str) -> None:
        super().__init__(convert_charrefs=False)
        self._targets_lower = frozenset(tag.casefold() for tag in target_tags)
        self._text = masked_text
        # HTMLParser.getpos() counts line breaks strictly by '\n' (LF).
        self._line_offsets = _lf_line_offsets(masked_text)
        self.events: list[tuple[str, str, int, int]] = []

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._line_offsets[line - 1] + col

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.casefold()
        if low in self._targets_lower:
            start = self._offset()
            raw = self.get_starttag_text() or f"<{tag}>"
            self.events.append(("start", low, start, start + len(raw)))

    def handle_endtag(self, tag: str) -> None:
        low = tag.casefold()
        if low in self._targets_lower:
            start = self._offset()
            gt = self._text.find(">", start)
            end = (gt + 1) if gt != -1 else start + len(f"</{tag}>")
            self.events.append(("end", low, start, end))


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

    tag_alt = "|".join(re.escape(tag) for tag in sorted(target_tags, key=len, reverse=True))
    start_tag_re = re.compile(rf"<(?:{tag_alt})(?=[\s/>])")

    def _is_standalone_start_frame_line(body: str) -> bool:
        """True iff `body` is 0..3 leading spaces + one complete target start tag (respecting
        quoted attributes that may contain `>`) + optional trailing whitespace."""
        stripped = body.lstrip(" ")
        if len(body) - len(stripped) > 3:
            return False
        m = start_tag_re.match(stripped)
        if not m:
            return False
        idx = m.end()
        n = len(stripped)
        quote: str | None = None
        while idx < n:
            ch = stripped[idx]
            if quote is not None:
                if ch == quote:
                    quote = None
            else:
                if ch in ('"', "'"):
                    quote = ch
                elif ch == ">":
                    return not stripped[idx + 1 :].strip(" \t\r")
            idx += 1
        return False

    def _is_escaped_at(seg: str, idx: int) -> bool:
        bs = 0
        k = idx - 1
        while k >= 0 and seg[k] == "\\":
            bs += 1
            k -= 1
        return (bs % 2) == 1

    parse_lines: list[str] = []
    prev_starts_block = True
    for start, end in line_spans:
        raw_line = text[start:end]
        has_nl = raw_line.endswith("\n")
        body = raw_line[:-1] if has_nl else raw_line
        if prev_starts_block and _is_standalone_start_frame_line(body):
            parse_lines.append("\n" if has_nl else "")
            prev_starts_block = True
            continue
        # Keep CRLF line endings intact but neutralize bare CR so markdown-it-py line indices
        # stay 1-to-1 with LF line offsets.
        if body.endswith("\r"):
            clean = body[:-1].replace("\r", " ") + "\r"
        else:
            clean = body.replace("\r", " ")
        parse_lines.append(clean + ("\n" if has_nl else ""))
        prev_starts_block = (not body.strip()) or bool(_ATX_HEADING_RE.match(body))
    parse_src = "".join(parse_lines)

    chars = list(text)

    def _blank(start: int, end: int) -> None:
        for idx in range(start, end):
            if chars[idx] != "\n":
                chars[idx] = " "

    def _span_for_lines(l0: int, l1: int) -> tuple[int, int]:
        l0 = max(0, min(l0, len(line_spans) - 1))
        l1 = max(l0 + 1, min(l1, len(line_spans)))
        return line_spans[l0][0], line_spans[l1 - 1][1]

    for tok in _CODE_MASK_MD.parse(parse_src):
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
            if "`" not in seg and "<!--" not in seg:
                continue
            i = 0
            seg_len = len(seg)
            while i < seg_len:
                # Closed inline HTML comments must be masked before inline backticks so backticks
                # or fence markers inside `<!-- ... -->` cannot open code spans.
                if seg.startswith("<!--", i):
                    end_c = seg.find("-->", i + 4)
                    if end_c != -1:
                        _blank(s + i, s + end_c + 3)
                        i = end_c + 3
                        continue
                if seg[i] != "`":
                    i += 1
                    continue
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

    return "".join(chars)


def _isolate_frame_tags(text: str, target_tags: frozenset[str]) -> str:
    """Mask HTML comments, non-frame HTML tags (including quoted attributes), rawtext elements,
    and bogus declarations so only real exact-case frame tags reach HTMLParser.

    Preserves exact string length and every `\\n` offset.
    """
    tag_alt = "|".join(re.escape(tag) for tag in sorted(target_tags, key=len, reverse=True))
    target_start_re = re.compile(rf"<(?:{tag_alt})(?=[\s/>])")
    target_end_re = re.compile(rf"</(?:{tag_alt})(?=[\s>])")
    chars = list(text)
    n = len(text)

    def _blank(start: int, end: int) -> None:
        for idx in range(start, end):
            if chars[idx] != "\n":
                chars[idx] = " "

    def _find_tag_end(start_after_name: int, *, stop_at_unquoted_lt: bool = False) -> int:
        idx = start_after_name
        quote: str | None = None
        while idx < n:
            ch = text[idx]
            if quote is not None:
                if ch == quote:
                    quote = None
            else:
                if ch in ('"', "'"):
                    quote = ch
                elif ch == "<" and stop_at_unquoted_lt:
                    return -1
                elif ch == ">":
                    return idx + 1
            idx += 1
        return -1

    pos = 0
    while pos < n:
        idx = text.find("<", pos)
        if idx == -1:
            break
        # 1. Closed HTML comment `<!-- ... -->` only; an unclosed `<!--` neutralizes just its own
        #    `<` so it never swallows subsequent real frame openers.
        if text.startswith("<!--", idx):
            end = text.find("-->", idx + 4)
            if end != -1:
                _blank(idx, end + 3)
                pos = end + 3
            else:
                _blank(idx, idx + 1)
                pos = idx + 1
            continue
        # 2. Exact-case target start tag (keep intact; advance past its closing `>` respecting quotes).
        m = target_start_re.match(text, idx)
        if m:
            end = _find_tag_end(m.end())
            if end != -1:
                pos = end
                continue
            _blank(idx, idx + 1)
            pos = idx + 1
            continue
        # 3. Exact-case target end tag.
        m = target_end_re.match(text, idx)
        if m:
            end = _find_tag_end(m.end(), stop_at_unquoted_lt=True)
            if end != -1:
                pos = end
                continue
            _blank(idx, idx + 1)
            pos = idx + 1
            continue
        # 4. Non-frame HTML tag: stop if an unquoted `<` appears (malformed `<div\n<INSTRUCTIONS>`)
        #    so malformed tags never swallow subsequent real frame openers.
        m = _GENERIC_HTML_TAG_RE.match(text, idx)
        if m:
            end = _find_tag_end(m.end(), stop_at_unquoted_lt=True)
            if end != -1:
                tag_name = m.group(1).casefold()
                is_open = not text.startswith("</", idx)
                is_self_close = text[end - 2 : end] == "/>"
                if is_open and not is_self_close and tag_name in _HTML_RAWTEXT_TAGS:
                    close_re = re.compile(rf"</{re.escape(tag_name)}\s*>", re.IGNORECASE)
                    cm = close_re.search(text, end)
                    if cm:
                        _blank(idx, cm.end())
                        pos = cm.end()
                        continue
                _blank(idx, end)
                pos = end
                continue
        # 5. Any declaration/PI/bogus/math `<` (e.g. `<![lorem]>`, `a < b`).
        _blank(idx, idx + 1)
        pos = idx + 1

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
    masked = _isolate_frame_tags(_mask_markdown_code(text, target_tags), target_tags)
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
