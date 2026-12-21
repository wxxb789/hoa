"""Chunked rule corpus indexing and multi-channel BM25 retrieval for L3 novelty reconciliation."""
from __future__ import annotations

import ast
import math
import os
import re
import subprocess
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import yaml

from ..history.redact import redact_text

BASELINE_INDEX_VERSION = 1
DEFAULT_CHUNK_MIN_CHARS = 600
DEFAULT_CHUNK_MAX_CHARS = 1400
DEFAULT_TOP_K = 8
DEFAULT_RETRIEVAL_MAX_CHARS = 10000
DEFAULT_MAX_CHUNKS_PER_FILE = 2
DEFAULT_DIGEST_MAX_CHARS = 16000
DEFAULT_BM25_K1 = 1.5
DEFAULT_BM25_B = 0.75

_SKIP_DIR_NAMES = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
    "dist", "build", "ref", "local", ".tmp-artifacts", "tests", "evals",
    "archive", "plans", "specs",
})
_CORE_TOP_FILES = ("AGENTS.md", "CLAUDE.md")
_TOP_LEVEL_STR_KEYS = ("name", "description")
_METADATA_STR_KEYS = ("summary", "summary_zh")
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_BACKTICK_RE = re.compile(r"`([^`\n]{2,80})`")
_CLI_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_])--[a-z][a-z0-9-]{1,40}\b")
_ENV_VAR_RE = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./:-]{2,}")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{1,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+")
_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "into", "when", "then",
    "only", "must", "never", "always", "should", "have", "has", "been", "were",
    "will", "would", "could", "also", "more", "most", "some", "each", "than",
    "what", "where", "which", "while", "before", "after", "about", "above",
    "below", "under", "over", "between", "through", "during", "without", "within",
    "not", "are", "was", "but", "can", "use", "used", "using", "all", "any",
    "one", "two", "new", "run", "set", "get", "file", "files", "line", "lines",
})
_TAXONOMY_HINTS: dict[str, str] = {
    "agent_delegation_skills_memory": (
        "agent subagent acceptance skill authoring naming installer memory delegation"
    ),
    "config_ownership_drift": (
        "template chezmoi dotfiles generated target overwrite config bootstrap ownership"
    ),
    "delegation_memory_contract": (
        "subagent worker delegation acceptance verification artifact contract skill memory"
    ),
    "delegation_skills_memory": (
        "subagent worker delegation independent verification diff skill packaging installer "
        "memory consolidation"
    ),
    "delivery_ci_git_worktree": (
        "git worktree rebase push merge branch identity pull request release ci billing runner"
    ),
    "env_os_shell_hooks": (
        "windows powershell wsl shell hook path non-interactive shims harness wrapper "
        "create_no_window junction sandbox"
    ),
    "env_os_shell_isolation": (
        "windows powershell wsl shell hook path non-interactive filesystem junction sandbox "
        "localappdata home create_no_window binary config"
    ),
    "idempotent_config_ownership": (
        "chezmoi dotfiles template generated ownership canonical idempotency run_once "
        "partial failure wedge retry"
    ),
    "novel_systemic_lesson": (
        "systemic guardrail cross-repo preventive reusable evidence workflow policy"
    ),
    "os_shell_hook_subprocess": (
        "windows powershell wsl shell hook path non-interactive subprocess spawn "
        "create_no_window detached_process junction sandbox home cli version"
    ),
    "pr_ci_merge_worktree": (
        "pull request pr ci merge automerge race checks runner billing git branch worktree identity"
    ),
    "shared_tree_cli_hygiene": (
        "git shared concurrent staging staged uncommitted edits commit diff cli ansi tty escape"
    ),
    "unclassified_novel_friction": "hidden failure surprise friction diagnosis safeguard",
    "unclassified_novel_lesson": "reusable rule operational pitfall failure mechanism",
}
_SPAN_USER_OR_ERR_RE = re.compile(r"^\[L\d+\s+(?:USER|HOOK_ERROR|TOOL_ERR)\b")
_SPAN_ASST_RE = re.compile(r"^\[L\d+\s+ASST\b")


