"""Universal document budget and relative citation existence guard.

Portable to any git repository via ``--repo <path>``:
1. Always-on agent instruction budget: checks root ``AGENTS.md`` / ``CLAUDE.md``
   (deduplicating symlinks so ``CLAUDE.md -> AGENTS.md`` is counted once) against
   configurable line/byte budgets.
2. Relative Markdown link and file-citation existence check: parses Markdown links
   ``[text](target)`` (and optional inline code path citations) across target docs,
   skipping fenced code blocks, external URLs, mailto links, and bare anchors,
   verifying that every relative target resolves inside the repository to an
   existing file or directory.

Configuration precedence (optional per-repo ``.doc-hygiene.json``):
  CLI flag  ->  repo config (.doc-hygiene.json)  ->  built-in default
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urlsplit

import mdurl
from markdown_it import MarkdownIt

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.proc import NO_WINDOW  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

DEFAULT_MAX_AGENT_LINES = 180
DEFAULT_MAX_AGENT_BYTES = 12288
DEFAULT_AGENT_FILES = ("AGENTS.md", "CLAUDE.md")
DEFAULT_SCAN_PATHS = (
    "AGENTS.md",
    "CLAUDE.md",
    "README.md",
    "docs",
    "rules",
    "prompts",
    "agents",
    "workflows",
    "orchestration",
)
CONFIG_FILENAME = ".doc-hygiene.json"

# Explicit repo-relative file citation inside inline code (only when --check-code-citations is enabled).
CODE_PATH_RE = re.compile(
    r"^(?:\./|\.\./)?(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.(?:md|py|ts|tsx|js|jsx|sh|ps1|yaml|yml|toml|json|rs|go|rb|txt)$"
)
PLACEHOLDER_RE = re.compile(r"[<>*{}]|\.\.\.")


def _make_markdown_parser() -> MarkdownIt:
    """Build a CommonMark+table parser that preserves raw targets and exact inline source offsets."""
    md = MarkdownIt("commonmark").enable("table")
    # Keep original link destinations in diagnostics; URI decoding happens during resolution.
    md.normalizeLink = lambda url: url

    def _wrap_rule(rule_fn):
        def _wrapped(state, silent):
            start_pos = state.pos
            before = len(state.tokens)
            ok = rule_fn(state, silent)
            if ok and not silent and len(state.tokens) > before:
                for tok in state.tokens[before:]:
                    if "src_pos" not in tok.meta:
                        tok.meta["src_pos"] = start_pos
            return ok
        return _wrapped

    for rule in md.inline.ruler.__rules__:
        if rule.name in ("backticks", "link", "image", "autolink"):
            rule.fn = _wrap_rule(rule.fn)
    md.inline.ruler.__cache__ = None
    return md


_MD = _make_markdown_parser()


@dataclass(frozen=True)
class AgentFileStat:
    path: str
    lines: int
    bytes: int
    max_lines: int
    max_bytes: int
    ok: bool


@dataclass(frozen=True)
class DocFinding:
    kind: str  # "agent-line-budget" | "agent-byte-budget" | "broken-link" | "broken-code-citation"
    file: str
    line: int
    target: str
    message: str
    fix: str


@dataclass(frozen=True)
class DocNotice:
    kind: str  # "gitignored-target"
    file: str
    line: int
    target: str
    message: str


@dataclass(frozen=True)
class HygieneReport:
    repo: str
    agent_stats: list[AgentFileStat]
    scanned_files: list[str]
    findings: list[DocFinding]
    notices: list[DocNotice]

    @property
    def ok(self) -> bool:
        return not self.findings


def _load_repo_config(repo: Path) -> dict[str, object]:
    config_path = repo / CONFIG_FILENAME
    if not config_path.is_file():
        return {}
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{config_path} must contain a JSON object")
    return {str(k): v for k, v in raw.items()}


def _cfg_int(cfg: dict[str, object], key: str, default: int) -> int:
    val = cfg.get(key)
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{CONFIG_FILENAME}: '{key}' must be an integer, got {type(val).__name__}")
    return val


def _cfg_bool(cfg: dict[str, object], key: str, default: bool) -> bool:
    val = cfg.get(key)
    if val is None:
        return default
    if not isinstance(val, bool):
        raise ValueError(f"{CONFIG_FILENAME}: '{key}' must be a boolean, got {type(val).__name__}")
    return val


def _cfg_str_list(cfg: dict[str, object], key: str, default: tuple[str, ...]) -> list[str]:
    val = cfg.get(key)
    if val is None:
        return list(default)
    if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
        raise ValueError(f"{CONFIG_FILENAME}: '{key}' must be a list of strings")
    return list(val)


def _rel_posix(path: Path, repo: Path) -> str:
    try:
        return path.relative_to(repo).as_posix()
    except ValueError:
        return path.as_posix()


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    """Deduplicate files that resolve to the same real path (e.g. CLAUDE.md -> AGENTS.md)."""
    seen: set[Path] = set()
    unique: list[Path] = []
    for p in paths:
        real = p.resolve()
        if real in seen:
            continue
        seen.add(real)
        unique.append(p)
    return unique


def _check_agent_budgets(
    repo: Path,
    *,
    agent_files: tuple[str, ...],
    max_lines: int,
    max_bytes: int,
) -> tuple[list[AgentFileStat], list[DocFinding]]:
    existing = [repo / name for name in agent_files if (repo / name).is_file()]
    unique = _dedupe_paths(existing)
    stats: list[AgentFileStat] = []
    findings: list[DocFinding] = []

    for path in unique:
        raw = path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        line_count = len(text.splitlines())
        byte_count = len(raw)
        rel = _rel_posix(path, repo)
        file_ok = True

        if line_count > max_lines:
            file_ok = False
            over = line_count - max_lines
            findings.append(
                DocFinding(
                    kind="agent-line-budget",
                    file=rel,
                    line=1,
                    target=f"{line_count}/{max_lines} lines",
                    message=(
                        f"{rel}:1: {line_count} lines exceeds agent budget of {max_lines} "
                        f"(+{over} lines)"
                    ),
                    fix=(
                        f"Trim {rel} by at least {over} lines or move detailed rules into "
                        "an on-demand docs/<topic>.md file linked from the root file."
                    ),
                )
            )
        if byte_count > max_bytes:
            file_ok = False
            over = byte_count - max_bytes
            findings.append(
                DocFinding(
                    kind="agent-byte-budget",
                    file=rel,
                    line=1,
                    target=f"{byte_count}/{max_bytes} bytes",
                    message=(
                        f"{rel}:1: {byte_count} bytes exceeds agent budget of {max_bytes} "
                        f"(+{over} bytes)"
                    ),
                    fix=(
                        f"Reduce {rel} by at least {over} bytes or move detailed prose into "
                        "an on-demand docs/<topic>.md file."
                    ),
                )
            )

        stats.append(
            AgentFileStat(
                path=rel,
                lines=line_count,
                bytes=byte_count,
                max_lines=max_lines,
                max_bytes=max_bytes,
                ok=file_ok,
            )
        )
    return stats, findings


def _discover_scan_files(repo: Path, scan_paths: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in scan_paths:
        target = (repo / raw) if not Path(raw).is_absolute() else Path(raw)
        if target.is_file():
            found.append(target)
        elif target.is_dir():
            for md in sorted(target.rglob("*.md")):
                if md.is_file():
                    found.append(md)
    return _dedupe_paths(found)


def _iter_markdown_citations(
    text: str,
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Parse Markdown via markdown-it-py and return (links, code_spans) as (1-based line, value)."""
    links: list[tuple[int, str]] = []
    code_spans: list[tuple[int, str]] = []
    seen_ref_defs: set[tuple[int, str]] = set()

    def _token_line(tok, base_line: int, raw: str) -> int:
        pos = tok.meta.get("src_pos")
        return base_line + (raw.count("\n", 0, pos) if isinstance(pos, int) else 0)

    def _walk_inline(children: list, base_line: int, raw: str) -> None:
        for child in children:
            ctype = child.type
            if ctype == "code_inline":
                code_spans.append((_token_line(child, base_line, raw), child.content))
            elif ctype == "link_open":
                href = str(child.attrGet("href") or "").strip()
                if href:
                    links.append((_token_line(child, base_line, raw), href))
            elif ctype == "image":
                img_line = _token_line(child, base_line, raw)
                src = str(child.attrGet("src") or "").strip()
                if src:
                    links.append((img_line, src))
                if child.children:
                    _walk_inline(child.children, img_line, child.content or "")

    env: dict[str, object] = {}
    for token in _MD.parse(text, env):
        if token.type != "inline" or not token.children:
            continue
        base_line = (token.map[0] + 1) if token.map else 1
        _walk_inline(token.children, base_line, token.content or "")

    # Also inspect link reference definitions (including unused and duplicate definitions).
    refs = env.get("references")
    if isinstance(refs, dict):
        for ref in refs.values():
            if not isinstance(ref, dict):
                continue
            href = str(ref.get("href") or "").strip()
            ref_map = ref.get("map")
            lineno = (ref_map[0] + 1) if isinstance(ref_map, list) and ref_map else 1
            if href and (lineno, href) not in seen_ref_defs:
                seen_ref_defs.add((lineno, href))
                links.append((lineno, href))
    dup_refs = env.get("duplicate_refs")
    if isinstance(dup_refs, list):
        for ref in dup_refs:
            if not isinstance(ref, dict):
                continue
            href = str(ref.get("href") or "").strip()
            ref_map = ref.get("map")
            lineno = (ref_map[0] + 1) if isinstance(ref_map, list) and ref_map else 1
            if href and (lineno, href) not in seen_ref_defs:
                seen_ref_defs.add((lineno, href))
                links.append((lineno, href))

    links.sort(key=lambda item: (item[0], item[1]))
    return links, code_spans


