"""Step formatting shared by the agent transcript adapters."""

import re

from .redact import (
    EXIT_ERR_RE,
    RegexPatterns,
    _text_blocks,
    matches_high_signal,
    redact_text,
    strip_user_prefixes,
)

ABNORMAL_STOP_REASONS = frozenset({"error", "length", "max_tokens", "aborted"})
DEFAULT_BRIEF_CHARS = 2400
DEFAULT_USER_STEP_CHARS = 1200
DEFAULT_ASST_STEP_CHARS = 1200
DEFAULT_LONG_READ_STREAK = 25

READ_ONLY_TOOL_NAMES = frozenset(
    {
        "read",
        "grep",
        "rg",
        "glob",
        "find",
        "ls",
        "list",
        "search",
        "inspect",
        "view",
        "cat",
        "head",
        "tail",
        "stat",
        "tree",
        "ast_grep",
        "web_search",
        "fetch",
        "webfetch",
    }
)
READ_ONLY_BASH_RE = re.compile(
    r"^\s*(?:cat|head|tail|ls|dir|find|fd|rg|grep|git\s+(?:status|log|diff|show|rev-parse)|"
    r"git\s+branch(?:\s+(?:--list(?:\s+\S+)?|--show-current|-a|--all|-r|--remotes|-v|-vv))*\s*$|"
    r"wc|stat|file|pwd|which|where|Get-ChildItem|Get-Content|Select-String)\b",
    re.IGNORECASE,
)
_SAFE_STDERR_REDIRECT_RE = re.compile(r"\b2>(?:&1|/dev/null)\b")
_SHELL_MUTATE_RE = re.compile(
    r"(?:&&|\|\||[;|`<>]|\$\(|--output\b|-delete\b|-exec\b|-execdir\b|\btee\b|\bsed\s+-i\b|\bperl\s+-i\b|"
    r"\bgit\s+branch\s+(?:-[dDmMcC]|--delete|--move|--copy)\b|"
    r"\b(?:rm|mv|cp|mkdir|rmdir|touch|chmod|chown)\b|\bgit\s+(?:commit|push|checkout|switch|reset|clean|add|apply|merge|rebase)\b)",
    re.IGNORECASE,
)
BRIEF_SECTION_RE = re.compile(
    r"(?im)^(?:#{1,4}\s+.*|"
    r"(?:goal|scope|task|requirements?|acceptance|verification|gates?|constraints?|non-?goals?|contract)\b.*:.*)$"
)
_BRIEF_TRUNC_SEP = "\n... [brief truncated] ...\n"


def is_read_only_tool(summary: str) -> bool:
    """Return True when a tool summary represents a read/search/inspect action."""
    raw = summary.strip()
    if not raw:
        return False
    name, sep, rest = raw.partition("(")
    low = name.strip().lower()
    if low in READ_ONLY_TOOL_NAMES:
        return True
    if low in ("bash", "exec", "shell") and sep:
        cmd = rest[:-1] if rest.endswith(")") else rest
        normalized = _SAFE_STDERR_REDIRECT_RE.sub("", cmd)
        if _SHELL_MUTATE_RE.search(normalized):
            return False
        return bool(READ_ONLY_BASH_RE.match(normalized))
    return False


def is_read_only_tool_call(name: str, inputs: object) -> bool:
    """Classify a raw (untruncated) tool call as read-only before summary clipping."""
    low = name.strip().lower()
    if low in READ_ONLY_TOOL_NAMES:
        return True
    if low in ("bash", "exec", "shell") and isinstance(inputs, dict):
        cmd = (
            str(inputs.get("command") or inputs.get("cmd") or "")
            .strip()
            .replace("\n", " ; ")
        )
        normalized = _SAFE_STDERR_REDIRECT_RE.sub("", cmd)
        if _SHELL_MUTATE_RE.search(normalized):
            return False
        return bool(READ_ONLY_BASH_RE.match(normalized))
    return False


def build_brief_excerpt(text: str, *, max_chars: int = DEFAULT_BRIEF_CHARS) -> str:
    """Build a structured brief excerpt bounded by ``max_chars`` (0 disables)."""
    if max_chars <= 0:
        return ""
    cleaned = text.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    sep_len = len(_BRIEF_TRUNC_SEP)
    if max_chars <= sep_len + 40:
        return cleaned[:max_chars].rstrip()
    lines = cleaned.splitlines()
    head_budget = int(max_chars * 0.65)
    tail_budget = max_chars - head_budget - sep_len
    head_parts: list[str] = []
    head_len = 0
    head_end = 0
    for idx, line in enumerate(lines):
        needed = len(line) + (1 if head_parts else 0)
        if head_parts and head_len + needed > head_budget:
            break
        head_parts.append(line)
        head_len += needed
        head_end = idx + 1
    if not head_parts:
        return cleaned[:max_chars].rstrip()
    head_text = "\n".join(head_parts)
    if len(head_text) > head_budget:
        head_text = head_text[:head_budget].rstrip()
    remaining = lines[head_end:]
    if not remaining:
        # Single-line or first-line-overflow brief: keep head + tail using full budget.
        if tail_budget > 40:
            tail_text = cleaned[-tail_budget:].lstrip()
            combined = f"{head_text}{_BRIEF_TRUNC_SEP}{tail_text}"
            return combined[:max_chars].rstrip()
        return cleaned[:max_chars].rstrip()
    # Preserve key section headers/acceptance lines from the remainder when space permits.
    key_parts: list[str] = []
    key_len = 0
    if tail_budget > 40 and remaining:
        selected_idx: list[int] = []
        for i, line in enumerate(remaining):
            if BRIEF_SECTION_RE.match(line.strip()):
                selected_idx.append(i)
                if i + 1 < len(remaining) and remaining[i + 1].strip():
                    selected_idx.append(i + 1)
        seen_idx: set[int] = set()
        for i in selected_idx:
            if i in seen_idx:
                continue
            seen_idx.add(i)
            line = remaining[i]
            needed = len(line) + (1 if key_parts else 0)
            if key_len + needed > tail_budget:
                break
            key_parts.append(line)
            key_len += needed
        if not key_parts:
            tail_text = cleaned[-tail_budget:].lstrip()
            combined = f"{head_text}{_BRIEF_TRUNC_SEP}{tail_text}"
            return combined[:max_chars].rstrip()
        combined = f"{head_text}{_BRIEF_TRUNC_SEP}" + "\n".join(key_parts)
        return combined[:max_chars].rstrip()
    return cleaned[:max_chars].rstrip()


