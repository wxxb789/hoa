"""Step formatting shared by the agent transcript adapters."""

from .redact import EXIT_ERR_RE, RegexPatterns, _text_blocks, matches_high_signal, redact_text

ABNORMAL_STOP_REASONS = frozenset({"error", "length", "max_tokens", "aborted"})


def split_model_identity(provider: str, model: str) -> tuple[str, str]:
    """Normalize ``provider`` and ``model``, splitting ``provider/model`` when unsplit."""
    provider = provider.strip()
    model = model.strip()
    if not provider and "/" in model and not model.startswith("/"):
        head, _, tail = model.partition("/")
        if head.strip() and tail.strip():
            return head.strip(), tail.strip()
    return provider, model


def stop_note(stop_reason: str, error_message: str, extra_redact: RegexPatterns | None) -> str:
    if stop_reason.casefold() not in ABNORMAL_STOP_REASONS and not error_message.strip():
        return ""
    note = f"stop={stop_reason or 'error'}"
    if detail := redact_text(error_message, extra_redact).replace("\n", " ").strip()[:160]:
        note += f": {detail}"
    return note


def user_step(line: int, text: str, extra_redact: RegexPatterns | None) -> dict:
    return {"line": line, "pivot": True, "kind": "user", "text": f"[L{line} USER] " + redact_text(text, extra_redact)[:560]}


def assistant_step(
    line: int, text: str, extra_redact: RegexPatterns | None, *, pivot: bool = False, note: str = "",
) -> dict:
    text = redact_text(text, extra_redact)
    snippet = text[:360] + " ... " + text[-260:] if len(text) > 660 else text
    label = f"[L{line} ASST] " + (f"[{note}] " if note else "")
    return {"line": line, "pivot": pivot, "kind": "assistant", "text": label + snippet}


def assistant_stop_step(line: int, note: str) -> dict:
    return {"line": line, "pivot": True, "kind": "assistant_stop", "text": f"[L{line} ASST_STOP {note}]"}


def tool_result_step(
    line: int, call_line: int, summary: str, content: object, error: bool, extra_redact: RegexPatterns | None,
    extra_high_signal: RegexPatterns = (),
) -> dict:
    text = _text_blocks(content).strip()
    special = matches_high_signal(summary, extra_high_signal)
    summary = redact_text(summary, extra_redact)
    if error or EXIT_ERR_RE.search(text):
        text = redact_text(text, extra_redact)
        snippet = text[:340] + (" ... " + text[-220:] if len(text) > 600 else "")
        return {
            "line": line, "pivot": True, "kind": "tool_error",
            "text": f"[L{call_line}->{line} TOOL_ERR {summary}] {snippet}",
        }
    if special:
        snippet = redact_text(text, extra_redact)[:200].replace("\n", " | ")
        return {
            "line": line, "pivot": False, "kind": "tool_special",
            "text": f"[L{call_line}->{line} TOOL_OK {summary}] {snippet}",
        }
    return {
        "line": line, "pivot": False, "compact_ok": True, "kind": "tool_ok",
        "text": f"[L{call_line} TOOL_OK {summary[:75]}]",
    }
