"""Redaction and frame detection for transcript snippets."""

import re
from collections.abc import Sequence
from datetime import datetime
from html.parser import HTMLParser
from itertools import islice
from pathlib import Path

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
CODEX_FRAME_TAGS = frozenset({"instructions", "environment_context"})
OMP_REMINDER_TAGS = frozenset({"system-reminder", "system-notice"})
_AGENTS_MD_HEADER_PREFIX = "# AGENTS.md instructions"
EXIT_ERR_RE = re.compile(r"(?:Exit code|exit status|exited with code)[:\s]+([1-9]\d*)")
HIGH_SIGNAL_CMD_RE = re.compile(
    r"(?i)(memory|AGENTS\.md|CLAUDE\.md|gh\s+pr|git\s+worktree|git\s+branch|"
    r"tmux|doctor|install|junction|symlink|wsl|hook)"
)


class _FrameTagScanner(HTMLParser):
    """Collect exact character spans of named XML/HTML frame tags using stdlib HTMLParser."""

    def __init__(self, target_tags: frozenset[str], text: str) -> None:
        super().__init__(convert_charrefs=False)
        self._targets = target_tags
        self._text = text
        self._line_offsets = [0]
        for line in text.splitlines(keepends=True):
            self._line_offsets.append(self._line_offsets[-1] + len(line))
        self.events: list[tuple[str, str, int, int]] = []

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._line_offsets[line - 1] + col

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.casefold()
        if low in self._targets:
            start = self._offset()
            raw = self.get_starttag_text() or f"<{tag}>"
            self.events.append(("start", low, start, start + len(raw)))

    def handle_endtag(self, tag: str) -> None:
        low = tag.casefold()
        if low in self._targets:
            start = self._offset()
            gt = self._text.find(">", start)
            end = (gt + 1) if gt != -1 else start + len(f"</{tag}>")
            self.events.append(("end", low, start, end))


def _code_span_ranges(text: str) -> list[tuple[int, int]]:
    """Return (start, end) character spans of Markdown fenced and inline code regions."""
    ranges: list[tuple[int, int]] = []
    lines = text.splitlines(keepends=True)
    offset = 0
    fence_char: str | None = None
    fence_len = 0
    fence_start = 0

    for line in lines:
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        line_end = offset + len(line)
        if fence_char is None:
            if indent <= 3 and stripped and stripped[0] in ("`", "~"):
                ch = stripped[0]
                run = len(stripped) - len(stripped.lstrip(ch))
                if run >= 3 and (ch == "~" or "`" not in stripped[run:]):
                    fence_char = ch
                    fence_len = run
                    fence_start = offset
                    offset = line_end
                    continue
            # Scan inline backtick code spans on non-fenced lines.
            i = 0
            n = len(line)
            while i < n:
                if line[i] != "`":
                    i += 1
                    continue
                j = i
                while j < n and line[j] == "`":
                    j += 1
                tick_len = j - i
                k = j
                closed = -1
                while k < n:
                    if line[k] == "`":
                        m = k
                        while m < n and line[m] == "`":
                            m += 1
                        if m - k == tick_len:
                            closed = m
                            break
                        k = m
                    else:
                        k += 1
                if closed != -1:
                    ranges.append((offset + i, offset + closed))
                    i = closed
                else:
                    i = j
        else:
            if indent <= 3 and stripped.startswith(fence_char * fence_len):
                rest = stripped.lstrip(fence_char).strip()
                if not rest:
                    ranges.append((fence_start, line_end))
                    fence_char = None
                    fence_len = 0
        offset = line_end

    if fence_char is not None:
        ranges.append((fence_start, len(text)))
    return ranges


def _offset_in_ranges(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= pos < end for start, end in ranges)


def _strip_tagged_frames(
    text: str,
    target_tags: frozenset[str],
    *,
    strip_unclosed: bool,
    strip_trailing_ws: bool = False,
) -> str:
    """Strip balanced (and optionally unclosed) tagged frame blocks using HTMLParser depth tracking."""
    if not text or "<" not in text:
        return text
    scanner = _FrameTagScanner(target_tags, text)
    scanner.feed(text)
    scanner.close()
    if not scanner.events:
        return text

    code_ranges = _code_span_ranges(text)
    # Filter out tag tokens embedded inside fenced/inline code spans once a frame is open,
    # and track matching tag nesting depth so inner `<TAG>...</TAG>` cannot prematurely close outer.
    remove_ranges: list[tuple[int, int]] = []
    stack: list[tuple[str, int]] = []

    for kind, tag, start, end in scanner.events:
        if stack and _offset_in_ranges(start, code_ranges):
            continue
        if kind == "start":
            stack.append((tag, start))
        elif kind == "end" and stack:
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx][0] == tag:
                    _, frame_start = stack[idx]
                    del stack[idx:]
                    if not stack:
                        frame_end = end
                        if strip_trailing_ws:
                            while frame_end < len(text) and text[frame_end].isspace():
                                frame_end += 1
                        remove_ranges.append((frame_start, frame_end))
                    break

    if strip_unclosed and stack:
        remove_ranges.append((stack[0][1], len(text)))

    if not remove_ranges:
        return text

    out: list[str] = []
    cursor = 0
    for start, end in remove_ranges:
        if start > cursor:
            out.append(text[cursor:start])
        cursor = max(cursor, end)
    if cursor < len(text):
        out.append(text[cursor:])
    return "".join(out)


def strip_omp_reminders(text: str) -> str:
    """Strip `<system-reminder>` / `<system-notice>` frames (handling nested/embedded tags)."""
    return _strip_tagged_frames(text, OMP_REMINDER_TAGS, strip_unclosed=False, strip_trailing_ws=True)


def strip_codex_frames(text: str) -> str:
    """Strip Codex `<INSTRUCTIONS>` / `<environment_context>` frames and `# AGENTS.md instructions` preambles."""
    if not text:
        return ""
    # First handle `# AGENTS.md instructions` headers as plain string checks:
    # - if followed by `<INSTRUCTIONS>` (possibly after blank lines), drop only the header + whitespace;
    # - otherwise, drop from the header line through end-of-text (legacy unframed instructions block).
    # Strip tagged frames first so `# AGENTS.md instructions` headers embedded inside an
    # `<INSTRUCTIONS>` / `<environment_context>` block do not prematurely truncate text after it.
    unframed = _strip_tagged_frames(text, CODEX_FRAME_TAGS, strip_unclosed=True)
    lines = unframed.splitlines(keepends=True)
    raw_lines = text.splitlines(keepends=True)
    kept_lines: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].lstrip(" \t").startswith(_AGENTS_MD_HEADER_PREFIX):
            # If the original text had `<INSTRUCTIONS>` right after this header (already stripped),
            # drop just the header line and blank lines after it; otherwise drop through end-of-text.
            if _header_preceded_instructions(raw_lines, lines[i]):
                i += 1
                while i < n and not lines[i].strip():
                    i += 1
                continue
            break
        kept_lines.append(lines[i])
        i += 1

    return "".join(kept_lines)


def _header_preceded_instructions(raw_lines: list[str], header_line: str) -> bool:
    for idx, line in enumerate(raw_lines):
        if line == header_line:
            j = idx + 1
            while j < len(raw_lines) and not raw_lines[j].strip():
                j += 1
            if j < len(raw_lines) and raw_lines[j].lstrip(" \t").casefold().startswith("<instructions>"):
                return True
    return False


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