def split_model_identity(provider: str, model: str) -> tuple[str, str]:
    """Normalize ``provider`` and ``model``, splitting ``provider/model`` when unsplit."""
    provider = provider.strip()
    model = model.strip()
    if not provider and "/" in model and not model.startswith("/"):
        head, _, tail = model.partition("/")
        if head.strip() and tail.strip():
            return head.strip(), tail.strip()
    return provider, model


def is_abnormal_stop(stop_reason: str, error_message: str) -> bool:
    """Return True when an assistant turn ended abnormally, without redacting text."""
    return stop_reason.casefold() in ABNORMAL_STOP_REASONS or bool(
        error_message.strip()
    )


def stop_note(
    stop_reason: str, error_message: str, extra_redact: RegexPatterns | None
) -> str:
    if not is_abnormal_stop(stop_reason, error_message):
        return ""
    note = f"stop={stop_reason or 'error'}"
    if (
        detail := redact_text(error_message, extra_redact)
        .replace("\n", " ")
        .strip()[:160]
    ):
        note += f": {detail}"
    return note


def prepare_user_text(
    text: str,
    extra_redact: RegexPatterns | None,
    strip_prefixes: RegexPatterns = (),
) -> str:
    # Strip caller-configured prefixes first (discarded), then redact the surviving body.
    # Also strip again after redact_text in case a caller targets a redacted/normalized prefix.
    stripped = strip_user_prefixes(text, strip_prefixes)
    redacted = redact_text(stripped, extra_redact)
    return strip_user_prefixes(redacted, strip_prefixes).strip()


def user_step(
    line: int,
    text: str,
    extra_redact: RegexPatterns | None,
    *,
    strip_prefixes: RegexPatterns = (),
    max_chars: int = DEFAULT_USER_STEP_CHARS,
) -> dict | None:
    cleaned = prepare_user_text(text, extra_redact, strip_prefixes)
    if not cleaned:
        return None
    snippet = cleaned[:max_chars] + (
        f" ... [+{len(cleaned) - max_chars} chars]" if len(cleaned) > max_chars else ""
    )
    return {
        "line": line,
        "pivot": True,
        "kind": "user",
        "raw_user_text": cleaned,
        "text": f"[L{line} USER] {snippet}",
    }


def assistant_step(
    line: int,
    text: str,
    extra_redact: RegexPatterns | None,
    *,
    pivot: bool = False,
    note: str = "",
    max_chars: int = DEFAULT_ASST_STEP_CHARS,
    pending_tool: bool = False,
) -> dict:
    text = redact_text(text, extra_redact)
    if len(text) > max_chars:
        head = int(max_chars * 0.6)
        tail = max_chars - head - 5
        snippet = text[:head] + " ... " + text[-tail:]
    else:
        snippet = text
    label = f"[L{line} ASST] " + (f"[{note}] " if note else "")
    step = {"line": line, "pivot": pivot, "kind": "assistant", "text": label + snippet}
    if pending_tool:
        step["pending_tool"] = True
    return step


def assistant_stop_step(line: int, note: str) -> dict:
    return {
        "line": line,
        "pivot": True,
        "kind": "assistant_stop",
        "text": f"[L{line} ASST_STOP {note}]",
    }


def tool_result_step(
    line: int,
    call_line: int,
    summary: str,
    content: object,
    error: bool,
    extra_redact: RegexPatterns | None,
    extra_high_signal: RegexPatterns = (),
    *,
    read_only: bool | None = None,
    text_errors: bool = True,
) -> dict:
    text = _text_blocks(content).strip()
    special = matches_high_signal(summary, extra_high_signal)
    is_ro = is_read_only_tool(summary) if read_only is None else read_only
    summary = redact_text(summary, extra_redact)
    if error or (text_errors and EXIT_ERR_RE.search(text)):
        text = redact_text(text, extra_redact)
        snippet = text[:340] + (" ... " + text[-220:] if len(text) > 600 else "")
        return {
            "line": line,
            "pivot": True,
            "kind": "tool_error",
            "text": f"[L{call_line}->{line} TOOL_ERR {summary}] {snippet}",
        }
    if special:
        snippet = redact_text(text, extra_redact)[:200].replace("\n", " | ")
        return {
            "line": line,
            "pivot": False,
            "kind": "tool_special",
            "read_only": is_ro,
            "text": f"[L{call_line}->{line} TOOL_OK {summary}] {snippet}",
        }
    return {
        "line": line,
        "pivot": False,
        "compact_ok": True,
        "kind": "tool_ok",
        "read_only": is_ro,
        "text": f"[L{call_line} TOOL_OK {summary[:75]}]",
    }