def _git_check_ignore(repo: Path, rel_paths: list[str]) -> set[str]:
    """Return the subset of repo-relative paths ignored by git (empty if not a git repo)."""
    if not rel_paths or not (repo / ".git").exists():
        return set()
    payload = ("\0".join(rel_paths) + "\0").encode("utf-8")
    try:
        proc = subprocess.run(
            ["git", "check-ignore", "--no-index", "-z", "--stdin"],
            cwd=str(repo),
            input=payload,
            capture_output=True,
            check=False,
            creationflags=NO_WINDOW,
        )
    except OSError:
        return set()
    if proc.returncode not in (0, 1):
        return set()
    decoded = proc.stdout.decode("utf-8", errors="surrogateescape")
    return {entry for entry in decoded.split("\0") if entry}


def _link_path(target: str) -> PurePosixPath | None:
    # Encode like Markdown-it before urllib can discard literal URI controls.
    encoded_target = mdurl.encode(target)
    uri = urlsplit(encoded_target)
    if uri.scheme or uri.netloc:
        return None
    path = PurePosixPath(uri.path)
    # urllib drops an explicitly empty authority. Markdown-it's URI parser preserves it.
    if (not uri.path or path.is_absolute()) and mdurl.parse(
        encoded_target, slashes_denote_host=True
    ).slashes:
        raise ValueError("a network-path reference needs a non-empty authority")
    if not uri.path:
        return None
    relative = path.relative_to(path.anchor) if path.is_absolute() else path
    parts = []
    for segment in relative.parts:
        decoded = unquote(segment, errors="strict")
        component = PurePosixPath(decoded)
        if component.anchor or (decoded != "." and component.parts != (decoded,)):
            raise ValueError(f"not a single path component after URI decoding: {decoded!r}")
        parts.append(decoded)
    return PurePosixPath(path.anchor, *parts)