def _stem_en(word: str) -> str:
    w = word.lower()
    if len(w) <= 3:
        return w
    for suffix in ("ings", "ing", "ied", "ies", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            if suffix in ("ied", "ies"):
                return w[:-3] + "y"
            return w[: -len(suffix)]
    return w


def tokenize_weighted(text: str) -> dict[str, float]:
    """Extract multi-channel weighted terms: code/path identifiers, English words, and CJK 2/3-grams."""
    weights: dict[str, float] = {}

    def _add(term: str, weight: float) -> None:
        if not term:
            return
        weights[term] = weights.get(term, 0.0) + weight

    # Channel 1: high-signal code/CLI/env/path identifiers (2.5x)
    ident_sources: list[str] = []
    ident_sources.extend(_BACKTICK_RE.findall(text))
    ident_sources.extend(_CLI_FLAG_RE.findall(text))
    ident_sources.extend(_ENV_VAR_RE.findall(text))
    for match in _IDENT_RE.findall(text):
        if any(ch in match for ch in ("_", "/", ".", "-", ":")) or any(c.isupper() for c in match[1:]):
            ident_sources.append(match)
    for raw in ident_sources:
        cleaned = raw.strip("`'\"()[]{}.,;:")
        if len(cleaned) < 2:
            continue
        low = cleaned.lower()
        _add(f"id:{low}", 2.5)
        for part in re.split(r"[/\\._:\-\s]+", cleaned):
            if len(part) >= 2:
                _add(f"id:{part.lower()}", 1.2)
            for sub in _CAMEL_SPLIT_RE.findall(part):
                if len(sub) >= 2:
                    sub_low = _stem_en(sub)
                    if sub_low not in _STOPWORDS:
                        _add(f"en:{sub_low}", 0.8)

    # Channel 2: normalized English words (1.0x)
    for word in _WORD_RE.findall(text):
        low = _stem_en(word)
        if len(low) >= 2 and low not in _STOPWORDS:
            _add(f"en:{low}", 1.0)

    # Channel 3: CJK character 2-grams and 3-grams (1.2x)
    for run in _CJK_RUN_RE.findall(text):
        n = len(run)
        for i in range(n - 1):
            _add(f"zh:{run[i:i + 2]}", 1.2)
        for i in range(n - 2):
            _add(f"zh:{run[i:i + 3]}", 1.2)

    return weights


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str, int]:
    """Parse YAML frontmatter string fields from Markdown via yaml.safe_load.

    Supports optional UTF-8 BOM, CRLF/LF line endings, empty frontmatter blocks, and full-line
    `---` or `...` closing delimiters without treating `---Heading` as a delimiter.
    """
    raw = text.removeprefix("\ufeff")
    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return {}, text, 1
    close_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip("\r\n") in ("---", "..."):
            close_idx = idx
            break
    if close_idx is None:
        return {}, text, 1

    fm_text = "".join(lines[1:close_idx])
    body = "".join(lines[close_idx + 1 :])
    body_start_line = close_idx + 2
    if not fm_text.strip():
        return {}, body, body_start_line

    try:
        loaded = yaml.safe_load(fm_text)
    except (yaml.YAMLError, ValueError):
        return {}, body, body_start_line
    if not isinstance(loaded, dict):
        return {}, body, body_start_line

    meta: dict[str, str] = {}

    def _read_scalar_str(mapping: dict[object, object], key: str) -> str | None:
        val = mapping.get(key)
        if not isinstance(val, str):
            return None
        normalized = " ".join(val.split())
        return normalized or None

    # Enforce exact schema hierarchy and scalar string types:
    # - `name` and `description` are read strictly at top level (never overwritten by nested keys).
    # - `summary` and `summary_zh` are read from `metadata` when present; if a key is declared in
    #   `metadata` with an invalid/non-scalar type, never silently fall back to top-level.
    for key in _TOP_LEVEL_STR_KEYS:
        val = _read_scalar_str(loaded, key)
        if val is not None:
            meta[key] = val

    metadata = loaded.get("metadata")
    metadata_dict = metadata if isinstance(metadata, dict) else None
    for key in _METADATA_STR_KEYS:
        if metadata_dict is not None and key in metadata_dict:
            val = _read_scalar_str(metadata_dict, key)
        else:
            val = _read_scalar_str(loaded, key)
        if val is not None:
            meta[key] = val

    return meta, body, body_start_line


