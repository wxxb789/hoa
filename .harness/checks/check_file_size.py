"""Gate `hoa harness loc-scan`: tracked code files (tests included) stay within 1000 lines.

A file over the cap fails unless `.harness/file_size_allow.toml` lists it with a
reason and a `todo` date (YYYY-MM) that has a matching dated item in TODO.md.
An entry whose file is back under the cap also fails, so the list only shrinks.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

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
TODO_DATE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
TODO_ITEM = re.compile(r"^- \*\*(\d{4}-\d{2}):", re.M)
# An item ends at the next line that is blank or starts in column 0.
ITEM_END = re.compile(r"\n(?=\n|\S)")


def _load_allow(root: Path) -> tuple[dict[str, str], list[str]]:
    path = root / ALLOW_FILE
    if not path.is_file():
        return {}, []
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("allow", {})
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        return {}, [f"{ALLOW_FILE}: {error}"]
    if not isinstance(table, dict):
        return {}, [f"{ALLOW_FILE}: [allow] must be a table of paths"]
    allow: dict[str, str] = {}
    problems: list[str] = []
    for rel, entry in table.items():
        reason = entry.get("reason") if isinstance(entry, dict) else None
        todo = entry.get("todo") if isinstance(entry, dict) else None
        if not isinstance(reason, str) or not reason.strip():
            problems.append(f'{ALLOW_FILE}: [allow."{rel}"] needs a non-empty reason')
        elif not isinstance(todo, str) or not TODO_DATE.match(todo):
            problems.append(f'{ALLOW_FILE}: [allow."{rel}"] needs todo = "YYYY-MM"')
        else:
            allow[rel] = todo
    return allow, problems


def _todo_items(root: Path) -> tuple[dict[str, str], list[str]]:
    """Map each `- **YYYY-MM:` TODO.md item to its text: its first line plus indented continuations."""
    path = root / "TODO.md"
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except UnicodeDecodeError as error:
        return {}, [f"TODO.md: {error}"]
    items: dict[str, str] = {}
    for match in TODO_ITEM.finditer(text):
        end = ITEM_END.search(text, match.end())
        body = text[match.start() : end.start() if end else len(text)]
        items[match[1]] = items.get(match[1], "") + body
    return items, []


def _names(body: str, rel: str) -> bool:
    """True when `body` mentions `rel` as a whole path, not as the tail of a longer one."""
    return re.search(rf"(?<![\w/.-]){re.escape(rel)}(?![\w/-])", body) is not None


def run(ctx: CheckContext) -> CheckResult:
    root = ctx.root
    try:
        report = scan_repo_loc(root)
    except LocScanError as error:
        return CheckResult("FAIL", f"loc-scan: {error}")
    allow, problems = _load_allow(root)
    todo_items, todo_problems = _todo_items(root)
    problems += todo_problems
    over = {item.path: item.loc for item in report.violations}
    for rel, loc in sorted(over.items()):
        if rel not in allow:
            problems.append(
                f"{rel}:1: {loc} lines > {DEFAULT_THRESHOLD}; split it by behavior or "
                f"de-duplicate it (an exception goes in {ALLOW_FILE} with a reason)"
            )
    for rel, todo in sorted(allow.items()):
        if rel not in over:
            problems.append(
                f"{ALLOW_FILE}: {rel} is gone or within {DEFAULT_THRESHOLD} lines; drop its entry"
            )
        elif not _names(todo_items.get(todo, ""), rel):
            problems.append(
                f"{ALLOW_FILE}: {rel} needs a TODO.md item dated **{todo}: naming the file"
            )
    if problems:
        return CheckResult(
            "FAIL", f"{len(problems)} code file size problem(s)", tuple(problems)
        )
    return CheckResult(
        "PASS",
        f"{report.scanned_files} tracked code files within {DEFAULT_THRESHOLD} lines "
        f"({len(allow)} allowlisted)",
    )
