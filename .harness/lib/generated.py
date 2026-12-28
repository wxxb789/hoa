"""Keep generated files equal to what their generator renders.

A generator renders ``{repo-relative POSIX path: content}``. `check` serves ``--check`` and the gate,
and `sync` serves the write mode, so all three apply one drift policy:

- ``bytes`` content is a verbatim copy and must match byte for byte.
- ``str`` content is UTF-8 text. A target with a UTF-8 BOM or invalid UTF-8 is wrong; CRLF and CR
  line endings compare equal to LF, so ``core.autocrlf`` checkouts pass.
- A symlinked target is always wrong, because an installed package would carry the link instead of
  the content. The write mode refuses it rather than writing through it.
- The write mode rewrites only wrong targets. It creates parent directories and writes text as
  UTF-8 with the rendered line endings.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

BOM = b"\xef\xbb\xbf"


class MissingSource(Exception):
    """A file that a generator copies from does not exist, so its output cannot be judged."""


def read_source(path: Path) -> bytes:
    if not path.is_file():
        raise MissingSource(f"missing shared source {path}")
    return path.read_bytes()


def _diagnose(
    root: Path, rel: str, content: bytes | str, tool: str, fix: str
) -> str | None:
    """Describe how the target at ``rel`` differs from ``content``; None when it matches."""
    target = root / rel
    run = f"run {fix}"
    if target.is_symlink():
        return f"{tool}: {rel} is a symlink; remove it and {run}"
    if not target.is_file():
        return f"{tool}: missing {rel}; {run}"
    try:
        raw = target.read_bytes()
    except OSError as exc:
        return f"{tool}: unreadable {rel} ({exc}); {run}"
    if isinstance(content, bytes):
        return None if raw == content else f"{tool}: {rel} is stale; {run}"
    if raw.startswith(BOM):
        return f"{tool}: {rel} has UTF-8 BOM; {run}"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"{tool}: {rel} is not valid UTF-8; {run}"
    if text.replace("\r\n", "\n").replace("\r", "\n") != content:
        return f"{tool}: {rel} is stale; {run}"
    return None


def check(
    root: Path, expected: Mapping[str, bytes | str], *, tool: str, fix: str
) -> list[str]:
    """One diagnostic per wrong target, in ``expected`` order."""
    return [
        line
        for rel, content in expected.items()
        if (line := _diagnose(root, rel, content, tool, fix)) is not None
    ]


def sync(
    root: Path, expected: Mapping[str, bytes | str], *, tool: str, fix: str
) -> tuple[dict[str, str], list[str]]:
    """Rewrite every wrong target.

    Return the refused symlinks as ``{path: diagnostic}`` and the rewritten paths, both in
    ``expected`` order.
    """
    refused: dict[str, str] = {}
    written: list[str] = []
    for rel, content in expected.items():
        line = _diagnose(root, rel, content, tool, fix)
        if line is None:
            continue
        target = root / rel
        if target.is_symlink():
            refused[rel] = line
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(
            content if isinstance(content, bytes) else content.encode("utf-8")
        )
        written.append(rel)
    return refused, written