def _is_skipped_relpath(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    for part in parts[:-1]:
        if part in _SKIP_DIR_NAMES or (part.startswith(".") and part != ".harness"):
            return True
    name = parts[-1]
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    return False


def _classify_rule_file(rel_posix: str) -> int | None:
    """Return tier (1=core governance, 2=playbook/skill entry, 3=deep ref/gate) or None."""
    if _is_skipped_relpath(rel_posix):
        return None
    parts = rel_posix.split("/")
    name = parts[-1]
    if rel_posix in _CORE_TOP_FILES:
        return 1
    if len(parts) == 2 and parts[0] in ("repos", "rules", "prompts") and name.endswith(".md"):
        return 1
    if parts[0] == "docs" and name.endswith(".md"):
        return 2
    if parts[0] == "skills" and name == "SKILL.md":
        return 2
    if parts[0] == "skills" and "references" in parts and name.endswith(".md"):
        return 3
    if parts[0] == "scripts" and name.startswith("check_") and name.endswith(".py"):
        return 3
    if parts[0] == ".harness" and name.endswith(".py"):
        return 3
    return None


_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _list_repo_files(root: Path) -> list[str]:
    """List tracked files via NUL-delimited git ls-files -z (zero gitignore leaks), with rglob fallback."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout:
            files = [entry.replace("\\", "/") for entry in proc.stdout.split("\0") if entry]
            return sorted(set(files))
    except (OSError, subprocess.SubprocessError):
        pass
    discovered: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if not _is_skipped_relpath(rel):
            discovered.append(rel)
    return sorted(discovered)


def _split_long_section(
    lines: list[str],
    start_line: int,
    max_chars: int,
) -> list[tuple[int, int, str]]:
    """Split an oversized Markdown section on blank-line paragraphs with 1-paragraph overlap."""
    paragraphs: list[tuple[int, int, str]] = []
    buf: list[str] = []
    p_start = start_line
    for offset, line in enumerate(lines):
        if not line.strip():
            if buf:
                paragraphs.append((p_start, start_line + offset - 1, "\n".join(buf).strip()))
                buf = []
            p_start = start_line + offset + 1
        else:
            if not buf:
                p_start = start_line + offset
            buf.append(line)
    if buf:
        paragraphs.append((p_start, start_line + len(lines) - 1, "\n".join(buf).strip()))
    if not paragraphs:
        return []

    chunks: list[tuple[int, int, str]] = []
    current: list[tuple[int, int, str]] = []
    current_len = 0
    for para in paragraphs:
        p_text = para[2]
        # Hard fallback for a single giant paragraph (e.g. long table) without dropping tail
        if len(p_text) > max_chars:
            if current:
                chunks.append((current[0][0], current[-1][1], "\n\n".join(x[2] for x in current)))
                current = []
                current_len = 0
            p_lines = p_text.splitlines()
            sub_buf: list[str] = []
            sub_start = para[0]
            sub_len = 0
            for idx, pl in enumerate(p_lines):
                lineno = para[0] + idx
                if len(pl) > max_chars:
                    if sub_buf:
                        chunks.append((sub_start, lineno - 1, "\n".join(sub_buf)))
                        sub_buf = []
                        sub_len = 0
                    for off in range(0, len(pl), max_chars):
                        chunks.append((lineno, lineno, pl[off : off + max_chars]))
                    sub_start = lineno + 1
                    continue
                if sub_buf and sub_len + len(pl) + 1 > max_chars:
                    chunks.append((sub_start, lineno - 1, "\n".join(sub_buf)))
                    sub_buf = [pl]
                    sub_start = lineno
                    sub_len = len(pl)
                else:
                    sub_buf.append(pl)
                    sub_len += len(pl) + 1
            if sub_buf:
                chunks.append((sub_start, para[1], "\n".join(sub_buf)))
            continue
        if current and current_len + len(p_text) + 2 > max_chars:
            chunks.append((current[0][0], current[-1][1], "\n\n".join(x[2] for x in current)))
            overlap = current[-1]
            if len(overlap[2]) + len(p_text) + 2 <= max_chars:
                current = [overlap, para]
                current_len = len(overlap[2]) + len(p_text) + 2
            else:
                current = [para]
                current_len = len(p_text)
        else:
            current.append(para)
            current_len += len(p_text) + (2 if len(current) > 1 else 0)
    if current:
        chunks.append((current[0][0], current[-1][1], "\n\n".join(x[2] for x in current)))
    return chunks


def chunk_markdown(
    text: str,
    *,
    role: str,
    repo: str,
    rel_path: str,
    tier: int,
    max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
) -> tuple[list[dict], dict]:
    """Chunk Markdown by headings without ever truncating tails; return (chunks, file_summary)."""
    meta, body, body_start_line = _parse_frontmatter(text)
    lines = body.splitlines()
    h1 = meta.get("name", "")
    h2 = ""
    h3 = ""
    sections: list[tuple[str, int, list[str]]] = []
    cur_heading = h1 or rel_path
    cur_start = body_start_line
    cur_lines: list[str] = []
    in_code = False

    def _flush() -> None:
        nonlocal cur_lines
        if any(line.strip() for line in cur_lines):
            sections.append((cur_heading, cur_start, cur_lines))
        cur_lines = []

    headings_outline: list[str] = []
    for idx, line in enumerate(lines):
        lineno = body_start_line + idx
        if line.lstrip().startswith("```"):
            in_code = not in_code
            cur_lines.append(line)
            continue
        if not in_code:
            hm = _HEADING_RE.match(line)
            if hm:
                level = len(hm.group(1))
                title = hm.group(2).strip()
                if level == 1:
                    _flush()
                    h1, h2, h3 = title, "", ""
                    cur_heading = h1
                    cur_start = lineno
                    cur_lines = [line]
                    headings_outline.append(title)
                    continue
                if level == 2:
                    _flush()
                    h2, h3 = title, ""
                    cur_heading = f"{h1} > {h2}" if h1 else h2
                    cur_start = lineno
                    cur_lines = [line]
                    headings_outline.append(title)
                    continue
                if level == 3:
                    _flush()
                    h3 = title
                    parts = [p for p in (h1, h2, h3) if p]
                    cur_heading = " > ".join(parts)
                    cur_start = lineno
                    cur_lines = [line]
                    continue
        cur_lines.append(line)
    _flush()

    chunks: list[dict] = []
    for heading, s_start, s_lines in sections:
        section_text = "\n".join(s_lines).strip()
        if not section_text:
            continue
        if len(section_text) <= max_chars:
            pieces = [(s_start, s_start + len(s_lines) - 1, section_text)]
        else:
            pieces = _split_long_section(s_lines, s_start, max_chars)
        for l_start, l_end, piece in pieces:
            redacted = redact_text(piece).strip()
            if not redacted:
                continue
            locator = f"{role}:{repo}/{rel_path}#L{l_start}-L{l_end}"
            chunks.append({
                "id": locator,
                "role": role,
                "repo": repo,
                "path": rel_path,
                "tier": tier,
                "heading": redact_text(heading),
                "l_start": l_start,
                "l_end": l_end,
                "text": redacted,
            })
    meta_summary = " ".join(
        part for part in (meta.get("name", ""), meta.get("summary", ""), meta.get("summary_zh", "")) if part
    ).strip()
    if meta_summary and chunks:
        chunks[0]["meta_terms"] = redact_text(meta_summary)

    summary = {
        "role": role,
        "repo": repo,
        "path": rel_path,
        "tier": tier,
        "name": redact_text(meta.get("name", "")),
        "summary": redact_text(meta.get("summary") or meta.get("description") or ""),
        "summary_zh": redact_text(meta.get("summary_zh", "")),
        "headings": [redact_text(h) for h in headings_outline[:12]],
        "chunk_count": len(chunks),
    }
    return chunks, summary


def chunk_python_gate(
    text: str,
    *,
    role: str,
    repo: str,
    rel_path: str,
    tier: int,
    max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
) -> tuple[list[dict], dict]:
    """Extract mechanical guardrail contracts from Python check/harness scripts via stdlib ast."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [], {"role": role, "repo": repo, "path": rel_path, "tier": tier, "summary": "", "headings": [], "chunk_count": 0}

    chunks: list[dict] = []
    module_doc = (ast.get_docstring(tree) or "").strip()
    const_notes: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name) and t.id.isupper()]
            if not names:
                continue
            src_seg = ast.get_source_segment(text, node.value) or ""
            if len(src_seg) > 200:
                src_seg = src_seg[:200].rstrip() + "..."
            const_notes.append(f"{', '.join(names)} = {src_seg}")

    if module_doc or const_notes:
        header_lines = []
        if module_doc:
            header_lines.append(module_doc)
        if const_notes:
            header_lines.append("Constants:\n" + "\n".join(f"- {c}" for c in const_notes[:20]))
        body = redact_text("\n\n".join(header_lines))[:max_chars]
        l_end = min(len(text.splitlines()), max(1, (tree.body[0].end_lineno or 1) if tree.body else 1))
        locator = f"{role}:{repo}/{rel_path}#L1-L{l_end}"
        chunks.append({
            "id": locator,
            "role": role,
            "repo": repo,
            "path": rel_path,
            "tier": tier,
            "heading": f"{rel_path} (module contract)",
            "l_start": 1,
            "l_end": l_end,
            "text": body,
        })

    func_names: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if node.name.startswith("_"):
            continue
        func_names.append(node.name)
        doc = (ast.get_docstring(node) or "").strip()
        messages: list[str] = []
        for sub in ast.walk(node):
            if isinstance(sub, ast.Raise) and sub.exc is not None:
                seg = ast.get_source_segment(text, sub.exc)
                if seg:
                    messages.append(f"raise {seg[:160]}")
            elif isinstance(sub, ast.Call):
                fn = sub.func
                fn_name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                if fn_name in ("error", "fail", "exit", "append", "compile"):
                    for arg in sub.args[:2]:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and len(arg.value) >= 8:
                            messages.append(f"{fn_name}({arg.value[:160]!r})")
        if not doc and not messages:
            continue
        parts = [f"def/class {node.name}"]
        if doc:
            parts.append(doc)
        if messages:
            parts.append("Checks/Errors:\n" + "\n".join(f"- {m}" for m in dict.fromkeys(messages[:10])))
        piece = redact_text("\n".join(parts))[:max_chars]
        l_start = node.lineno
        l_end = node.end_lineno or node.lineno
        locator = f"{role}:{repo}/{rel_path}#L{l_start}-L{l_end}"
        chunks.append({
            "id": locator,
            "role": role,
            "repo": repo,
            "path": rel_path,
            "tier": tier,
            "heading": f"{rel_path}::{node.name}",
            "l_start": l_start,
            "l_end": l_end,
            "text": piece,
        })

    first_line = module_doc.splitlines()[0] if module_doc else f"Mechanical gate ({', '.join(func_names[:5])})"
    return chunks, {
        "role": role,
        "repo": repo,
        "path": rel_path,
        "tier": tier,
        "name": Path(rel_path).stem,
        "summary": redact_text(first_line),
        "summary_zh": "",
        "headings": func_names[:8],
        "chunk_count": len(chunks),
    }


