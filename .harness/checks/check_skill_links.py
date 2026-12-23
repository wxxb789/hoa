"""Check every `../<name>/` reference that leaves a skill directory.

A parent chains to a sibling skill with a path relative to its own file, e.g.
`Read ../<child>/SKILL.md`, and the sibling must sit in the parent's own
category. Also validates how skill Markdown and launchers invoke skill scripts
via `uv run` and checks `references/*.md` citations inside skill scripts.

Usage:
    uv run python .harness/checks/check_skill_links.py

Exit codes: 0 every sibling reference and script command is valid, 1 at least one error.
"""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import skill_paths  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402
from shell_tokens import (  # noqa: E402
    POWERSHELL_DIALECTS,
    PYTHON_NAMES,
    iter_shell_segments,
    python_target_tokens,
    strip_command_prefixes,
    strip_powershell_block_comments,
    uv_run_target_tokens,
)

ROOT = HARNESS_DIR.parent
SKILLS = ROOT / "skills"

# `../` runs that start a path token (not `x/../`, not the tail of `...`), then a
# name segment and its trailing slash. The rest stops at Markdown/quote delimiters.
REFERENCE = re.compile(
    r"(?<![\w./-])((?:\.\./)+)([A-Za-z0-9][A-Za-z0-9._-]*)/([^\s)\]`'\"#]*)")
PLACEHOLDER = re.compile(r"[<>*]|\.\.\.")
TEST_FILE = re.compile(r"test[_-]")
# Allow PowerShell backtick-escaped `` `} `` inside `${...}` (e.g. `${my`}/dir}/scripts/run.py`).
LEADING_VARIABLE = re.compile(r"^(?:\$\{(?:`.|[^}`])*\}|\$\w+|<[^>]*>|~)/")
UV_SHEBANG = "#!/usr/bin/env -S uv run --script"
SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".ps1"}
SHELL_PYTHON = re.compile(r"(?<![\w./$<'\"-])python3?(?:\.exe)?(?=\s|$)")
UV_PREFIX = re.compile(r"(?<![\w-])uv\s+run\b[^|;&]*$")
SCRIPT_REF_LINK = re.compile(r"(?<![\w./-])(references/[A-Za-z0-9][A-Za-z0-9._/-]+\.md)(?![\w./-])")
PEP_723 = re.compile(r"^# /// script\s*$", re.M)


def _make_markdown_parser() -> MarkdownIt:
    """Build a CommonMark+table parser that records exact source offsets on inline tokens."""
    md = MarkdownIt("commonmark").enable("table")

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
        if rule.name in ("backticks", "link", "image"):
            rule.fn = _wrap_rule(rule.fn)
    md.inline.ruler.__cache__ = None
    return md


_MD = _make_markdown_parser()


@dataclass(frozen=True)
class Reference:
    source: Path   # file holding the reference
    line: int
    text: str      # the reference as written
    scope: str     # "sibling", "skill-relative" or "category-traversal"
    name: str      # sibling skill name
    rest: str      # path inside the sibling, anchor stripped
    ups: int = 0   # number of `../` climbs in the reference
    target: Path | None = None  # the lexically normalized target


def skill_files(skill_dir: Path) -> list[Path]:
    """The files whose `../` references count: SKILL.md and references/**/*.md."""
    files = [skill_dir / "SKILL.md"] if (skill_dir / "SKILL.md").is_file() else []
    references_dir = skill_dir / "references"
    if references_dir.is_dir():
        files.extend(
            sorted(
                path
                for path in references_dir.rglob("*")
                if path.is_file() and path.suffix.lower() == ".md"
            )
        )
    return files


def _clean(token: str) -> str:
    """Strip trailing Markdown punctuation, keeping a whole `..` path segment."""
    if token.endswith("..."):
        return token[:-3]
    while token and token[-1] in ".,;:":
        if token.endswith("..") and (len(token) == 2 or token[-3] == "/"):
            break
        token = token[:-1]
    return token


