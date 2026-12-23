"""Repo-wide public privacy gate for curated surfaces.

Reuses the deterministic sensitive-content signatures from `.harness/lib/privacy_scan.py`
(private keys, tokens, corporate feeds, home paths, emails, private IPs) and
applies them across the public repository (`skills/`, `docs/`, `prompts/`,
`rules/`, `.harness/`, `src/`, `paseo-plugins/`, `evals/`, top-level files),
including untracked non-ignored files in the local worktree.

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
import ntpath
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath, PureWindowsPath

sys.dont_write_bytecode = True
CHECKS_DIR = Path(__file__).resolve().parent
HARNESS_DIR = CHECKS_DIR.parent
for _p in (CHECKS_DIR, HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.privacy_scan import CheckError, _batch_read_blobs, _bom_text, git, scan_line  # noqa: E402
from lib.proc import NO_WINDOW  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT_DEFAULT = HARNESS_DIR.parent
DENYLIST_ENV = "HOA_PRIVACY_DENYLIST_FILE"
DEFAULT_LOCAL_DENYLIST = Path(".harness") / "local-privacy-denylist.txt"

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


def _scan_lines(
    rel: str,
    lines: Sequence[bytes],
    *,
    denylist: Sequence[re.Pattern[bytes]] = (),
) -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(lines, start=1):
        for rule, start, end in scan_line(line):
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


def _batch_filter_blobs(root: Path, object_ids: list[str]) -> set[str]:
    """Return the subset of object IDs that are git blobs via one batch-check call."""
    unique_ids = list(dict.fromkeys(object_ids))
    if not unique_ids:
        return set()
    payload = ("\n".join(unique_ids) + "\n").encode("ascii")
    result = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input=payload,
        capture_output=True,
        creationflags=NO_WINDOW,
    )
    if result.returncode != 0:
        raise CheckError(f"git cat-file --batch-check failed with exit code {result.returncode}")
    blob_ids: set[str] = set()
    for raw_line in result.stdout.splitlines():
        parts = raw_line.decode("ascii", "replace").split()
        if len(parts) >= 2 and parts[1] == "blob":
            blob_ids.add(parts[0])
    return blob_ids


def scan_worktree(
    root: Path,
    *,
    tracked_files: tuple[str, ...] | None = None,
    denylist: Sequence[re.Pattern[bytes]] = (),
    denylist_path: Path | None = None,
) -> list[str]:
    if tracked_files is None:
        out = git(root, "ls-files", "-z").stdout
        tracked_rels = {p.decode("utf-8", "surrogateescape") for p in out.split(b"\0") if p}
    else:
        tracked_rels = set(tracked_files)
    untracked_out = git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout
    untracked_rels = {
        p.decode("utf-8", "surrogateescape") for p in untracked_out.split(b"\0") if p
    }
    rels = tracked_rels | untracked_rels

    findings: list[str] = []
    for rel in sorted(rels):
        path = root / rel
        if denylist_path is not None and path.is_file() and path.resolve() == denylist_path:
            if rel in tracked_rels:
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
        if not path.is_file():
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
    rev = git(root, "rev-list", "--objects", f"{base}..{head}").stdout
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in rev.splitlines():
        parts = raw.split(b" ", 1)
        if len(parts) != 2:
            continue
        oid = parts[0].decode("ascii", "replace")
        rel = parts[1].decode("utf-8", "surrogateescape")
        if oid in seen or _is_exempt_path(rel, include_results=True):
            continue
        seen.add(oid)
        candidates.append((oid, rel))
    if not candidates:
        return []
    blob_id_set = _batch_filter_blobs(root, [oid for oid, _ in candidates])
    blob_candidates = [(oid, rel) for oid, rel in candidates if oid in blob_id_set]
    if not blob_candidates:
        return []
    blobs = _batch_read_blobs(root, [oid for oid, _ in blob_candidates])
    findings: list[str] = []
    for oid, rel in blob_candidates:
        findings.extend(_scan_bytes(f"{rel}@{oid[:8]}", blobs[oid], denylist=denylist))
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
            ctx.root,
            tracked_files=ctx.tracked_files(),
            denylist=denylist,
            denylist_path=denylist_path,
        )
        if event_name == "pull_request" and pr_base:
            findings.extend(scan_introduced_blobs(ctx.root, pr_base, pr_head, denylist=denylist))
        elif event_name == "push" and push_before and push_before.strip("0"):
            findings.extend(
                scan_introduced_blobs(ctx.root, push_before, push_after, denylist=denylist)
            )
    except (CheckError, RuntimeError) as error:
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
        findings = scan_worktree(root, denylist=denylist, denylist_path=denylist_path)
        if args.base:
            findings.extend(scan_introduced_blobs(root, args.base, args.head, denylist=denylist))
    except CheckError as error:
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
