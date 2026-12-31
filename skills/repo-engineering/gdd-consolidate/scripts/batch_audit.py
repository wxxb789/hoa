#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = ["markdown-it-py>=3"]
# ///
"""Evidence-triggered structural audit for `gdd-consolidate` (Learn-mode consolidation).

Scans a git repository over `--since..HEAD` and emits a compact JSON or Markdown dossier covering:
  1. LOC cap violations (> --loc-threshold, default 1000) and fast-growing hotspot files
     (> --hotspot-threshold, default 750) touched in `--since..HEAD`.
  2. High-churn / cross-goal coupling clusters (files modified in >= 3 commits in `--since..HEAD`).
  3. Newly added TODO/FIXME/HACK debt markers inside `--since..HEAD` diff hunks.
  4. Core Design / AGENTS.md relative Markdown link validation & untouched-doc drift hint
     when new top-level modules were added in `--since..HEAD` while `docs/core-design.md` was untouched.

Exit codes: 0 ok, 2 usage/git error.
"""
from __future__ import annotations

import argparse
import subprocess
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

from markdown_it import MarkdownIt

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:  # absent under PYTHONSAFEPATH / `python -P`
    sys.path.insert(0, SCRIPT_DIR)
sys.dont_write_bytecode = True

import gdd_process  # noqa: E402  bundled sibling; imported after bytecode writes are off

DAYS_RE = re.compile(r"^(\d+)d$", re.IGNORECASE)
DEBT_MARKER_RE = re.compile(r"\b(TODO|FIXME|HACK)\b")
C_ESCAPE_RE = re.compile(r"\\([0-7]{3}|.)")
C_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
PLACEHOLDER_RE = re.compile(r"[<>*{}]|\.\.\.")

