"""Shared deterministic blob and line privacy-scanning primitives.

Used by `.harness/checks/check_public_privacy.py` and
`.harness/checks/check_unfettered.py` so the public privacy gate does not
depend on the landing-zone checker.
"""

from __future__ import annotations

import codecs
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

LIB_DIR = Path(__file__).resolve().parent
HARNESS_DIR = LIB_DIR.parent
for _p in (LIB_DIR, HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from feed_host import FEED_HOST  # noqa: E402
from lib.proc import NO_WINDOW  # noqa: E402


class CheckError(Exception):
    """A Git or input operation failed; the check cannot report clean."""


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        creationflags=NO_WINDOW,
    )
    if check and result.returncode != 0:
        # Never forward Git stderr: it can echo a repository path that carries
        # sensitive content.
        raise CheckError(f"git {args[0]} failed with exit code {result.returncode}")
    return result


def _batch_read_blobs(root: Path, object_ids: list[str]) -> dict[str, bytes]:
    """Read many git blobs in a single `git cat-file --batch` invocation."""
    unique_ids = list(dict.fromkeys(object_ids))
    if not unique_ids:
        return {}
    payload = ("\n".join(unique_ids) + "\n").encode("ascii")
    result = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input=payload,
        capture_output=True,
        creationflags=NO_WINDOW,
    )
    if result.returncode != 0:
        raise CheckError(f"git cat-file failed with exit code {result.returncode}")
    raw = result.stdout
    blobs: dict[str, bytes] = {}
    pos = 0
    n = len(raw)
    for expected_id in unique_ids:
        nl = raw.find(b"\n", pos)
        if nl == -1:
            raise CheckError("truncated git cat-file --batch header")
        header = raw[pos:nl].decode("ascii", "replace")
        pos = nl + 1
        parts = header.split()
        if len(parts) < 2 or parts[1] == "missing":
            raise CheckError(f"missing git object: {expected_id}")
        if len(parts) < 3 or parts[1] != "blob":
            raise CheckError(f"unexpected git cat-file header for {expected_id}")
        size = int(parts[2])
        end = pos + size
        if end > n:
            raise CheckError("truncated git cat-file --batch body")
        blobs[expected_id] = raw[pos:end]
        pos = end + 1  # trailing LF after blob payload
    return blobs


_BOUND_LEFT = rb"(?<![A-Za-z0-9_-])"
_BOUND_RIGHT = rb"(?![A-Za-z0-9_-])"

_REGEX_RULES: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    (
        "private-key",
        re.compile(
            rb"-----BEGIN (?:ENCRYPTED PRIVATE KEY|RSA PRIVATE KEY|EC PRIVATE KEY|"
            rb"DSA PRIVATE KEY|OPENSSH PRIVATE KEY|PGP PRIVATE KEY BLOCK|PRIVATE KEY)-----"
        ),
    ),
    (
        "github-token",
        re.compile(
            _BOUND_LEFT + rb"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}" + _BOUND_RIGHT
        ),
    ),
    (
        "slack-token",
        re.compile(_BOUND_LEFT + rb"xox[baprs]-[A-Za-z0-9-]{20,}" + _BOUND_RIGHT),
    ),
    (
        "aws-access-key",
        re.compile(_BOUND_LEFT + rb"(?:AKIA|ASIA)[A-Z0-9]{16}" + _BOUND_RIGHT),
    ),
    (
        "openai-key",
        re.compile(
            _BOUND_LEFT + rb"(?:(?:sk-proj-|sk-svcacct-)[A-Za-z0-9_-]{20,}"
            rb"|sk-[A-Za-z0-9]{48})" + _BOUND_RIGHT
        ),
    ),
    (
        "stripe-key",
        re.compile(
            _BOUND_LEFT + rb"(?:sk_live_|sk_test_)[A-Za-z0-9]{16,}" + _BOUND_RIGHT
        ),
    ),
    (
        "home-path",
        re.compile(
            rb"(?<![A-Za-z0-9._-])"
            rb"(?:"
            rb"/(?:home|Users)/(?!(?:<user>|<name>|~)(?=$|[\\/\s\"'<>]))[^\\/\s\"'<>]+"
            rb"|"
            rb"(?i:[A-Za-z]:[\\/]+Users[\\/]+"
            rb"(?!(?:<user>|<name>|~|Public|Default|Default User|All Users)(?=$|[\\/\s\"'<>])))"
            rb"[^\\/\s\"'<>]+"
            rb")"
        ),
    ),
    ("corporate-feed", FEED_HOST),
)

