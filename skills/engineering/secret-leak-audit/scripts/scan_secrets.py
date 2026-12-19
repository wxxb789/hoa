#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Masked secret scan for directory trees using standalone-token patterns.

Usage:
    uv run scripts/scan_secrets.py <root> [<root> ...]
    uv run scripts/scan_secrets.py --json <root>

Prints one line per hit: path | pattern-label | pre-context | masked token (prefix + length).
Never prints a full secret value. Skips binaries (NUL byte in first 2048 bytes) and files above
--max-bytes (default 6 MB).
"""

from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sk_key", re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{30,}")),
    (
        "github",
        re.compile(
            r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,})"
        ),
    ),
    ("aws", re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9_])")),
    ("gcp", re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_\-]{30,}")),
    ("slack", re.compile(r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("huggingface", re.compile(r"(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{30,}")),
    ("replicate", re.compile(r"(?<![A-Za-z0-9_])r8_[A-Za-z0-9]{30,}")),
    ("xai", re.compile(r"(?<![A-Za-z0-9_])xai-[A-Za-z0-9]{20,}")),
    (
        "jwt",
        re.compile(
            r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]*"
        ),
    ),
)
DEFAULT_SKIP_DIRS = frozenset({".git"})
DEFAULT_MAX_BYTES = 6_000_000


@dataclass(frozen=True)
class MaskedHit:
    path: str
    label: str
    line: int
    pre_context: str
    masked: str


def mask_token(token: str) -> str:
    prefix = token[:5]
    return f"{prefix}...(len{len(token)})"


def scan_text(path_display: str, text: str) -> list[MaskedHit]:
    """Scan UTF-8 text and return every standalone-token match (masked, never raw)."""
    hits: list[MaskedHit] = []
    for lineno, line_text in enumerate(text.splitlines(), start=1):
        for label, pat in PATTERNS:
            for match in pat.finditer(line_text):
                pre = line_text[max(0, match.start() - 12) : match.start()]
                hits.append(
                    MaskedHit(
                        path=path_display,
                        label=label,
                        line=lineno,
                        pre_context=pre,
                        masked=mask_token(match.group(0)),
                    )
                )
    return hits


def scan_tree(
    root: Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    skip_dirs: frozenset[str] = DEFAULT_SKIP_DIRS,
) -> list[MaskedHit]:
    hits: list[MaskedHit] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        for filename in sorted(filenames):
            file_path = Path(dirpath) / filename
            try:
                if file_path.is_symlink() or not file_path.is_file():
                    continue
                if file_path.stat().st_size > max_bytes:
                    continue
                raw = file_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:2048]:
                continue
            text = raw.decode("utf-8", errors="replace")
            hits.extend(scan_text(file_path.as_posix(), text))
    return hits


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "roots", nargs="*", default=["."], type=Path, help="Directories to scan"
    )
    ap.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BYTES,
        help="Skip files larger than this",
    )
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    all_hits: list[MaskedHit] = []
    for root in args.roots:
        hits = scan_tree(root, max_bytes=args.max_bytes)
        all_hits.extend(hits)
        if not args.json:
            print(f"# {root.as_posix()}: {len(hits)} masked hit(s)")
            for hit in hits:
                print(
                    f"  {hit.path}:{hit.line} | {hit.label} | ...{hit.pre_context}| {hit.masked}"
                )
    if args.json:
        print(json.dumps([asdict(h) for h in all_hits], indent=2))
    return 1 if all_hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
