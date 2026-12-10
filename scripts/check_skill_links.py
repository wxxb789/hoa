#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py>=3"]
# ///
"""Check every `../<name>/` reference that leaves a skill directory.

A parent chains to a sibling skill with a path relative to its own file, e.g.
`Read ../<child>/SKILL.md`, and the sibling must sit in the parent's own
category. Each such reference in a skill's `SKILL.md` or `references/**/*.md`
is resolved lexically against the file that holds it:

- a path that stays inside the skill is ignored, unless it lands on a missing
  `<name>/` while `<category>/<name>` is a skill: that sibling link was written
  with too few `../` for its own file's depth (`../../<name>/` from
  `references/`, `../../../<name>/` from `references/phases/`) -- an error;
- a canonical sibling path climbs exactly to the source package's parent and
  must resolve to that parent's `<name>/SKILL.md` and, unless it carries a
  `<placeholder>` or glob, the named file or directory there (`#anchor`
  stripped, and no `..` inside the suffix) -- otherwise an error;
- a sibling name that is unresolved in the category but exists in another
  category is a cross-category error; a name that exists nowhere is a missing
  sibling;
- a path that climbs above the category and resolves inside the curated root is a
  cross-category error even when the written path names the source's own
  category; a path that resolves outside the curated root is not a sibling link
  and is ignored.

It also checks how skill Markdown runs a skill's own Python scripts, in fenced
code blocks and inline code:

- a `uv run <path>.py` target must resolve to a file under `skills/` that
  carries a PEP 723 `# /// script` block; without one, `uv run` inside a user's
  project installs that project's environment instead of an isolated one;
- `uv run python`/`python3` must carry `--no-project` (or name its own
  `--project`), or it syncs the user's project environment too;
- a bare `python`/`python3` command (not `uv run ... python`) must not run a
  file under `skills/` (write `uv run <path>`); a `test_*`/`test-*` file is
  exempt, since dated evidence quotes how a suite was run;
- a skill's `.py` file outside `tests/` that starts with a shebang must use
  `#!/usr/bin/env -S uv run --script`, so running it directly also honours its
  `requires-python` (a bare `python3` is often older; test files are exempt).
- a skill's `.sh`/`.bash`/`.ps1` launcher outside `tests/` must not call a bare
  `python`/`python3`: it goes through `uv run` too.

Script paths resolve against the skill directory, the file holding them, the
skill's category (the checkout-shaped host root), `skills/` and the repository
root, after dropping a leading `$VAR/`, `${...}/`, `<placeholder>/` or `~/`.

Usage:
    uv run scripts/check_skill_links.py

Exit codes: 0 every sibling reference and script command is valid, 1 at least one error.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from markdown_it import MarkdownIt

import skill_paths

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"

# `../` runs that start a path token (not `x/../`, not the tail of `...`), then a
# name segment and its trailing slash. The rest stops at Markdown/quote delimiters.
REFERENCE = re.compile(
    r"(?<![\w./-])((?:\.\./)+)([A-Za-z0-9][A-Za-z0-9._-]*)/([^\s)\]`'\"#]*)")
PLACEHOLDER = re.compile(r"[<>*]|\.\.\.")
TEST_FILE = re.compile(r"test[_-]")
UV_VALUE_OPTIONS = {"--with", "--with-requirements", "--with-editable", "--project", "--directory",
                    "--python", "-p", "--env-file", "--extra", "--group", "--index", "--package",
                    "--script", "--gui-script", "--from", "--index-url", "--extra-index-url",
                    "--find-links", "-f", "--exclude-newer", "--python-preference", "--cache-dir",
                    "--config-file", "--color"}
PYTHON_VALUE_OPTIONS = {"-X", "-W", "--check-hash-based-pycs"}
PYTHON_STOP_OPTIONS = {"-c", "-m"}
PYTHON_NAMES = frozenset({"python", "python3", "python.exe", "python3.exe"})
SHELL_SEPARATORS = frozenset({"|", "||", "&", "&&", ";", ";;", "(", ")", "\n"})
SHELL_CMD_PREFIXES = frozenset({"env", "sudo", "command", "exec", "nohup", "time", "timeout",
                                "if", "elif", "then", "else", "do", "while", "until", "!"})
SHELL_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SHELL_SUBSHELL_START = re.compile(r"\$\(")
LEADING_VARIABLE = re.compile(r"^(?:\$\{[^}]*\}|\$\w+|<[^>]*>|~)/")
UV_SHEBANG = "#!/usr/bin/env -S uv run --script"
SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".ps1"}
SHELL_PYTHON = re.compile(r"(?<![\w./$<'\"-])python3?(?:\.exe)?(?=\s|$)")
UV_PREFIX = re.compile(r"(?<![\w-])uv\s+run\b[^|;&]*$")
SCRIPT_REF_LINK = re.compile(r"(?<![\w./-])(references/[A-Za-z0-9][A-Za-z0-9._/-]+\.md)(?![\w./-])")
PEP_723 = re.compile(r"^# /// script\s*$", re.M)
_MD = MarkdownIt("commonmark").enable("table")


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
    references = skill_dir / "references"
    if references.is_dir():
        files.extend(sorted(path for path in references.rglob("*.md") if path.is_file()))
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


def _find_exact_backtick_run(raw: str, markup: str, start: int) -> int:
    """Find the next exact run of `markup` backticks (not adjacent to another backtick)."""
    run_len = len(markup)
    pos = start
    while True:
        idx = raw.find(markup, pos)
        if idx == -1:
            return -1
        before_ok = idx == 0 or raw[idx - 1] != "`"
        after_ok = idx + run_len == len(raw) or raw[idx + run_len] != "`"
        if before_ok and after_ok:
            return idx
        pos = idx + 1


def code_spans(path: Path) -> list[tuple[int, str]]:
    """(line, text) of every fenced-code line and inline code span in a Markdown file.

    An inline span may wrap inside its paragraph; it is reported at its first line.
    """
    text = path.read_text(encoding="utf-8")
    spans: list[tuple[int, str]] = []

    def _walk_inline(children: list, base_line: int, raw: str) -> None:
        cursor = 0
        line_offset = 0
        for child in children:
            ctype = child.type
            if ctype in ("softbreak", "hardbreak"):
                line_offset += 1
                nl = raw.find("\n", cursor)
                if nl != -1:
                    cursor = nl + 1
            elif ctype == "code_inline":
                markup = child.markup or "`"
                open_idx = _find_exact_backtick_run(raw, markup, cursor)
                if open_idx != -1:
                    span_line = base_line + raw.count("\n", 0, open_idx)
                    close_idx = _find_exact_backtick_run(raw, markup, open_idx + len(markup))
                    cursor = (close_idx + len(markup)) if close_idx != -1 else len(raw)
                    line_offset = raw.count("\n", 0, cursor)
                else:
                    span_line = base_line + line_offset
                spans.append((span_line, child.content.replace("\n", " ")))
            elif child.children:
                _walk_inline(child.children, base_line + line_offset, child.content or "")

    for token in _MD.parse(text):
        if token.type == "fence":
            start_line = (token.map[0] + 2) if token.map else 1
            for offset, line in enumerate(token.content.splitlines()):
                spans.append((start_line + offset, line))
        elif token.type == "code_block":
            start_line = (token.map[0] + 1) if token.map else 1
            for offset, line in enumerate(token.content.splitlines()):
                spans.append((start_line + offset, line))
        elif token.type == "inline" and token.children:
            base_line = (token.map[0] + 1) if token.map else 1
            _walk_inline(token.children, base_line, token.content or "")

    return sorted(spans)


def resolve_script(token: str, source: Path, skill_dir: Path, skills_root: Path) -> Path | None:
    """The file under curated skill roots a command's script token names, or None."""
    rest = token.strip("\"'")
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