_EMAIL_CANDIDATE = re.compile(
    rb"(?<![A-Za-z0-9.!#$%&'*+/=?^_`{|}~@-])"
    rb"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    rb"[A-Za-z0-9.-]+"
)
_EMAIL_LABEL = re.compile(rb"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_EMAIL_FINAL = re.compile(rb"[A-Za-z]{2,}")
_EMAIL_EXEMPT = (b"example.com", b"example.net", b"example.org")

_IPV4_CANDIDATE = re.compile(
    rb"(?<![0-9A-Za-z_.-])"
    rb"((?:\d{1,3}\.){3}\d{1,3})"
    rb"(?::[0-9]{1,5})?"
    rb"\.?"
    rb"(?![0-9A-Za-z_:.-])"
)
_IPV6_CANDIDATE = re.compile(
    rb"(?<![A-Za-z0-9_-])(::[0-9A-Fa-f:.]*|[0-9A-Fa-f][0-9A-Fa-f:.]*)"
)
_ADJACENT = re.compile(rb"[A-Za-z0-9_-]")

# Assembled from integers so this source carries no literal private address.
_IPV4_PRIVATE = tuple(
    ipaddress.ip_network((network, prefix))
    for network, prefix in (
        (10 << 24, 8),
        ((172 << 24) | (16 << 16), 12),
        ((192 << 24) | (168 << 16), 16),
    )
)
_ULA_PRIVATE = ipaddress.ip_network((0xFC00 << 112, 7))

_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
    (codecs.BOM_UTF8, "utf-8-sig"),
)


def _email_rules(line: bytes) -> list[tuple[str, int, int]]:
    hits: list[tuple[str, int, int]] = []
    for match in _EMAIL_CANDIDATE.finditer(line):
        start, end = match.span()
        candidate = match.group(0)
        if end < len(line) and _ADJACENT.match(line[end : end + 1]):
            continue
        if candidate.endswith(b"."):
            candidate = candidate[:-1]
            end -= 1
        host = candidate.rsplit(b"@", 1)[1].lower()
        labels = host.split(b".")
        if len(labels) < 2 or _EMAIL_FINAL.fullmatch(labels[-1]) is None:
            continue
        if not all(_EMAIL_LABEL.fullmatch(label) for label in labels[:-1]):
            continue
        if any(
            host == domain or host.endswith(b"." + domain) for domain in _EMAIL_EXEMPT
        ):
            continue
        if host.endswith((b".example", b".test", b".invalid")):
            continue
        hits.append(("email", start, end))
    return hits


def _landing_private(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if address.version == 4:
        return any(address in network for network in _IPV4_PRIVATE)
    return address in _ULA_PRIVATE


def _ip_rules(line: bytes) -> list[tuple[str, int, int]]:
    hits: list[tuple[str, int, int]] = []
    for match in _IPV4_CANDIDATE.finditer(line):
        try:
            address = ipaddress.ip_address(match.group(1).decode("ascii"))
        except ValueError:
            continue
        if _landing_private(address):
            hits.append(("private-ip", match.start(), match.end()))
    for match in _IPV6_CANDIDATE.finditer(line):
        start, end = match.span()
        candidate = match.group(0)
        if b":" not in candidate:
            continue
        if end < len(line) and _ADJACENT.match(line[end : end + 1]):
            continue
        if candidate.endswith(b"."):
            candidate = candidate[:-1]
            end -= 1
        try:
            address = ipaddress.ip_address(candidate.decode("ascii"))
        except ValueError:
            continue
        if _landing_private(address):
            hits.append(("private-ip", start, end))
    return hits


def scan_line(line: bytes) -> list[tuple[str, int, int]]:
    hits: list[tuple[str, int, int]] = []
    for rule, pattern in _REGEX_RULES:
        for match in pattern.finditer(line):
            hits.append((rule, match.start(), match.end()))
    hits.extend(_email_rules(line))
    hits.extend(_ip_rules(line))
    return hits


def _bom_text(data: bytes) -> str | None:
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                return None
    return None