def _build_shared_digest(
    repo_specs: list[tuple[str, str]],
    summaries: list[dict],
    *,
    max_chars: int = DEFAULT_DIGEST_MAX_CHARS,
) -> str:
    """Build deterministic compact shared prefix (ownership + outlines + bilingual skill catalog)."""
    lines: list[str] = ["# Live Operational Rules Baseline (Shared Digest)"]
    targets = [name for role, name in repo_specs if role == "target"]
    siblings = [name for role, name in repo_specs if role == "sibling"]
    lines.append("## Repository Ownership & Roles")
    lines.append(f"- target_repos: {', '.join(targets) if targets else '(none)'}")
    lines.append(f"- sibling_repos: {', '.join(siblings) if siblings else '(none)'}")
    lines.append(
        "- Classification rule: rules already enforced in target or sibling repos -> already_covered; "
        "uncovered gaps belonging to target_repos -> target_gap; "
        "uncovered gaps owned by sibling_repos -> route_to_sibling_repo."
    )

    tier1 = [s for s in summaries if s["tier"] == 1]
    if tier1:
        lines.append("\n## Core Governance Outlines")
        for item in tier1:
            heads = " | ".join(item["headings"][:10])
            suffix = f" — {heads}" if heads else ""
            lines.append(f"- [{item['role']}:{item['repo']}/{item['path']}]{suffix}")

    catalog = [s for s in summaries if s["tier"] in (2, 3)]
    if catalog:
        lines.append("\n## Skill, Playbook & Gate Catalog")
        for item in catalog:
            desc_parts = []
            if item.get("summary"):
                desc_parts.append(item["summary"])
            if item.get("summary_zh"):
                desc_parts.append(f"({item['summary_zh']})")
            if not desc_parts and item.get("headings"):
                desc_parts.append(" | ".join(item["headings"][:6]))
            desc = " ".join(desc_parts)
            lines.append(f"- [{item['role']}:{item['repo']}/{item['path']}] {desc}".rstrip())
    digest = redact_text("\n".join(lines).strip())
    if len(digest) <= max_chars:
        return digest
    # Drop trailing catalog entries cleanly at line boundaries rather than mid-word truncation
    kept: list[str] = []
    total = 0
    for line in digest.splitlines():
        if total + len(line) + 1 > max_chars - 40:
            kept.append("... [catalog lines omitted due to digest budget]")
            break
        kept.append(line)
        total += len(line) + 1
    return "\n".join(kept)


