"""Quote-aware shell lexer mirroring core/lexer.mjs."""

from __future__ import annotations

import re
from typing import Any

_START_OPERATORS: tuple[str, ...] = (
    "2>&1",
    "1>&2",
    ">&2",
    ">&1",
    ">&-",
    "<&-",
    "1>>",
    "2>>",
    "<<-",
    "<<<",
    "&>>",
    "&&",
    "||",
    ">>",
    "<<",
    "&>",
    ">&",
    "1>",
    "2>",
    "|",
    ";",
    "&",
    ">",
    "<",
    "\n",
)
_WORD_STOP_CHARS = frozenset({" ", "\t", "\r", "\n", "|", ";", "&", ">", "<"})
_STAGE_BOUNDARY_OPS = frozenset({"|", ";", "&&", "||", "&", "\n"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_LEXER_WRAPPER_COMMANDS = frozenset({"env", "sudo", "command", "nohup", "time", "nice"})
_POWERSHELL_COMMANDS = frozenset({"pwsh", "powershell"})


def command_basename(raw: str) -> str:
    """Normalize a command executable word to its lowercase basename without `.exe`."""
    normalized = raw.replace("\\", "/")
    base = normalized[normalized.rfind("/") + 1 :].lower()
    return base[:-4] if base.endswith(".exe") else base


def _match_operator(command: str, pos: int) -> str | None:
    for op in _START_OPERATORS:
        if command.startswith(op, pos):
            return op
    return None


def parse_shell_quotes(command: str, *, powershell: bool = False) -> list[dict[str, Any]]:
    """Quote-aware POSIX-like shell lexer / state machine mirroring core/lexer.mjs."""
    if not isinstance(command, str) or not command:
        return []

    force_powershell = bool(powershell)
    length = len(command)
    tokens: list[dict[str, Any]] = []
    pending_heredocs: list[tuple[str, bool, dict[str, Any]]] = []
    expect_heredoc_delim: bool | None = None
    stage_is_powershell = force_powershell
    stage_command_seen = False
    i = 0

    while i < length:
        ch = command[i]

        if ch in (" ", "\t", "\r"):
            i += 1
            continue

        # Skip top-level POSIX backslash line continuations (`\` + LF or CRLF).
        if not force_powershell and ch == "\\" and i + 1 < length:
            if command[i + 1] == "\n":
                i += 2
                continue
            if command[i + 1] == "\r" and i + 2 < length and command[i + 2] == "\n":
                i += 3
                continue

        if ch == "#":
            while i < length and command[i] != "\n":
                i += 1
            continue

        if ch == "\n":
            nl_start = i
            i += 1
            expect_heredoc_delim = None
            stage_is_powershell = force_powershell
            stage_command_seen = False
            if pending_heredocs:
                queued = pending_heredocs[:]
                pending_heredocs.clear()
                for delim, strip_tabs, placeholder in queued:
                    body_start = i
                    body_lines: list[str] = []
                    while i < length:
                        line_start = i
                        nl = command.find("\n", i)
                        if nl == -1:
                            nl = length
                        raw_line = command[line_start:nl].rstrip("\r")
                        i = nl + 1 if nl < length else length
                        cmp_line = raw_line.lstrip("\t") if strip_tabs else raw_line
                        if cmp_line == delim:
                            break
                        body_lines.append(raw_line)
                    body = "\n".join(body_lines)
                    placeholder["text"] = body
                    placeholder["value"] = body
                    placeholder["start"] = body_start
                    placeholder["end"] = i
            tokens.append(
                {
                    "kind": "operator",
                    "text": "\n",
                    "value": "\n",
                    "start": nl_start,
                    "end": nl_start + 1,
                    "spans": [],
                }
            )
            continue

        op = _match_operator(command, i)
        if op is not None:
            tokens.append(
                {
                    "kind": "operator",
                    "text": op,
                    "value": op,
                    "start": i,
                    "end": i + len(op),
                    "spans": [],
                }
            )
            if op in ("<<", "<<-"):
                expect_heredoc_delim = op == "<<-"
            else:
                expect_heredoc_delim = None
            if op in _STAGE_BOUNDARY_OPS:
                stage_is_powershell = force_powershell
                stage_command_seen = False
            i += len(op)
            continue

        word_start = i
        spans: list[dict[str, Any]] = []
        word_parts: list[str] = []

        while i < length:
            c = command[i]
            if c in _WORD_STOP_CHARS:
                break

            if c == "'":
                span_start = i
                i += 1
                inner_start = i
                while i < length and command[i] != "'":
                    i += 1
                raw = command[inner_start:i]
                if i < length and command[i] == "'":
                    i += 1
                spans.append(
                    {
                        "quote": "single",
                        "raw": raw,
                        "value": raw,
                        "start": span_start,
                        "end": i,
                        "hasUnescapedBacktick": False,
                        "hasUnescapedCommandSub": False,
                    }
                )
                word_parts.append(raw)
                continue

            if c == '"':
                span_start = i
                i += 1
                inner_start = i
                span_chars: list[str] = []
                has_backtick = False
                has_command_sub = False

                while i < length and command[i] != '"':
                    cur = command[i]
                    if force_powershell:
                        if cur == "`":
                            if i + 1 < length:
                                span_chars.append(command[i + 1])
                                i += 2
                            else:
                                span_chars.append(cur)
                                i += 1
                            continue
                        if cur == "$" and i + 1 < length and command[i + 1] == "(":
                            # In PowerShell, `$((...))` is still a real subexpression.
                            has_command_sub = True
                            span_chars.append(cur)
                            i += 1
                            continue
                        span_chars.append(cur)
                        i += 1
                        continue

                    if cur == "\\" and i + 1 < length:
                        nxt = command[i + 1]
                        if nxt in ('"', "\\", "`", "$"):
                            span_chars.append(nxt)
                            i += 2
                            continue
                        if nxt == "\n":
                            i += 2
                            continue
                        if nxt == "\r" and i + 2 < length and command[i + 2] == "\n":
                            i += 3
                            continue
                        span_chars.append(cur + nxt)
                        i += 2
                        continue
                    if cur == "`":
                        if stage_is_powershell:
                            if i + 1 < length and command[i + 1] == "$":
                                span_chars.append("`$")
                                i += 2
                                continue
                            span_chars.append(cur)
                            i += 1
                            continue
                        has_backtick = True
                        span_chars.append(cur)
                        i += 1
                        continue
                    if cur == "$" and i + 1 < length and command[i + 1] == "(":
                        if (
                            not stage_is_powershell
                            and i + 2 < length
                            and command[i + 2] == "("
                        ):
                            span_chars.append("$((")
                            i += 3
                            continue
                        has_command_sub = True
                        span_chars.append(cur)
                        i += 1
                        continue
                    span_chars.append(cur)
                    i += 1

                raw = command[inner_start:i]
                if i < length and command[i] == '"':
                    i += 1
                span_val = "".join(span_chars)
                spans.append(
                    {
                        "quote": "double",
                        "raw": raw,
                        "value": span_val,
                        "start": span_start,
                        "end": i,
                        "hasUnescapedBacktick": has_backtick,
                        "hasUnescapedCommandSub": has_command_sub,
                    }
                )
                word_parts.append(span_val)
                continue

            span_start = i
            span_chars = []
            has_backtick = False
            has_command_sub = False

            while i < length:
                cur = command[i]
                if cur in _WORD_STOP_CHARS or cur in ("'", '"'):
                    break
                if force_powershell:
                    if cur == "`" and i + 1 < length:
                        span_chars.append(command[i + 1])
                        i += 2
                        continue
                    if cur == "$" and i + 1 < length and command[i + 1] == "(":
                        has_command_sub = True
                    span_chars.append(cur)
                    i += 1
                    continue
                if cur == "\\" and i + 1 < length:
                    nxt = command[i + 1]
                    if nxt == "\n":
                        i += 2
                        continue
                    if nxt == "\r" and i + 2 < length and command[i + 2] == "\n":
                        i += 3
                        continue
                    span_chars.append(nxt)
                    i += 2
                    continue
                if cur == "`":
                    if not stage_is_powershell:
                        has_backtick = True
                elif cur == "$" and i + 1 < length and command[i + 1] == "(":
                    if (
                        not stage_is_powershell
                        and i + 2 < length
                        and command[i + 2] == "("
                    ):
                        span_chars.append("$((")
                        i += 3
                        continue
                    has_command_sub = True
                span_chars.append(cur)
                i += 1

            raw = command[span_start:i]
            if raw:
                span_val = "".join(span_chars)
                spans.append(
                    {
                        "quote": "none",
                        "raw": raw,
                        "value": span_val,
                        "start": span_start,
                        "end": i,
                        "hasUnescapedBacktick": has_backtick,
                        "hasUnescapedCommandSub": has_command_sub,
                    }
                )
                word_parts.append(span_val)

        if not spans:
            continue

        word_value = "".join(word_parts)
        tokens.append(
            {
                "kind": "word",
                "text": command[word_start:i],
                "value": word_value,
                "start": word_start,
                "end": i,
                "spans": spans,
            }
        )

        if expect_heredoc_delim is not None:
            placeholder: dict[str, Any] = {
                "kind": "heredoc",
                "text": "",
                "value": "",
                "start": i,
                "end": i,
                "spans": [],
            }
            tokens.append(placeholder)
            pending_heredocs.append((word_value, expect_heredoc_delim, placeholder))
            expect_heredoc_delim = None
        elif (
            not stage_command_seen
            and not force_powershell
            and not _ENV_ASSIGN_RE.match(word_value)
        ):
            base = command_basename(word_value)
            if base not in _LEXER_WRAPPER_COMMANDS:
                stage_command_seen = True
                if base in _POWERSHELL_COMMANDS:
                    stage_is_powershell = True

    if pending_heredocs:
        unfilled_ids = {id(item[2]) for item in pending_heredocs}
        return [tok for tok in tokens if id(tok) not in unfilled_ids]

    return tokens