def references(skill_dir: Path, skills_root: Path | None = None) -> list[Reference]:
    """Every `../` reference that leaves `skill_dir`, resolved lexically."""
    roots = skill_paths.curated_roots(skills_root) if skills_root is not None else (skill_dir.parent.parent,)
    found = []
    for path in skill_files(skill_dir):
        depth = len(path.relative_to(skill_dir).parts) - 1
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            for match in REFERENCE.finditer(line):
                ups = match.group(1).count("../")
                name = match.group(2)
                token = _clean(match.group(0))
                rest = _clean(match.group(3))
                target = Path(os.path.normpath(path.parent / token))
                if target.is_relative_to(skill_dir):
                    if (not target.exists()
                            and (skill_dir.parent / name / "SKILL.md").is_file()):
                        found.append(Reference(path, number, token, "skill-relative", name,
                                               rest, ups))
                    continue
                if not any(target.is_relative_to(curated) for curated in roots):
                    continue
                if ups == depth + 1:
                    found.append(Reference(path, number, token, "sibling", name, rest, ups))
                    continue
                found.append(Reference(path, number, token, "category-traversal", name, rest,
                                       ups, target))
    return found


def siblings(skill_dir: Path) -> set[str]:
    """Names of the sibling skills `skill_dir` references through `../`."""
    return {ref.name for ref in references(skill_dir) if ref.scope == "sibling"}


def _code_spans_with_dialect(path: Path) -> list[tuple[int, str, str]]:
    """Return sorted (1-based line, text, dialect) for fenced, indented, and inline code."""
    text = path.read_text(encoding="utf-8")
    spans: list[tuple[int, str, str]] = []

    def _walk_inline(children: list, base_line: int, raw: str) -> None:
        for child in children:
            if child.type == "code_inline":
                pos = child.meta.get("src_pos")
                span_line = base_line + (raw.count("\n", 0, pos) if isinstance(pos, int) else 0)
                spans.append((span_line, child.content.replace("\n", " "), ""))
            elif child.children:
                pos = child.meta.get("src_pos")
                nested_base = base_line + (raw.count("\n", 0, pos) if isinstance(pos, int) else 0)
                _walk_inline(child.children, nested_base, child.content or "")

    for token in _MD.parse(text):
        if token.type == "fence":
            info_parts = (token.info or "").strip().split(None, 1)
            dialect = info_parts[0].casefold() if info_parts else ""
            start_line = (token.map[0] + 2) if token.map else 1
            fence_body = (
                strip_powershell_block_comments(token.content)
                if dialect in POWERSHELL_DIALECTS
                else token.content
            )
            for offset, line in enumerate(fence_body.splitlines()):
                spans.append((start_line + offset, line, dialect))
        elif token.type == "code_block":
            start_line = (token.map[0] + 1) if token.map else 1
            for offset, line in enumerate(token.content.splitlines()):
                spans.append((start_line + offset, line, ""))
        elif token.type == "inline" and token.children:
            base_line = (token.map[0] + 1) if token.map else 1
            _walk_inline(token.children, base_line, token.content or "")

    return sorted(spans, key=lambda item: (item[0], item[1]))


def code_spans(path: Path) -> list[tuple[int, str]]:
    """(line, text) of every fenced-code line and inline code span in a Markdown file.

    An inline span may wrap inside its paragraph; it is reported at its first line.
    """
    return [(line, text) for line, text, _ in _code_spans_with_dialect(path)]


def resolve_script(token: str, source: Path, skill_dir: Path, skills_root: Path) -> Path | None:
    """The file under curated skill roots a command's script token names, or None."""
    rest = token.strip("\"'").replace("\\", "/")
    while LEADING_VARIABLE.match(rest):
        rest = LEADING_VARIABLE.sub("", rest, count=1)
    if not rest or "$" in rest or "<" in rest:
        return None
    roots = [r.resolve() for r in skill_paths.curated_roots(skills_root)]
    for base in (skill_dir, source.parent, skill_dir.parent, skills_root, skills_root.parent):
        candidate = Path(os.path.normpath(base / rest)).resolve()
        if candidate.is_file() and any(candidate.is_relative_to(root) for root in roots):
            return candidate
    return None