def uv_run_target(command: str) -> tuple[str | None, list[str]]:
    """The first positional argument of `uv run` and the uv options before it."""
    try:
        tokens = shlex.split(command, comments=True)
    except ValueError:
        return None, []
    return _uv_run_target_tokens(tokens)


def _uv_run_target_tokens(tokens: list[str]) -> tuple[str | None, list[str]]:
    """Return (target, options) from argv tokens after `uv run`."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            next_tok = tokens[index + 1] if index + 1 < len(tokens) else None
            return next_tok, tokens[:index]
        if not token.startswith("-"):
            return token, tokens[:index]
        if "=" in token:
            index += 1
        else:
            index += 2 if token in UV_VALUE_OPTIONS else 1
    return None, tokens


def _python_target_tokens(tokens: list[str]) -> str | None:
    """Return the script target passed to python/python3, or None for -c/-m/stdin."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            return tokens[index + 1] if index + 1 < len(tokens) else None
        if token == "-" or not token.startswith("-"):
            return None if token == "-" else token
        if token in PYTHON_STOP_OPTIONS or any(
            token.startswith(opt) and len(token) > len(opt) for opt in PYTHON_STOP_OPTIONS
        ):
            return None
        if token in PYTHON_VALUE_OPTIONS:
            index += 2
            continue
        if "=" in token or token.startswith(("-X", "-W")):
            index += 1
            continue
        index += 1
    return None