def build_baseline_index(
    target_repos: Iterable[Path],
    *,
    sibling_repos: Iterable[Path] = (),
    chunk_max_chars: int = DEFAULT_CHUNK_MAX_CHARS,
    digest_max_chars: int = DEFAULT_DIGEST_MAX_CHARS,
) -> dict:
    """Discover, redact, and semantically chunk target + sibling rule repos into a deterministic index."""
    if chunk_max_chars <= 0:
        raise ValueError("chunk_max_chars must be positive")
    if digest_max_chars <= 0:
        raise ValueError("digest_max_chars must be positive")

    repo_entries: list[tuple[str, Path]] = []
    seen_roots: set[Path] = set()
    for role, repos in (("target", target_repos), ("sibling", sibling_repos)):
        for repo in repos:
            root = repo.expanduser().resolve()
            if not root.is_dir():
                raise ValueError(f"baseline repo directory not found: {repo}")
            if root in seen_roots:
                continue
            seen_roots.add(root)
            repo_entries.append((role, root))

    chunks: list[dict] = []
    summaries: list[dict] = []
    repo_specs: list[tuple[str, str]] = []
    by_tier: Counter[int] = Counter()

    for role, root in repo_entries:
        repo_name = root.name
        repo_specs.append((role, repo_name))
        for rel in _list_repo_files(root):
            tier = _classify_rule_file(rel)
            if tier is None:
                continue
            path = root / rel
            if not path.is_file():
                continue
            raw = path.read_text(encoding="utf-8", errors="replace")
            if not raw.strip():
                continue
            if rel.endswith(".py"):
                file_chunks, summary = chunk_python_gate(
                    raw, role=role, repo=repo_name, rel_path=rel, tier=tier, max_chars=chunk_max_chars,
                )
            else:
                file_chunks, summary = chunk_markdown(
                    raw, role=role, repo=repo_name, rel_path=rel, tier=tier, max_chars=chunk_max_chars,
                )
            if file_chunks:
                chunks.extend(file_chunks)
                summaries.append(summary)
                by_tier[tier] += len(file_chunks)

    # Strict deterministic ordering for cache-key stability
    chunks.sort(key=lambda c: (0 if c["role"] == "target" else 1, c["repo"], c["path"], c["l_start"]))
    summaries.sort(key=lambda s: (s["tier"], 0 if s["role"] == "target" else 1, s["repo"], s["path"]))
    shared_digest = _build_shared_digest(repo_specs, summaries, max_chars=digest_max_chars)

    return {
        "version": BASELINE_INDEX_VERSION,
        "target_repos": [name for role, name in repo_specs if role == "target"],
        "sibling_repos": [name for role, name in repo_specs if role == "sibling"],
        "shared_digest": shared_digest,
        "chunks": chunks,
        "stats": {
            "repo_count": len(repo_specs),
            "target_repo_count": sum(1 for role, _ in repo_specs if role == "target"),
            "sibling_repo_count": sum(1 for role, _ in repo_specs if role == "sibling"),
            "file_count": len(summaries),
            "chunk_count": len(chunks),
            "tier_chunks": {str(k): by_tier[k] for k in sorted(by_tier)},
            "shared_digest_chars": len(shared_digest),
            "total_chunk_chars": sum(len(c["text"]) for c in chunks),
        },
    }


