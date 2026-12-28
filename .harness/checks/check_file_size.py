"""Gate `hoa harness loc-scan`: tracked code files (tests included) stay within 1000 lines.

A file over the cap fails unless `.harness/file_size_allow.toml` declares it with a
`reason` and a `due` date (a TOML date, YYYY-MM-DD). An entry whose file is gone or back under the cap
also fails, so the list only shrinks.
"""

from __future__ import annotations

import sys
import tomllib
import datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR, HARNESS_DIR.parent / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from hoa_cli.harness.loc_scan import (  # noqa: E402
    DEFAULT_THRESHOLD,
    LocScanError,
    scan_repo_loc,
)
from lib.result import CheckContext, CheckResult  # noqa: E402

ALLOW_FILE = ".harness/file_size_allow.toml"


class Kind(StrEnum):
    OVER_CAP = "over-cap"
    STALE_ENTRY = "stale-entry"
    BAD_ENTRY = "bad-entry"
    BAD_ALLOWLIST = "bad-allowlist"


class Finding(NamedTuple):
    path: str
    kind: Kind
    detail: str


def _allowlist(root: Path) -> tuple[set[str], list[Finding]]:
    path = root / ALLOW_FILE
    if not path.is_file():
        return set(), []
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("allow", {})
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        return set(), [Finding(ALLOW_FILE, Kind.BAD_ALLOWLIST, str(error))]
    if not isinstance(table, dict):
        return set(), [
            Finding(ALLOW_FILE, Kind.BAD_ALLOWLIST, "[allow] must be a table of paths")
        ]
    allowed: set[str] = set()
    problems: list[Finding] = []
    for rel, entry in table.items():
        entry = entry if isinstance(entry, dict) else {}
        reason, due = entry.get("reason"), entry.get("due")
        if not isinstance(reason, str) or not reason.strip():
            problems.append(Finding(rel, Kind.BAD_ENTRY, "needs a non-empty reason"))
        elif type(due) is not datetime.date:
            problems.append(
                Finding(rel, Kind.BAD_ENTRY, "needs due = YYYY-MM-DD (a TOML date)")
            )
        else:
            allowed.add(rel)
    return allowed, problems


def findings(root: Path) -> tuple[int, int, list[Finding]]:
    """Return (scanned files, allowlisted files, findings) for the repository at `root`."""
    report = scan_repo_loc(root)
    allowed, problems = _allowlist(root)
    over = {item.path: item.loc for item in report.violations}
    problems += [
        Finding(rel, Kind.OVER_CAP, f"{loc} lines > {DEFAULT_THRESHOLD}")
        for rel, loc in sorted(over.items())
        if rel not in allowed
    ]
    problems += [
        Finding(
            rel,
            Kind.STALE_ENTRY,
            f"within {DEFAULT_THRESHOLD} lines or gone; drop its entry",
        )
        for rel in sorted(allowed - over.keys())
    ]
    return report.scanned_files, len(allowed), problems


def run(ctx: CheckContext) -> CheckResult:
    try:
        scanned, allowed, problems = findings(ctx.root)
    except LocScanError as error:
        return CheckResult("FAIL", f"loc-scan: {error}")
    if problems:
        return CheckResult(
            "FAIL",
            f"{len(problems)} code file size problem(s); split by behavior or de-duplicate, "
            f"or declare an exception in {ALLOW_FILE}",
            tuple(f"{p.path}:1: [{p.kind}] {p.detail}" for p in problems),
        )
    return CheckResult(
        "PASS",
        f"{scanned} tracked code files within {DEFAULT_THRESHOLD} lines ({allowed} allowlisted)",
    )