def script_errors(skill_dir: Path, skills_root: Path) -> list[str]:
    """Errors for `uv run` and bare-python commands that run scripts in skill Markdown."""
    errors = []
    repo = skills_root.resolve().parent
    for path in skill_files(skill_dir):
        where_file = path.relative_to(skills_root.parent).as_posix()
        for number, code, dialect in _code_spans_with_dialect(path):
            where = f"{where_file}:{number}"
            for raw_segment in iter_shell_segments(code, dialect=dialect):
                segment = strip_command_prefixes(raw_segment)
                if not segment:
                    continue
                exe = segment[0]
                if exe == "uv" and len(segment) >= 2 and segment[1] == "run":
                    target, options = uv_run_target_tokens(segment[2:])
                    has_project_flag = any(
                        opt in ("--no-project", "--project") or opt.startswith("--project=")
                        for opt in options
                    )
                    if target in PYTHON_NAMES and not has_project_flag:
                        errors.append(
                            f"{where}: uv run {target} without --no-project syncs the user's "
                            f"project; write uv run --no-project {target}"
                        )
                        continue
                    if target is None or not target.endswith(".py"):
                        continue
                    if "$(" in target:
                        continue
                    script = resolve_script(target, path, skill_dir, skills_root)
                    if script is None:
                        errors.append(f"{where}: uv run target {target} does not resolve to a file "
                                      f"under skills/")
                    elif not PEP_723.search(script.read_text(encoding="utf-8")):
                        errors.append(f"{where}: uv run target {script.relative_to(repo).as_posix()} "
                                      f"has no PEP 723 '# /// script' block")
                    continue
                if exe in PYTHON_NAMES:
                    target = python_target_tokens(segment[1:])
                    if target is None or not target.endswith(".py"):
                        continue
                    script = resolve_script(target, path, skill_dir, skills_root)
                    if script is not None and not TEST_FILE.match(script.name):
                        errors.append(f"{where}: bare python runs {script.relative_to(repo).as_posix()}; "
                                      f"write uv run {target}")
    return errors


def _skill_scripts(skill_dir: Path) -> list[Path]:
    return sorted(
        p for p in skill_dir.rglob("*")
        if p.suffix in SCRIPT_SUFFIXES
        and "tests" not in p.relative_to(skill_dir).parts
        and not TEST_FILE.match(p.name)
    )


def shebang_errors(skill_dir: Path, skills_root: Path) -> list[str]:
    """Errors for a non-test skill script whose shebang or shell launcher bypasses uv."""
    errors = []
    for path in _skill_scripts(skill_dir):
        where = path.relative_to(skills_root.parent).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        if path.suffix == ".py":
            if lines and lines[0].startswith("#!") and lines[0].rstrip() != UV_SHEBANG:
                errors.append(f"{where}:1: shebang {lines[0].rstrip()!r} bypasses uv; "
                              f"write {UV_SHEBANG}")
            continue
        for number, line in enumerate(lines, 1):
            code = line.split("#", 1)[0] if path.suffix != ".ps1" else line
            if SHELL_PYTHON.search(code) and not UV_PREFIX.search(code):
                errors.append(f"{where}:{number}: bare python in a launcher; write "
                              f"uv run <script> or uv run --no-project python")
    return errors


def script_reference_errors(skill_dir: Path, skills_root: Path) -> list[str]:
    """Errors for broken `references/*.md` links in non-test scripts and Markdown links."""
    errors = []
    for path in _skill_scripts(skill_dir):
        where = path.relative_to(skills_root.parent).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, 1):
            for match in SCRIPT_REF_LINK.finditer(line):
                ref_rel = match.group(1)
                if PLACEHOLDER.search(ref_rel):
                    continue
                # Skip single-letter illustrative filenames like `references/x.md`.
                if len(Path(ref_rel).stem) <= 1:
                    continue
                if not (skill_dir / ref_rel).is_file():
                    errors.append(
                        f"{where}:{number}: script references missing {ref_rel} in "
                        f"{skill_dir.relative_to(skills_root.parent).as_posix()}/"
                    )

    def _walk_links(children: list, base_line: int, raw: str, out: list[tuple[int, str]]) -> None:
        for child in children:
            if child.type == "link_open":
                href = str(child.attrGet("href") or "")
                pos = child.meta.get("src_pos")
                line_no = base_line + (raw.count("\n", 0, pos) if isinstance(pos, int) else 0)
                out.append((line_no, href))
            if child.children:
                pos = child.meta.get("src_pos")
                nested = base_line + (raw.count("\n", 0, pos) if isinstance(pos, int) else 0)
                _walk_links(child.children, nested, child.content or "", out)

    for path in skill_files(skill_dir):
        where = path.relative_to(skills_root.parent).as_posix()
        text = path.read_text(encoding="utf-8")
        links: list[tuple[int, str]] = []
        for tok in _MD.parse(text):
            if tok.type == "inline" and tok.children:
                base_line = (tok.map[0] + 1) if tok.map else 1
                _walk_links(tok.children, base_line, tok.content or "", links)
        for number, href in links:
            try:
                parsed = urlsplit(href.strip())
            except ValueError:
                # An invalid URL authority cannot refer to a file in the skill.
                continue
            if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
                continue
            target_str = unquote(parsed.path)
            if (
                PurePosixPath(target_str).suffix.lower() != ".md"
                or any(marker in target_str for marker in ("<", ">", "*", "..."))
            ):
                continue
            resolved = Path(os.path.normpath(path.parent / target_str))
            if not resolved.is_relative_to(skill_dir):
                continue
            if not resolved.is_file():
                errors.append(
                    f"{where}:{number}: link references missing {target_str} in "
                    f"{skill_dir.relative_to(skills_root.parent).as_posix()}/"
                )
    return errors