def is_baseline_index(obj: object) -> bool:
    return (
        isinstance(obj, dict)
        and obj.get("version") == BASELINE_INDEX_VERSION
        and isinstance(obj.get("shared_digest"), str)
        and isinstance(obj.get("chunks"), list)
    )


def _extract_query_terms(record: dict) -> dict[str, float]:
    """Build region-weighted query term vector from a span/memory record."""
    text = str(record.get("text") or "")
    lines = text.splitlines()
    user_or_err: list[str] = []
    asst_lines: list[str] = []
    other_lines: list[str] = []
    for line in lines:
        if _SPAN_USER_OR_ERR_RE.match(line):
            user_or_err.append(line)
        elif _SPAN_ASST_RE.match(line):
            asst_lines.append(line)
        else:
            other_lines.append(line)

    merged: dict[str, float] = {}

    def _merge(part_text: str, scale: float) -> None:
        if not part_text:
            return
        for term, w in tokenize_weighted(part_text).items():
            merged[term] = merged.get(term, 0.0) + w * scale

    _merge("\n".join(user_or_err), 2.0)
    _merge("\n".join(asst_lines[-2:]), 1.5)
    _merge("\n".join(asst_lines[:-2]), 0.8)
    _merge("\n".join(other_lines), 1.0)

    taxonomy = record.get("l1_taxonomy")
    if isinstance(taxonomy, str) and taxonomy in _TAXONOMY_HINTS:
        _merge(_TAXONOMY_HINTS[taxonomy], 0.5)

    return merged


