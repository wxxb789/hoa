"""Inline script analysis and build/test producer classification for Hermes guard.py."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

PYTHON_RUNNERS = frozenset({"python", "python3", "py"})
_PYTHON_TEST_MODULES = frozenset({"pytest", "unittest"})
DEFAULT_BUILD_TEST_SUBCOMMANDS: dict[str, list[str]] = {
    "go": ["test", "build", "vet", "run", "generate"],
    "cargo": ["test", "build", "check", "clippy", "bench", "run", "doc"],
    "npm": ["test", "t", "run", "build", "ci"],
    "pnpm": ["test", "run", "build", "exec"],
    "yarn": ["test", "run", "build"],
    "bun": ["test", "run", "build"],
    "uv": ["build"],
    "dotnet": ["test", "build", "run", "publish", "restore"],
    "mix": ["test", "compile", "check", "credo", "dialyzer"],
}


def _is_python_fstring_prefix(code: str, quote_idx: int) -> bool:
    start = quote_idx
    while start > 0 and code[start - 1].isascii() and code[start - 1].isalpha():
        start -= 1
    if start == quote_idx:
        return False
    if start > 0 and (
        code[start - 1] == "_" or (code[start - 1].isascii() and code[start - 1].isdigit())
    ):
        return False
    return code[start:quote_idx].lower() in ("f", "rf", "fr")


def _scan_executable_segment(
    code: str,
    mask: bytearray,
    start_idx: int,
    is_python: bool,
    stop_on_close_brace: bool,
) -> int:
    length = len(code)
    i = start_idx
    brace_depth = 0

    while i < length:
        ch = code[i]

        if stop_on_close_brace:
            if ch == "{":
                brace_depth += 1
                mask[i] = 1
                i += 1
                continue
            if ch == "}":
                if brace_depth == 0:
                    return i + 1
                brace_depth -= 1
                mask[i] = 1
                i += 1
                continue

        if is_python and ch == "#":
            while i < length and code[i] != "\n":
                i += 1
            continue
        if not is_python and ch == "/" and i + 1 < length and code[i + 1] == "/":
            i += 2
            while i < length and code[i] != "\n":
                i += 1
            continue
        if not is_python and ch == "/" and i + 1 < length and code[i + 1] == "*":
            i += 2
            while i + 1 < length and not (code[i] == "*" and code[i + 1] == "/"):
                i += 1
            i = min(length, i + 2)
            continue

        if (
            is_python
            and ch in ("'", '"')
            and i + 2 < length
            and code[i + 1] == ch
            and code[i + 2] == ch
        ):
            q = ch
            is_fstring = _is_python_fstring_prefix(code, i)
            is_raw = is_fstring and i > 0 and (
                code[i - 1].lower() == "r" or (i > 1 and code[i - 2].lower() == "r")
            )
            i += 3
            while i < length:
                if code[i] == "\\" and i + 1 < length and (
                    not is_raw or code[i + 1] in (q, "\\")
                ):
                    i += 2
                    continue
                if is_fstring and code[i] == "{":
                    if i + 1 < length and code[i + 1] == "{":
                        i += 2
                        continue
                    i = _scan_executable_segment(code, mask, i + 1, True, True)
                    continue
                if is_fstring and code[i] == "}" and i + 1 < length and code[i + 1] == "}":
                    i += 2
                    continue
                if i + 2 < length and code[i] == q and code[i + 1] == q and code[i + 2] == q:
                    i += 3
                    break
                i += 1
            continue

        if ch in ("'", '"') or (not is_python and ch == "`"):
            q = ch
            is_template = not is_python and q == "`"
            is_fstring = is_python and _is_python_fstring_prefix(code, i)
            is_raw = is_fstring and i > 0 and (
                code[i - 1].lower() == "r" or (i > 1 and code[i - 2].lower() == "r")
            )
            i += 1
            while i < length:
                if code[i] == "\\" and i + 1 < length and (
                    not is_raw or code[i + 1] in (q, "\\")
                ):
                    i += 2
                    continue
                if is_template and code[i] == "$" and i + 1 < length and code[i + 1] == "{":
                    i = _scan_executable_segment(code, mask, i + 2, False, True)
                    continue
                if is_fstring and code[i] == "{":
                    if i + 1 < length and code[i + 1] == "{":
                        i += 2
                        continue
                    i = _scan_executable_segment(code, mask, i + 1, True, True)
                    continue
                if is_fstring and code[i] == "}" and i + 1 < length and code[i + 1] == "}":
                    i += 2
                    continue
                if code[i] == q:
                    i += 1
                    break
                i += 1
            continue

        mask[i] = 1
        i += 1

    return i


def _build_executable_code_mask(code: str, is_python: bool) -> bytearray:
    mask = bytearray(len(code))
    _scan_executable_segment(code, mask, 0, is_python, False)
    return mask


def has_executable_write_call(
    code: str,
    patterns: list[re.Pattern[str]],
    is_python: bool,
) -> bool:
    mask = _build_executable_code_mask(code, is_python)
    for rx in patterns:
        for match in rx.finditer(code):
            if mask[match.start()] == 1:
                return True
    return False


def is_build_test_producer(
    stage: dict[str, Any],
    build_test_cmds: set[str],
    build_test_subcmds: Mapping[str, list[str]],
) -> bool:
    if stage["hasStderrToStdout"]:
        return True
    cmd_name = stage["cmdName"]
    if cmd_name in build_test_cmds:
        return True
    tracked_subs = build_test_subcmds.get(cmd_name)
    if tracked_subs and stage["subcommand"] in tracked_subs:
        return True
    if cmd_name in PYTHON_RUNNERS:
        words = stage["words"]
        for idx in range(stage["argStart"], len(words) - 1):
            if (
                words[idx]["value"] == "-m"
                and words[idx + 1]["value"].lower() in _PYTHON_TEST_MODULES
            ):
                return True
    if cmd_name == "node":
        for word in stage["words"][stage["argStart"] :]:
            if word["value"] == "--test":
                return True
    return False