def check(skills_root: Path, *, packages: Iterable[Path] | None = None) -> list[str]:
    """Return the errors for every skill under skills_root."""
    errors = []
    all_packages = list(skill_paths.skill_dirs(skills_root)) if packages is None else list(packages)
    valid_by_name: dict[str, list[Path]] = {}
    for pkg in all_packages:
        if (pkg / "SKILL.md").is_file():
            valid_by_name.setdefault(pkg.name, []).append(pkg)

    for skill_dir in all_packages:
        if not (skill_dir / "SKILL.md").is_file():
            continue
        errors.extend(script_errors(skill_dir, skills_root))
        errors.extend(shebang_errors(skill_dir, skills_root))
        errors.extend(script_reference_errors(skill_dir, skills_root))
        category = skill_dir.parent
        for ref in references(skill_dir, skills_root):
            where = f"{ref.source.relative_to(skills_root.parent).as_posix()}:{ref.line}"
            if ref.scope == "skill-relative":
                errors.append(f"{where}: {ref.text} resolves inside the skill; paths are relative "
                              f"to the file holding them, so the sibling is "
                              f"{'../' * (len(ref.source.relative_to(skill_dir).parts))}{ref.name}/")
                continue
            if ref.scope == "category-traversal":
                target = ref.target.relative_to(skills_root.parent).as_posix()
                errors.append(f"{where}: {ref.text} climbs above {category.name}/ and resolves "
                              f"to {target}; "
                              f"chained skills must be named from the same category")
                continue
            sibling = category / ref.name
            if not (sibling / "SKILL.md").is_file():
                elsewhere = valid_by_name.get(ref.name, [])
                if elsewhere:
                    target = elsewhere[0].relative_to(skills_root.parent).as_posix()
                    errors.append(f"{where}: {ref.text} is a cross-category reference to "
                                  f"{target}/SKILL.md; keep chained skills in the same category")
                else:
                    errors.append(f"{where}: {ref.text} names no sibling skill "
                                  f"(expected {sibling.relative_to(skills_root.parent).as_posix()}/"
                                  f"SKILL.md)")
                continue
            if ref.rest:
                if ".." in PurePosixPath(ref.rest).parts:
                    errors.append(f"{where}: {ref.text} escapes "
                                  f"{sibling.relative_to(skills_root.parent).as_posix()}/ through "
                                  f"{ref.rest!r}")
                    continue
                if not PLACEHOLDER.search(ref.rest):
                    target = sibling.joinpath(*PurePosixPath(ref.rest).parts)
                    if not target.exists():
                        errors.append(f"{where}: {ref.text} does not exist in "
                                      f"{sibling.relative_to(skills_root.parent).as_posix()}/ "
                                      f"(got {ref.rest!r})")
    return errors


def run(ctx: CheckContext) -> CheckResult:
    skills_root = ctx.root / "skills"
    if not skills_root.is_dir():
        return CheckResult("FAIL", f"no skills directory at {skills_root}")
    errors = check(skills_root, packages=ctx.skill_dirs())
    if errors:
        return CheckResult("FAIL", f"{len(errors)} error(s)", tuple(errors))
    return CheckResult("PASS", "sibling references OK; script commands OK")


def main(argv=None) -> int:
    if not SKILLS.is_dir():
        print(f"check_skill_links: no skills directory at {SKILLS}", file=sys.stderr)
        return 1
    errors = check(SKILLS)
    for error in errors:
        print(error)
    if errors:
        print(f"check_skill_links: {len(errors)} error(s)", file=sys.stderr)
        return 1
    print("check_skill_links: sibling references OK; script commands OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