class RuleRetriever:
    """In-memory pure-stdlib BM25 retriever over a baseline index."""

    def __init__(self, index: dict, *, k1: float = DEFAULT_BM25_K1, b: float = DEFAULT_BM25_B) -> None:
        self.index = index
        self.k1 = k1
        self.b = b
        self.chunks: list[dict] = list(index.get("chunks") or [])
        self._doc_tf: list[dict[str, float]] = []
        self._doc_len: list[float] = []
        df: Counter[str] = Counter()
        for chunk in self.chunks:
            doc_text = (
                f"{chunk.get('path', '')} {chunk.get('heading', '')} "
                f"{chunk.get('meta_terms', '')}\n{chunk.get('text', '')}"
            )
            tf = tokenize_weighted(doc_text)
            self._doc_tf.append(tf)
            self._doc_len.append(sum(tf.values()) or 1.0)
            for term in tf:
                df[term] += 1
        n_docs = len(self.chunks)
        self._avgdl = (sum(self._doc_len) / n_docs) if n_docs else 1.0
        self._idf = {
            term: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def retrieve(
        self,
        record: dict,
        *,
        top_k: int = DEFAULT_TOP_K,
        max_chars: int = DEFAULT_RETRIEVAL_MAX_CHARS,
        max_per_file: int = DEFAULT_MAX_CHUNKS_PER_FILE,
    ) -> tuple[list[dict], dict]:
        if not self.chunks or top_k <= 0:
            return [], {"top_chunks": [], "max_score": 0.0, "low_lexical_overlap": True}

        q_terms = _extract_query_terms(record)
        if not q_terms:
            return [], {"top_chunks": [], "max_score": 0.0, "low_lexical_overlap": True}

        scored: list[tuple[float, int, str, str, int, int]] = []
        for idx, (chunk, tf, dl) in enumerate(zip(self.chunks, self._doc_tf, self._doc_len, strict=True)):
            score = 0.0
            for term, q_weight in q_terms.items():
                freq = tf.get(term)
                if not freq:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = freq + self.k1 * (1.0 - self.b + self.b * dl / self._avgdl)
                score += q_weight * idf * (freq * (self.k1 + 1.0)) / denom
            if score > 0.0:
                role_rank = 0 if chunk["role"] == "target" else 1
                scored.append((score, role_rank, chunk["repo"], chunk["path"], chunk["l_start"], idx))

        # Deterministic tie-breaking: score desc, target before sibling, repo, path, line asc
        scored.sort(key=lambda item: (-round(item[0], 6), item[1], item[2], item[3], item[4]))

        selected_indices: list[tuple[float, int]] = []
        file_counts: Counter[tuple[str, str]] = Counter()
        used_chars = 0
        has_sibling_candidates = any(self.chunks[item[5]]["role"] == "sibling" for item in scored)
        reserve_sibling = 1 if (has_sibling_candidates and top_k >= 3) else 0

        def _try_add(score: float, idx: int) -> bool:
            nonlocal used_chars
            chunk = self.chunks[idx]
            fkey = (chunk["repo"], chunk["path"])
            if file_counts[fkey] >= max_per_file:
                return False
            clen = len(chunk["text"]) + len(chunk["id"]) + len(chunk["heading"]) + 16
            if used_chars + clen > max_chars:
                return False
            selected_indices.append((score, idx))
            file_counts[fkey] += 1
            used_chars += clen
            return True
        main_limit = max(1, top_k - reserve_sibling)
        for score, _, _, _, _, idx in scored:
            if len(selected_indices) >= main_limit:
                break
            _try_add(score, idx)

        if reserve_sibling and not any(self.chunks[idx]["role"] == "sibling" for _, idx in selected_indices):
            for score, _, _, _, _, idx in scored:
                if self.chunks[idx]["role"] == "sibling" and idx not in {i for _, i in selected_indices}:
                    if _try_add(score, idx):
                        break

        for score, _, _, _, _, idx in scored:
            if len(selected_indices) >= top_k:
                break
            if idx in {i for _, i in selected_indices}:
                continue
            _try_add(score, idx)

        chosen = [{**self.chunks[idx], "score": round(score, 3)} for score, idx in selected_indices]
        max_score = round(chosen[0]["score"], 3) if chosen else 0.0
        meta = {
            "top_chunks": [{"locator": c["id"], "heading": c["heading"], "score": c["score"]} for c in chosen],
            "max_score": max_score,
            "low_lexical_overlap": max_score < 5.0,
        }
        return chosen, meta

    def format_state(
        self,
        record: dict,
        *,
        top_k: int = DEFAULT_TOP_K,
        max_chars: int = DEFAULT_RETRIEVAL_MAX_CHARS,
    ) -> tuple[str, dict]:
        """Compose prefix-cache-friendly 3-part state: Shared Digest -> Retrieved Chunks -> Span."""
        chosen, meta = self.retrieve(record, top_k=top_k, max_chars=max_chars)
        confidence = "low" if meta["low_lexical_overlap"] else "high"
        blocks = [
            f"# Retrieved Candidate Rules for This Span "
            f"(Top-{len(chosen)} of {len(self.chunks)} chunks; lexical_coverage={confidence}, top_bm25={meta['max_score']})"
        ]
        if chosen:
            for chunk in chosen:
                blocks.append(f"### [{chunk['id']} | {chunk['heading']}]\n{chunk['text']}")
        else:
            blocks.append("(No lexical rule chunks matched this span; inspect Shared Digest catalog above.)")
        retrieved_section = "\n\n".join(blocks)
        span_text = redact_text(str(record.get("text") or ""))
        state = (
            f"{self.index['shared_digest']}\n\n---\n"
            f"{retrieved_section}\n\n---\n"
            f"# Candidate Span\n{span_text}"
        )
        return state, meta