def _resolve_relative_target(
    repo_resolved: Path,
    source_file: Path,
    path: PurePosixPath,
) -> tuple[Path, str | None]:
    """Resolve a URL's POSIX path against the document or repository root."""
    root_relative = path.is_absolute()
    parts = path.parts[1:] if root_relative else path.parts
    windows = PureWindowsPath(*parts)
    if windows.anchor or windows.parts != parts:
        raise ValueError(f"not a portable repository path: {path}")
    base = repo_resolved if root_relative else source_file.parent
    candidate = base.joinpath(*parts).resolve()
    try:
        rel = candidate.relative_to(repo_resolved).as_posix()
    except ValueError:
        return candidate, None
    return candidate, rel


def _check_doc_citations(
    repo: Path,
    scan_files: list[Path],
    *,
    check_code_citations: bool,
    allow_gitignored: bool,
) -> tuple[list[DocFinding], list[DocNotice]]:
    repo_resolved = repo.resolve()
    # Collect missing candidates first so git check-ignore runs once in batch.
    missing: list[tuple[str, str, int, str, str | None]] = []
    # tuple: (kind, source_rel, lineno, raw_target, target_rel_or_none)
    findings: list[DocFinding] = []

    for path in scan_files:
        source_rel = _rel_posix(path, repo)
        text = path.read_text(encoding="utf-8", errors="replace")
        links, code_spans = _iter_markdown_citations(text)
        for lineno, target in links:
            try:
                destination = _link_path(target)
                if destination is None:
                    continue
                candidate, target_rel = _resolve_relative_target(repo_resolved, path, destination)
                exists = target_rel is not None and candidate.exists()
            except (OSError, ValueError) as error:
                findings.append(DocFinding(
                    kind="broken-link", file=source_rel, line=lineno, target=target,
                    message=f"{source_rel}:{lineno}: invalid citation {target!r}: {error}",
                    fix="Use a valid Markdown URL or a portable repository path.",
                ))
                continue
            if target_rel is None:
                missing.append(("broken-link", source_rel, lineno, target, None))
            elif not exists:
                missing.append(("broken-link", source_rel, lineno, target, target_rel))

        if check_code_citations:
            for lineno, raw_code in code_spans:
                token = raw_code.strip()
                if not CODE_PATH_RE.match(token) or PLACEHOLDER_RE.search(token):
                    continue
                citation = PurePosixPath(token)
                candidate, target_rel = _resolve_relative_target(repo_resolved, path, citation)
                if target_rel is None:
                    missing.append(("broken-code-citation", source_rel, lineno, token, None))
                    continue
                # Also accept repo-root-relative citations (e.g. `.harness/check.py` inside `docs/bar.md`).
                root_candidate = repo_resolved.joinpath(*citation.parts).resolve()
                root_inside = True
                try:
                    root_candidate.relative_to(repo_resolved)
                except ValueError:
                    root_inside = False
                if candidate.exists() or (root_inside and root_candidate.exists()):
                    continue
                missing.append(("broken-code-citation", source_rel, lineno, token, target_rel))

    ignored_rels: set[str] = set()
    if allow_gitignored and missing:
        rels_to_check = sorted({rel for *_, rel in missing if rel is not None})
        ignored_rels = _git_check_ignore(repo_resolved, rels_to_check)

    notices: list[DocNotice] = []

    for kind, source_rel, lineno, raw_target, target_rel in missing:
        if allow_gitignored and target_rel is not None and target_rel in ignored_rels:
            notices.append(
                DocNotice(
                    kind="gitignored-target",
                    file=source_rel,
                    line=lineno,
                    target=raw_target,
                    message=(
                        f"{source_rel}:{lineno}: cited path '{raw_target}' does not exist on disk "
                        "but matches .gitignore (allowed via --allow-gitignored)"
                    ),
                )
            )
            continue

        if target_rel is None:
            msg = f"{source_rel}:{lineno}: relative link '{raw_target}' escapes repository root"
            fix = f"Point '{raw_target}' to a file inside the repository or use an external URL."
        else:
            msg = f"{source_rel}:{lineno}: broken citation '{raw_target}' (resolved '{target_rel}' not found)"
            fix = f"Repair or remove '{raw_target}' in {source_rel}:{lineno}, or create '{target_rel}'."

        findings.append(
            DocFinding(
                kind=kind,
                file=source_rel,
                line=lineno,
                target=raw_target,
                message=msg,
                fix=fix,
            )
        )

    return findings, notices