SOURCE_EXTS = frozenset({
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".go", ".rs", ".cs", ".fs", ".ex", ".exs", ".rb", ".java", ".kt",
    ".c", ".cc", ".cpp", ".h", ".hpp", ".sh", ".ps1",
})
LOCKFILE_NAMES = frozenset({
    "uv.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "Cargo.lock", "go.sum", "poetry.lock", "composer.lock", "packages.lock.json",
})
SKIP_DIR_PARTS = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__",
    "target", "_build", "dist", "build", "vendor", "bin", "obj",
})
DOC_CANDIDATES = ("docs/core-design.md", "AGENTS.md")


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return gdd_process.run(
        ["git", "-c", "core.quotePath=false", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _git_checked(repo: Path, *args: str) -> str:
    proc = _run_git(repo, *args)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def resolve_since_rev(repo: Path, since: str) -> tuple[str, list[str]]:
    """Resolve `--since` (a git rev/tag/SHA or `<N>d` day window) into `(base_rev, commits)`."""
    cleaned = since.strip()
    if not cleaned:
        raise ValueError("--since must be non-empty")
    if cleaned.startswith("-"):
        raise ValueError(f"--since must not start with '-': {since!r}")

    day_match = DAYS_RE.fullmatch(cleaned)
    if day_match:
        days = int(day_match.group(1))
        if days <= 0:
            raise ValueError(f"--since day window must be positive, got {since!r}")
        out = _git_checked(repo, "log", f"--since={days}.days.ago", "--format=%H", "HEAD")
        commits = [line.strip() for line in out.splitlines() if line.strip()]
        if not commits:
            return _git_checked(repo, "rev-parse", "HEAD").strip(), []
        oldest = commits[-1]
        parent = _run_git(repo, "rev-parse", "--verify", "--quiet", f"{oldest}^")
        if parent.returncode == 0 and parent.stdout.strip():
            return parent.stdout.strip(), commits
        empty_tree = _git_checked(
            repo, "hash-object", "-t", "tree", "/dev/null" if os.name != "nt" else "NUL"
        ).strip()
        return empty_tree, commits

    rev = _run_git(repo, "rev-parse", "--verify", "--quiet", f"{cleaned}^{{commit}}")
    if rev.returncode != 0 or not rev.stdout.strip():
        raise ValueError(f"--since rev {since!r} could not be resolved as a commit in {repo}")
    base_sha = rev.stdout.strip()
    out = _git_checked(repo, "rev-list", f"{base_sha}..HEAD")
    return base_sha, [line.strip() for line in out.splitlines() if line.strip()]


def _is_scannable_source(rel_path: str) -> bool:
    p = Path(rel_path)
    return (
        p.name not in LOCKFILE_NAMES
        and not any(part in SKIP_DIR_PARTS for part in p.parts)
        and p.suffix.lower() in SOURCE_EXTS
    )


def _count_lines(path: Path) -> int:
    try:
        raw = path.read_bytes()
    except OSError:
        return 0
    return 0 if b"\x00" in raw[:4096] else len(raw.splitlines())


def scan_loc_and_hotspots(
    repo: Path,
    touched_files: set[str],
    *,
    loc_threshold: int,
    hotspot_threshold: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan tracked source files for LOC violations and fast-growing batch hotspots."""
    repo_real = repo.resolve()
    tracked = [entry for entry in _git_checked(repo, "ls-files", "-z").split("\0") if entry]
    violations: list[dict[str, Any]] = []
    hotspots: list[dict[str, Any]] = []
    for rel in tracked:
        if not _is_scannable_source(rel):
            continue
        full = repo_real / rel
        if full.is_symlink():
            continue
        try:
            resolved = full.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(repo_real) or not resolved.is_file():
            continue
        loc = _count_lines(resolved)
        in_batch = rel in touched_files
        if loc > loc_threshold:
            violations.append({"path": rel, "loc": loc, "touched_in_batch": in_batch})
        elif in_batch and loc > hotspot_threshold:
            hotspots.append({"path": rel, "loc": loc})
    violations.sort(key=lambda item: (-int(item["loc"]), str(item["path"])))
    hotspots.sort(key=lambda item: (-int(item["loc"]), str(item["path"])))
    return violations, hotspots


def _commit_paths(repo: Path, sha: str, diff_merges: Literal["first-parent", "combined"]) -> set[str]:
    out = _git_checked(
        repo, "diff-tree", "-z", "--no-commit-id", "--name-only", "-r", "--root", f"--diff-merges={diff_merges}", sha
    )
    return {rel for rel in out.split("\0") if rel}


def scan_churn_and_touched(
    repo: Path, base_rev: str, commits: list[str]
) -> tuple[set[str], list[dict[str, Any]]]:
    """Return the files the batch touched and those changed by >= 3 of its commits.

    A merge counts only for files that differ from every parent (its own content, or edits on both
    sides), so the commits it brought in are not counted twice. It also touches what it brought into
    its first parent, as far as that differs from `base_rev`: a day window can leave those commits
    out of `commits`.
    """
    net = set(_git_checked(repo, "diff-tree", "-z", "--name-only", "-r", base_rev, "HEAD").split("\0"))
    touched: set[str] = set()
    counts: Counter[str] = Counter()
    for sha in commits:
        own = _commit_paths(repo, sha, "combined")
        counts.update(own)
        touched |= own | (_commit_paths(repo, sha, "first-parent") & net)
    clusters = [
        {"path": path, "commits": count}
        for path, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if count >= 3
    ]
    return touched, clusters


def _patch_path(label: str) -> str:
    """Decode the path on a `+++ ` line: git ends a name holding a space with a tab and C-quotes odd names."""
    label = label.removesuffix("\t")
    if not label.startswith('"'):
        return label
    return C_ESCAPE_RE.sub(
        lambda m: chr(int(m[1], 8)) if len(m[1]) == 3 else C_ESCAPES.get(m[1], m[1]), label[1:-1]
    )


def scan_added_debt_markers(repo: Path, base_rev: str) -> list[dict[str, Any]]:
    """Scan added lines in `base_rev..HEAD` diff hunks for newly added TODO/FIXME/HACK markers."""
    diff_text = _git_checked(
        repo, "diff", "--no-color", "--no-ext-diff", "--no-prefix", "-U0", f"{base_rev}..HEAD"
    )
    markers: list[dict[str, Any]] = []
    current_path = ""
    new_line_no = 0
    in_hunk = False  # `+++` names a file only before the first hunk; inside one it is an added line
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        elif hunk := HUNK_HEADER_RE.match(line):
            new_line_no, in_hunk = int(hunk.group(1)), True
        elif not in_hunk:
            if line.startswith("+++ "):
                current_path = _patch_path(line.removeprefix("+++ "))
        elif line.startswith("+"):
            body = line[1:]
            if match := DEBT_MARKER_RE.search(body):
                markers.append({
                    "path": current_path,
                    "line": new_line_no,
                    "marker": match.group(1),
                    "text": body.strip()[:160],
                })
            new_line_no += 1
        elif not line.startswith("-"):
            new_line_no += 1
    return markers


def _extract_markdown_links(text: str) -> list[tuple[int, str]]:
    """Extract `(line_no, href)` via the `markdown-it-py` CommonMark parser."""
    links: list[tuple[int, str]] = []
    md = MarkdownIt("commonmark").enable("table")
    md.normalizeLink = lambda url: url
    for tok in md.parse(text):
        if tok.type != "inline" or not tok.children:
            continue
        line_no = (tok.map[0] + 1) if tok.map else 1
        for child in tok.children:
            attr = "href" if child.type == "link_open" else ("src" if child.type == "image" else None)
            if attr and isinstance(val := child.attrGet(attr), str) and val.strip():
                links.append((line_no, val.strip()))
    return links


def scan_doc_links_and_drift(repo: Path, base_rev: str, touched_files: set[str]) -> dict[str, Any]:
    """Validate relative Markdown links in Core Design / AGENTS.md and detect untouched-doc drift."""
    repo_real = repo.resolve()
    broken_links: list[dict[str, Any]] = []
    checked_docs: list[str] = []

    for rel_doc in DOC_CANDIDATES:
        doc_path = repo_real / rel_doc
        if doc_path.is_symlink():
            continue
        try:
            resolved_doc = doc_path.resolve()
        except OSError:
            continue
        if not resolved_doc.is_relative_to(repo_real) or not resolved_doc.is_file():
            continue
        checked_docs.append(rel_doc)
        text = resolved_doc.read_text(encoding="utf-8-sig", errors="replace")
        for line_no, raw in _extract_markdown_links(text):
            raw_target = raw.strip().strip("<>")
            if not raw_target or raw_target.startswith("#") or SCHEME_RE.match(raw_target):
                continue
            if PLACEHOLDER_RE.search(raw_target):
                continue
            target_no_anchor = raw_target.split("#", 1)[0].split("?", 1)[0]
            if not target_no_anchor:
                continue
            resolved = (doc_path.parent / unquote(target_no_anchor)).resolve()
            try:
                resolved.relative_to(repo_real)
            except ValueError:
                broken_links.append({
                    "file": rel_doc, "line": line_no, "target": raw_target, "reason": "escapes repo root",
                })
                continue
            if not resolved.exists():
                broken_links.append({
                    "file": rel_doc, "line": line_no, "target": raw_target, "reason": "target not found",
                })

    added_out = _git_checked(repo, "diff", "-z", "--name-only", "--diff-filter=A", f"{base_rev}..HEAD")
    new_modules: set[str] = set()
    for rel in added_out.split("\0"):
        parts = Path(rel).parts
        if not parts:
            continue
        first = parts[0]
        if first in ("tests", "docs", ".github") or first.startswith("."):
            continue
        if len(parts) >= 2 and first in ("src", "skills", "packages", "pkg", "cmd", "lib"):
            new_modules.add("/".join(parts[:2]))
        elif _is_scannable_source(rel):
            new_modules.add(first)
    # An area the base tree already holds is not new, whatever was added inside it.
    new_modules -= set(_git_checked(repo, "ls-tree", "-r", "-t", "-z", "--name-only", base_rev).split("\0"))

    core_design_path = repo_real / "docs/core-design.md"
    core_design_present = (
        not core_design_path.is_symlink()
        and core_design_path.resolve().is_relative_to(repo_real)
        and core_design_path.is_file()
    )
    core_design_touched = "docs/core-design.md" in touched_files
    drift_hint = None
    if core_design_present and new_modules and not core_design_touched:
        drift_hint = (
            f"docs/core-design.md was untouched while {len(new_modules)} new module area(s) were added: "
            + ", ".join(sorted(new_modules)[:8])
        )
    return {
        "checked_docs": checked_docs,
        "broken_links": broken_links,
        "new_module_areas": sorted(new_modules),
        "core_design_present": core_design_present,
        "core_design_touched": core_design_touched,
        "untouched_core_design_hint": drift_hint,
    }


def audit_batch(
    repo: Path,
    since: str,
    *,
    loc_threshold: int = 1000,
    hotspot_threshold: int = 750,
) -> dict[str, Any]:
    """Run the full post-batch structural audit and return a structured report dictionary."""
    repo_root = Path(_git_checked(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    head_sha = _git_checked(repo_root, "rev-parse", "HEAD").strip()
    base_rev, commits = resolve_since_rev(repo_root, since)
    touched_files, churn_clusters = scan_churn_and_touched(repo_root, base_rev, commits)
    loc_violations, hotspots = scan_loc_and_hotspots(
        repo_root, touched_files, loc_threshold=loc_threshold, hotspot_threshold=hotspot_threshold,
    )
    return {
        "schema": "gdd-consolidate-batch-audit:v1",
        "repo": str(repo_root),
        "since": since,
        "base_rev": base_rev,
        "head_sha": head_sha,
        "commit_count": len(commits),
        "touched_file_count": len(touched_files),
        "loc_threshold": loc_threshold,
        "hotspot_threshold": hotspot_threshold,
        "loc_violations": loc_violations,
        "hotspots": hotspots,
        "churn_clusters": churn_clusters,
        "added_debt_markers": scan_added_debt_markers(repo_root, base_rev),
        "docs": scan_doc_links_and_drift(repo_root, base_rev, touched_files),
    }


def format_markdown(report: dict[str, Any]) -> str:
    """Render a compact 1-screen Markdown dossier from `audit_batch` output."""
    lines = [
        f"# GDD Batch Consolidation Audit (`{report['base_rev'][:7]}..{report['head_sha'][:7]}`)",
        "",
        f"- Commits: **{report['commit_count']}** | Touched files: **{report['touched_file_count']}**",
        f"- LOC cap violations (>{report['loc_threshold']}): **{len(report['loc_violations'])}**",
        f"- Growth hotspots (>{report['hotspot_threshold']} LOC in batch): **{len(report['hotspots'])}**",
        f"- High-churn coupling clusters (>=3 commits): **{len(report['churn_clusters'])}**",
        f"- Newly added TODO/FIXME/HACK markers: **{len(report['added_debt_markers'])}**",
        f"- Broken Core Design / AGENTS.md links: **{len(report['docs']['broken_links'])}**",
    ]
    for heading, rows, fmt in (
        ("LOC Violations", report["loc_violations"][:10], lambda r: f"- `{r['path']}`: {r['loc']} LOC" + (" *(touched)*" if r["touched_in_batch"] else "")),
        ("Growth Hotspots", report["hotspots"][:10], lambda r: f"- `{r['path']}`: {r['loc']} LOC"),
        ("High-Churn Clusters", report["churn_clusters"][:10], lambda r: f"- `{r['path']}`: {r['commits']} commits"),
        ("Added Debt Markers", report["added_debt_markers"][:15], lambda r: f"- `{r['path']}:{r['line']}` [{r['marker']}]: {r['text']}"),
    ):
        if rows:
            lines += ["", f"## {heading}", *(fmt(r) for r in rows)]
    if report["docs"]["broken_links"] or report["docs"]["untouched_core_design_hint"]:
        lines += ["", "## Core Design / Doc Drift"]
        for link in report["docs"]["broken_links"][:10]:
            lines.append(f"- `{link['file']}:{link['line']}` -> `{link['target']}` ({link['reason']})")
        if report["docs"]["untouched_core_design_hint"]:
            lines.append(f"- Hint: {report['docs']['untouched_core_design_hint']}")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Post-batch structural audit for gdd-consolidate.")
    parser.add_argument("--repo", required=True, help="path to the git repository")
    parser.add_argument("--since", required=True, help="base git rev/tag/SHA or day window like '2d'")
    parser.add_argument("--loc-threshold", type=int, default=1000, help="LOC cap threshold (default: 1000)")
    parser.add_argument("--hotspot-threshold", type=int, default=750, help="growth hotspot threshold (default: 750)")
    parser.add_argument("--json", action="store_true", help="emit structured JSON report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.loc_threshold <= 0 or args.hotspot_threshold <= 0:
            raise ValueError("--loc-threshold and --hotspot-threshold must be positive integers")
        report = audit_batch(
            Path(args.repo), args.since,
            loc_threshold=args.loc_threshold, hotspot_threshold=args.hotspot_threshold,
        )
        sys.stdout.write(
            (json.dumps(report, indent=2, ensure_ascii=False) + "\n") if args.json else format_markdown(report)
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"batch-audit: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
