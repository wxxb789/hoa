"""Repo-wide public privacy gate for curated surfaces.

Applies deterministic sensitive-content signatures (private keys, tokens,
corporate feeds, home paths, emails, private IPs) across the public repository
(`skills/`, `docs/`, `prompts/`, `rules/`, `.harness/`, `src/`, `paseo-plugins/`,
`evals/`, top-level files), including untracked non-ignored files in the local
worktree.

Optional local private-identifier denylist (one literal term per line, `#`
comments ignored): set `HOA_PRIVACY_DENYLIST_FILE` or place a gitignored file
at `.harness/local-privacy-denylist.txt`.

Known synthetic fixtures (under `evals/tasks/`, `test_*.py`, `*.test.ts*`) and
clearly synthetic placeholder usernames (`ExampleUser`, `operator`, `ops`,
`...`) are exempted so real leaks fail CI without breaking test suites.

Usage:
    uv run python .harness/checks/check_public_privacy.py
    uv run python .harness/checks/check_public_privacy.py --base origin/main

Exit codes: 0 clean, 1 findings or git error.
"""
from __future__ import annotations

import argparse
import codecs
import ipaddress
import ntpath
import os
import re
import sys
from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath, PureWindowsPath

sys.dont_write_bytecode = True
CHECKS_DIR = Path(__file__).resolve().parent
HARNESS_DIR = CHECKS_DIR.parent
for _p in (CHECKS_DIR, HARNESS_DIR / "lib", HARNESS_DIR, HARNESS_DIR.parent / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from hoa_cli.harness.git_evidence import (  # noqa: E402
    GitEvidenceError,
    batch_read_blobs,
    list_introduced_blobs,
)
from hoa_cli.harness.lockfiles import NON_PUBLIC_FEED_HOST_BYTES  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT_DEFAULT = HARNESS_DIR.parent
DENYLIST_ENV = "HOA_PRIVACY_DENYLIST_FILE"
DEFAULT_LOCAL_DENYLIST = Path(".harness") / "local-privacy-denylist.txt"


class CheckError(Exception):
    """A Git or input operation failed; the check cannot report clean."""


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
    ("corporate-feed", NON_PUBLIC_FEED_HOST_BYTES),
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

_EVAL_TASKS = PurePosixPath("evals", "tasks")
_EVAL_RESULTS = PurePosixPath("evals", "results")
_NESTED_TEST_DIRS = frozenset({"test", "tests"})
_TEST_FILENAMES = ("test_?*.py", "*.test.[tj]s", "*.test.[tj]sx")

# Clearly synthetic home-path placeholders (e.g. ExampleUser, ..., <trial>/home).
_SYNTHETIC_HOME_RE = re.compile(
    rb"(?:"
    rb"(?i:[A-Za-z]:[\\/]+Users[\\/]+(?:ExampleUser|\.\.\.)(?=$|[\\/\s\"'<>`]))"
    rb"|"
    rb"<trial>/home/"
    rb")"
)


def _is_exempt_path(rel: str, *, include_results: bool = False) -> bool:
    # Git supplies POSIX paths. Only portable names in existing fixture scopes are exempt.
    path = PurePosixPath(rel)
    fixture = (
        (path != _EVAL_TASKS and path.is_relative_to(_EVAL_TASKS))
        # Historical results are exempt only in the full worktree scan.
        or (not include_results and path != _EVAL_RESULTS and path.is_relative_to(_EVAL_RESULTS))
        # Root-level test/ and tests/ were not directory exemptions; names still apply.
        or not _NESTED_TEST_DIRS.isdisjoint(path.parts[1:-1])
        or any(fnmatchcase(path.name, pattern) for pattern in _TEST_FILENAMES)
    )
    if not fixture:
        return False
    windows = PureWindowsPath(rel)
    return not windows.anchor and windows.parts == path.parts and not ntpath.isreserved(windows)


def _resolve_denylist_path(root: Path, denylist_file: Path | None = None) -> Path | None:
    if denylist_file is not None:
        candidate = denylist_file if denylist_file.is_absolute() else (root / denylist_file)
        if not candidate.is_file():
            raise CheckError(f"privacy denylist file not found: {candidate}")
        return candidate.resolve()
    env_val = os.environ.get(DENYLIST_ENV, "").strip()
    if env_val:
        raw = Path(env_val).expanduser()
        candidate = raw if raw.is_absolute() else (root / raw)
        if not candidate.is_file():
            raise CheckError(f"{DENYLIST_ENV} file not found: {candidate}")
        return candidate.resolve()
    default_path = root / DEFAULT_LOCAL_DENYLIST
    if default_path.is_file():
        return default_path.resolve()
    return None


def load_denylist(
    root: Path, denylist_file: Path | None = None
) -> tuple[tuple[re.Pattern[bytes], ...], Path | None]:
    """Load optional local private-identifier denylist patterns and its resolved path."""
    path = _resolve_denylist_path(root, denylist_file)
    if path is None:
        return (), None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise CheckError(f"cannot read privacy denylist {path}: {exc}") from exc
    terms: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        term = raw_line.strip()
        if not term or term.startswith("#"):
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    patterns = tuple(
        re.compile(re.escape(term.encode("utf-8")), re.IGNORECASE) for term in terms
    )
    return patterns, path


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


def _scan_line(line: bytes) -> list[tuple[str, int, int]]:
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


def _scan_lines(
    rel: str,
    lines: Sequence[bytes],
    *,
    denylist: Sequence[re.Pattern[bytes]] = (),
) -> list[str]:
    rel = rel if rel.isprintable() else repr(rel)
    findings: list[str] = []
    for lineno, line in enumerate(lines, start=1):
        for rule, start, end in _scan_line(line):
            if rule == "home-path":
                # Check a small window around the match for synthetic placeholders.
                window = line[max(0, start - 8):min(len(line), end + 8)]
                if _SYNTHETIC_HOME_RE.search(window):
                    continue
            findings.append(f"{rel}:{lineno}: {rule}")
        if denylist and any(pat.search(line) for pat in denylist):
            findings.append(f"{rel}:{lineno}: local-denylist")
    return findings


def _scan_bytes(
    rel: str,
    data: bytes,
    *,
    denylist: Sequence[re.Pattern[bytes]] = (),
) -> list[str]:
    decoded = _bom_text(data)
    if decoded is not None:
        return _scan_lines(
            rel,
            [line.encode("utf-8") for line in decoded.splitlines()],
            denylist=denylist,
        )
    return _scan_lines(rel, data.split(b"\n"), denylist=denylist)


def scan_worktree(
    ctx: CheckContext,
    *,
    denylist: Sequence[re.Pattern[bytes]] = (),
    denylist_path: Path | None = None,
) -> list[str]:
    findings: list[str] = []
    for rel in ctx.working_tree_files():
        path = ctx.root / rel
        if denylist_path is not None and path.resolve() == denylist_path:
            if rel in ctx.tracked_files():
                findings.append(
                    f"{rel}:1: tracked-denylist (privacy denylist must stay gitignored/untracked)"
                )
            else:
                findings.append(
                    f"{rel}:1: unignored-denylist (privacy denylist inside repo must be gitignored)"
                )
            continue
        if _is_exempt_path(rel):
            continue
        findings.extend(_scan_bytes(rel, path.read_bytes(), denylist=denylist))
    return findings


def scan_introduced_blobs(
    root: Path,
    base: str,
    head: str = "HEAD",
    *,
    denylist: Sequence[re.Pattern[bytes]] = (),
) -> list[str]:
    """Scan every blob introduced in commits `base..head` (catches intermediate leaks)."""
    candidates = [
        entry for entry in list_introduced_blobs(root, base, head)
        if not _is_exempt_path(entry.path, include_results=True)
    ]
    blobs = batch_read_blobs(root, (entry.object_id for entry in candidates))
    findings: list[str] = []
    for entry in candidates:
        oid, path = entry.object_id, entry.path
        findings.extend(_scan_bytes(f"{path}@{oid[:8]}", blobs[oid], denylist=denylist))
    return findings


def run(ctx: CheckContext) -> CheckResult:
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    pr_base = os.environ.get("PR_BASE_SHA", "").strip()
    pr_head = os.environ.get("PR_HEAD_SHA", "").strip() or "HEAD"
    push_before = os.environ.get("PUSH_BEFORE", "").strip()
    push_after = os.environ.get("PUSH_AFTER", "").strip() or "HEAD"
    try:
        denylist, denylist_path = load_denylist(ctx.root)
        findings = scan_worktree(
            ctx,
            denylist=denylist,
            denylist_path=denylist_path,
        )
        if event_name == "pull_request" and pr_base:
            findings.extend(scan_introduced_blobs(ctx.root, pr_base, pr_head, denylist=denylist))
        elif event_name == "push" and push_before and push_before.strip("0"):
            findings.extend(
                scan_introduced_blobs(ctx.root, push_before, push_after, denylist=denylist)
            )
    except (CheckError, GitEvidenceError, OSError) as error:
        return CheckResult("FAIL", f"check_public_privacy: error: {error}")
    if findings:
        return CheckResult(
            "FAIL",
            f"check_public_privacy: {len(findings)} finding(s)",
            tuple(findings),
        )
    return CheckResult("PASS", "check_public_privacy: OK")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT_DEFAULT)
    ap.add_argument("--base", metavar="REV",
                    help="also scan all blobs introduced in REV..HEAD")
    ap.add_argument("--head", metavar="REV", default="HEAD",
                    help="upper commit bound for --base (default: HEAD)")
    ap.add_argument("--denylist", type=Path, default=None,
                    help="optional private-identifier denylist file (overrides HOA_PRIVACY_DENYLIST_FILE)")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        denylist, denylist_path = load_denylist(root, args.denylist)
        findings = scan_worktree(CheckContext(root), denylist=denylist, denylist_path=denylist_path)
        if args.base:
            findings.extend(scan_introduced_blobs(root, args.base, args.head, denylist=denylist))
    except (CheckError, GitEvidenceError, OSError) as error:
        print(f"check_public_privacy: error: {error}", file=sys.stderr)
        return 1
    for item in findings:
        print(item)
    if findings:
        print(f"check_public_privacy: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print("check_public_privacy: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