def check_doc_hygiene(
    repo: Path | str,
    *,
    max_agent_lines: int | None = None,
    max_agent_bytes: int | None = None,
    scan_paths: list[str] | None = None,
    check_code_citations: bool | None = None,
    allow_gitignored: bool | None = None,
) -> HygieneReport:
    """Run agent instruction budget and relative doc citation checks against repo."""
    repo_path = Path(repo).expanduser().resolve()
    if not repo_path.is_dir():
        raise ValueError(f"repository path does not exist or is not a directory: {repo_path}")

    cfg = _load_repo_config(repo_path)

    eff_max_lines = (
        max_agent_lines
        if max_agent_lines is not None
        else _cfg_int(cfg, "max_agent_lines", DEFAULT_MAX_AGENT_LINES)
    )
    eff_max_bytes = (
        max_agent_bytes
        if max_agent_bytes is not None
        else _cfg_int(cfg, "max_agent_bytes", DEFAULT_MAX_AGENT_BYTES)
    )
    eff_scan_paths = (
        scan_paths
        if scan_paths is not None and len(scan_paths) > 0
        else _cfg_str_list(cfg, "scan_paths", DEFAULT_SCAN_PATHS)
    )
    eff_code_citations = (
        check_code_citations
        if check_code_citations is not None
        else _cfg_bool(cfg, "check_code_citations", False)
    )
    eff_allow_gitignored = (
        allow_gitignored
        if allow_gitignored is not None
        else _cfg_bool(cfg, "allow_gitignored", False)
    )

    agent_stats, budget_findings = _check_agent_budgets(
        repo_path,
        agent_files=DEFAULT_AGENT_FILES,
        max_lines=eff_max_lines,
        max_bytes=eff_max_bytes,
    )
    scan_files = _discover_scan_files(repo_path, eff_scan_paths)
    citation_findings, notices = _check_doc_citations(
        repo_path,
        scan_files,
        check_code_citations=eff_code_citations,
        allow_gitignored=eff_allow_gitignored,
    )

    return HygieneReport(
        repo=str(repo_path),
        agent_stats=agent_stats,
        scanned_files=[_rel_posix(p, repo_path) for p in scan_files],
        findings=budget_findings + citation_findings,
        notices=notices,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Target repository directory (default: .)")
    parser.add_argument(
        "--max-agent-lines",
        type=int,
        default=None,
        help=f"Maximum line count for root AGENTS.md/CLAUDE.md (default: {DEFAULT_MAX_AGENT_LINES})",
    )
    parser.add_argument(
        "--max-agent-bytes",
        type=int,
        default=None,
        help=f"Maximum byte size for root AGENTS.md/CLAUDE.md (default: {DEFAULT_MAX_AGENT_BYTES})",
    )
    parser.add_argument(
        "--path",
        dest="paths",
        action="append",
        default=None,
        help="File or directory (relative to --repo) to scan for Markdown citations (repeatable; default: AGENTS.md, CLAUDE.md, README.md, docs, rules, prompts, agents, workflows, orchestration)",
    )
    parser.add_argument(
        "--check-code-citations",
        action="store_true",
        default=None,
        help="Also verify explicit path-like inline code spans (e.g. `scripts/foo.py`)",
    )
    parser.add_argument(
        "--allow-gitignored",
        action="store_true",
        default=None,
        help="Downgrade missing targets matched by .gitignore to visible notices instead of failures",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = check_doc_hygiene(
            args.repo,
            max_agent_lines=args.max_agent_lines,
            max_agent_bytes=args.max_agent_bytes,
            scan_paths=args.paths,
            check_code_citations=args.check_code_citations,
            allow_gitignored=args.allow_gitignored,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        payload = {
            "ok": report.ok,
            "repo": report.repo,
            "agent_stats": [asdict(s) for s in report.agent_stats],
            "scanned_files": report.scanned_files,
            "findings": [asdict(f) for f in report.findings],
            "notices": [asdict(n) for n in report.notices],
        }
        print(json.dumps(payload, indent=2))
    else:
        for notice in report.notices:
            print(f"notice [{notice.kind}]: {notice.message}")
        if report.findings:
            for finding in report.findings:
                print(
                    f"doc hygiene violation [{finding.kind}]: {finding.message}\n"
                    f"  fix: {finding.fix}",
                    file=sys.stderr,
                )
        else:
            agent_summary = ", ".join(
                f"{s.path}={s.lines}L/{s.bytes}B" for s in report.agent_stats
            ) or "none"
            print(
                f"doc hygiene OK ({len(report.scanned_files)} doc(s) scanned; "
                f"agent files: {agent_summary})"
            )

    return 0 if report.ok else 1


def run(ctx: CheckContext) -> CheckResult:
    try:
        report = check_doc_hygiene(ctx.root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return CheckResult("FAIL", f"error: {exc}", setup_error=True)
    if report.findings:
        lines = tuple(
            f"doc hygiene violation [{f.kind}]: {f.message} (fix: {f.fix})"
            for f in report.findings
        )
        return CheckResult(
            "FAIL",
            f"doc hygiene: {len(report.findings)} violation(s)",
            lines,
        )
    agent_summary = ", ".join(
        f"{s.path}={s.lines}L/{s.bytes}B" for s in report.agent_stats
    ) or "none"
    return CheckResult(
        "PASS",
        f"doc hygiene OK ({len(report.scanned_files)} doc(s) scanned; agent files: {agent_summary})",
    )


if __name__ == "__main__":
    sys.exit(main())