def _extract_subshells(token: str) -> list[str]:
    """Extract balanced `$(...)` command substitution bodies embedded in a shell token."""
    found: list[str] = []
    pos = 0
    n = len(token)
    while pos < n:
        m = SHELL_SUBSHELL_START.search(token, pos)
        if not m:
            break
        depth = 1
        i = m.end()
        while i < n and depth > 0:
            ch = token[i]
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if depth == 0:
            found.append(token[m.end():i])
            pos = i + 1
        else:
            break
    return found


def _iter_shell_segments(code: str) -> list[list[str]]:
    """Split a shell snippet into simple-command token lists using shlex, recursing into $(...)."""
    lex = shlex.shlex(code, posix=True, punctuation_chars="|;&()")
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        return []

    segments: list[list[str]] = []
    current: list[str] = []
    nested: list[str] = []
    for tok in tokens:
        if tok in SHELL_SEPARATORS:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
            if "$(" in tok:
                nested.extend(_extract_subshells(tok))
    if current:
        segments.append(current)
    for sub in nested:
        segments.extend(_iter_shell_segments(sub))
    return segments


def _strip_command_prefixes(segment: list[str]) -> list[str]:
    """Drop leading env assignments and shell keywords/wrappers before the executable."""
    i = 0
    n = len(segment)
    while i < n:
        tok = segment[i]
        if SHELL_ASSIGN.match(tok):
            i += 1
            continue
        if tok in SHELL_CMD_PREFIXES:
            i += 1
            # Skip simple wrapper flags (e.g. `env -u FOO`, `timeout 10`).
            if tok in ("env", "sudo", "timeout"):
                while i < n and (segment[i].startswith("-") or SHELL_ASSIGN.match(segment[i])):
                    i += 1
                if tok == "timeout" and i < n and re.match(r"^\d+(?:\.\d+)?[smhd]?$", segment[i]):
                    i += 1
            continue
        break
    return segment[i:]


def script_errors(skill_dir: Path, skills_root: Path) -> list[str]:
    """Errors for `uv run` and bare-python commands that run scripts in skill Markdown."""
    errors = []
    repo = skills_root.resolve().parent
    for path in skill_files(skill_dir):
        where_file = path.relative_to(skills_root.parent).as_posix()
        for number, code in code_spans(path):
            where = f"{where_file}:{number}"
            for raw_segment in _iter_shell_segments(code):
                segment = _strip_command_prefixes(raw_segment)
                if not segment:
                    continue
                exe = segment[0]
                if exe == "uv" and len(segment) >= 2 and segment[1] == "run":
                    target, options = _uv_run_target_tokens(segment[2:])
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
                    target = _python_target_tokens(segment[1:])
                    if target is None or not target.endswith(".py"):
                        continue
                    script = resolve_script(target, path, skill_dir, skills_root)
                    if script is not None and not TEST_FILE.match(script.name):
                        errors.append(f"{where}: bare python runs {script.relative_to(repo).as_posix()}; "
                                      f"write uv run {target}")
    return errors


def shebang_errors(skill_dir: Path, skills_root: Path) -> list[str]:
    """Errors for a non-test skill script whose shebang or shell launcher bypasses uv."""
    errors = []
    for path in sorted(p for p in skill_dir.rglob("*") if p.suffix in SCRIPT_SUFFIXES):
        relative = path.relative_to(skill_dir)
        if "tests" in relative.parts or TEST_FILE.match(path.name):
            continue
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
    """Errors for broken `references/*.md` paths cited inside non-test skill scripts."""
    errors = []
    for path in sorted(p for p in skill_dir.rglob("*") if p.suffix in SCRIPT_SUFFIXES):
        relative = path.relative_to(skill_dir)
        if "tests" in relative.parts or TEST_FILE.match(path.name):
            continue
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
    return errors


def check(skills_root: Path) -> list[str]:
    """Return the errors for every skill under skills_root."""
    errors = []
    for skill_dir in skill_paths.skill_dirs(skills_root):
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
                elsewhere = [path for path in skill_paths.skill_dirs(skills_root)
                             if path.name == ref.name and (path / "SKILL.md").is_file()]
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
