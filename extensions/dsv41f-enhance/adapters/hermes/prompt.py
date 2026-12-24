"""Ephemeral steering of real user messages in Hermes request payloads."""

from collections.abc import Mapping

_TEXT_TYPES = frozenset({None, "text", "input_text"})


def _append(text, suffix):
    sep = "" if text.endswith("\n\n") else "\n" if text.endswith("\n") else "\n\n"
    return text + sep + suffix


def _rewrite_content(content, suffix):
    if isinstance(content, str):
        return _append(content, suffix) if content.strip() and suffix not in content else content
    if not isinstance(content, list):
        return content
    last = None
    for i, part in enumerate(content):
        if not isinstance(part, Mapping) or part.get("type") not in _TEXT_TYPES:
            continue
        text = part.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        if suffix in text:
            return content
        last = i
    if last is None:
        return content
    next_content = content.copy()
    next_content[last] = {**content[last], "text": _append(content[last]["text"], suffix)}
    return next_content


def inject_user_turn_suffix(messages, suffix):
    if not suffix:
        return None
    next_messages = None
    for i, message in enumerate(messages):
        if not isinstance(message, Mapping) or message.get("role") != "user":
            continue
        if message.get("synthetic") or message.get("attribution") == "agent":
            continue
        source = message.get("source")
        if isinstance(source, Mapping) and isinstance(source.get("kind"), str) and source["kind"] != "user":
            continue
        content = message.get("content")
        rewritten = _rewrite_content(content, suffix)
        if rewritten is not content:
            if next_messages is None:
                next_messages = messages.copy()
            next_messages[i] = {**message, "content": rewritten}
    return next_messages
