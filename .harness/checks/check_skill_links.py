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
    uv run python .harness/checks/check_skill_links.py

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

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import skill_paths

ROOT = HARNESS_DIR.parent
SKILLS = ROOT / "skills"

# `../` runs that start a path token (not `x/../`, not the tail of `...`), then a
# name segment and its trailing slash. The rest stops at Markdown/quote delimiters.
REFERENCE = re.compile(
    r"(?<![\w./-])((?:\.\./)+)([A-Za-z0-9][A-Za-z0-9._-]*)/([^\s)\]`'\"#]*)")
PLACEHOLDER = re.compile(r"[<>*]|\.\.\.")
TEST_FILE = re.compile(r"test[_-]")
# Verified against `uv run --help`: options that consume a following argument token.
# Note: `-s`/`--script`, `--gui-script`, `-m`/`--module` are boolean flags (take no option value).
UV_VALUE_OPTIONS = frozenset({
    "--extra", "--no-extra", "--group", "--no-group", "--only-group",
    "--no-editable-package", "--env-file",
    "-w", "--with", "--with-editable", "--with-requirements",
    "--package", "--python-platform",
    "--index", "--default-index", "-i", "--index-url", "--extra-index-url",
    "-f", "--find-links", "--index-strategy", "--keyring-provider",
    "-P", "--upgrade-package", "--upgrade-group", "--resolution",
    "--prerelease", "--prerelease-package", "--fork-strategy",
    "--exclude-newer", "--exclude-newer-package", "--no-sources-package",
    "--reinstall-package", "--link-mode",
    "-C", "--config-setting", "--config-settings-package",
    "--no-build-isolation-package", "--no-build-package", "--no-binary-package",
    "--cache-dir", "--refresh-package",
    "-p", "--python", "--python-preference",
    "--color", "--allow-insecure-host", "--directory", "--project", "--config-file",
})
UV_SHORT_VALUE_OPTIONS = frozenset({"w", "i", "f", "P", "C", "p"})
UV_SHORT_BOOL_OPTIONS = frozenset({"m", "s", "U", "n", "q", "v", "h"})
PYTHON_SHORT_VALUE_OPTIONS = frozenset({"X", "W"})
PYTHON_SHORT_STOP_OPTIONS = frozenset({"c", "m"})
PYTHON_LONG_VALUE_OPTIONS = frozenset({"--check-hash-based-pycs"})
PYTHON_NAMES = frozenset({"python", "python3", "python.exe", "python3.exe"})
POWERSHELL_DIALECTS = frozenset({"pwsh", "powershell", "ps1"})
CMD_DIALECTS = frozenset({"cmd", "bat", "batch", "dos"})
WINDOWS_DIALECTS = POWERSHELL_DIALECTS | CMD_DIALECTS | frozenset({"windows"})
POSIX_DIALECTS = frozenset({"sh", "bash", "zsh", "shell", "console", "fish"})
SHELL_CMD_PREFIXES = frozenset({"env", "sudo", "command", "exec", "nohup", "time", "timeout",
                                "if", "elif", "then", "else", "do", "while", "until", "!"})
WRAPPER_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "env": frozenset({
        "-u", "--unset", "-C", "--chdir", "-S", "--split-string",
    }),
    "sudo": frozenset({
        "-u", "--user", "-g", "--group", "-C", "--close-from", "-h", "--host",
        "-p", "--prompt", "-r", "--role", "-t", "--type", "-D", "--chdir",
        "-R", "--chroot", "-T", "--command-timeout", "-U", "--other-user",
    }),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
    "exec": frozenset({"-a"}),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
}
WRAPPER_SHORT_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "env": frozenset({"u", "C", "S"}),
    "sudo": frozenset({"u", "g", "C", "h", "p", "r", "t", "D", "R", "T", "U"}),
    "timeout": frozenset({"k", "s"}),
    "exec": frozenset({"a"}),
    "time": frozenset({"f", "o"}),
}
SHELL_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SHELL_SUBSHELL_START = re.compile(r"\$\(")
WINDOWS_PATH_BACKSLASH = re.compile(r"[A-Za-z0-9_.-]\\[A-Za-z0-9_.-]")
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


# Verified against pwsh Parser: argument mode ends tokens on whitespace/8 separators (`value+<#` stays literal);
# expression mode (`$n=1+<#...#>2`, `[string]$text=@"`, `(1+<#...#>2)`) also splits on `=`, `+`, `-`.
POWERSHELL_COMMENT_PREFIXES = frozenset(" \t\r\n,;|&(){}")
POWERSHELL_EXPR_OPERATORS = frozenset("=+-")
POWERSHELL_DQUOTES = frozenset('"\u201c\u201d\u201e')
POWERSHELL_SQUOTES = frozenset("'\u2018\u2019\u201a\u201b")
POWERSHELL_QUOTES = POWERSHELL_DQUOTES | POWERSHELL_SQUOTES
# No `^`: `.match(text, pos)` already anchors at `pos` (works after indentation or `;`).
POWERSHELL_EXPR_START_RE = re.compile(
    r"(?i:\$\{?|[0-9]|\[[A-Za-z_]|['\"\u2018\u2019\u201a\u201b\u201c\u201d\u201e]|\(|@\(|@\{|@['\"\u2018\u2019\u201a\u201b\u201c\u201d\u201e]"
    r"|-(?:not|bnot)(?=[\s($!+\-'\"\u2018\u2019\u201a\u201b\u201c\u201d\u201e@\[0-9]|<#)"
    r"|[!+-](?=[\s($!+\-'\"\u2018\u2019\u201a\u201b\u201c\u201d\u201e@\[0-9]|<#))"
)


def _scan_ps_braced_var_end(text: str, start: int) -> int:
    """Given `text[start:start+2] == '${'`, return index after closing `}` (handling `` `} ``)."""
    n, i = len(text), start + 2
    while i < n:
        if text[i] == "`" and i + 1 < n:
            i += 2
        elif text[i] == "}":
            return i + 1
        else:
            i += 1
    return n


def _scan_ps_quoted_end(text: str, start: int, *, double: bool) -> int:
    """Given `text[start]` in PowerShell quotes, return index after matching closing quote."""
    n, i = len(text), start + 1
    closers = POWERSHELL_DQUOTES if double else POWERSHELL_SQUOTES
    while i < n:
        ch = text[i]
        if double and ch == "`" and i + 1 < n:
            i += 2
        elif double and ch == "$" and i + 1 < n and text[i + 1] == "{":
            i = _scan_ps_braced_var_end(text, i)
        elif ch in closers:
            if i + 1 < n and text[i + 1] in closers:
                i += 2
            else:
                return i + 1
        else:
            i += 1
    return n


def _escape_ps_braced_var(text: str, start: int, *, in_dquote: bool) -> tuple[str, int]:
    """Return shlex-safe PowerShell `${...}` text and its end index."""
    n = len(text)
    end = _scan_ps_braced_var_end(text, start)
    closed = end <= n and end > start + 2 and text[end - 1] == "}"
    inner = text[start + 2 : end - 1] if closed else text[start + 2 : end]
    esc_chars = '"' if in_dquote else ' \t|;&()"\''
    out: list[str] = []
    k = 0
    while k < len(inner):
        ic = inner[k]
        if ic == "`" and k + 1 < len(inner):
            out.append("`" + inner[k : k + 2] if inner[k + 1] == "}" else inner[k : k + 2])
            k += 2
            continue
        out.append("`" + ic if ic in esc_chars else ic)
        k += 1
    return "${" + "".join(out) + ("}" if closed else ""), end


def _is_ps_expr_start(text: str, pos: int) -> bool:
    """True when a PowerShell statement/subexpression/RHS at `pos` starts in expression mode."""
    n = len(text)
    while pos < n:
        while pos < n and text[pos] in " \t":
            pos += 1
        if text.startswith("<#", pos):
            close = text.find("#>", pos + 2)
            if close == -1:
                return False
            pos = close + 2
            continue
        break
    return bool(POWERSHELL_EXPR_START_RE.match(text, pos))


def _update_ps_expr_mode(text: str, ch: str, next_pos: int, in_expr: bool, stack: list[bool]) -> bool:
    if ch == "(":
        stack.append(in_expr)
        # `(` may start either expression `(1+<#...#>2)` or command `(Write-Output value+#note)`.
        return _is_ps_expr_start(text, next_pos)
    if ch == ")":
        return stack.pop() if stack else in_expr
    return _is_ps_expr_start(text, next_pos) if ch in "\r\n;|&{}" else in_expr


def _strip_powershell_block_comments(content: str) -> str:
    """Normalize PowerShell comments, here-strings, multiline strings, and `${...}` while preserving `\\n`."""
    if "<#" not in content and "#" not in content and not any(q in content for q in POWERSHELL_QUOTES):
        return content
    n, i = len(content), 0
    here_closers: frozenset[str] | None = None
    in_line_comment = False
    at_tok_start = can_open_herestring = at_line_start = True
    in_expr_mode = _is_ps_expr_start(content, 0)
    expr_paren_stack: list[bool] = []
    out: list[str] = []

    while i < n:
        ch = content[i]
        if here_closers is not None:
            if at_line_start and i + 1 < n and ch in here_closers and content[i + 1] == "@":
                # Column-0 quote-family + `@` closes here-string (even followed by `#`, `;`, `|`, etc.).
                out.append("  ")
                i += 2
                here_closers = None
                at_line_start = False
                at_tok_start = can_open_herestring = True
                continue
            out.append("\n" if ch == "\n" else " ")
            at_line_start = ch == "\n"
            i += 1
            continue
        if in_line_comment:
            if ch == "\n":
                out.append("\n")
                in_line_comment = False
                at_tok_start = can_open_herestring = at_line_start = True
                in_expr_mode = _is_ps_expr_start(content, i + 1)
            else:
                out.append(" ")
                at_line_start = False
            i += 1
            continue
        if ch == "$" and i + 1 < n and content[i + 1] == "{":
            end = _scan_ps_braced_var_end(content, i)
            seg = content[i:end]
            out.append(seg)
            at_line_start = seg.endswith("\n")
            i = end
            at_tok_start = can_open_herestring = False
            continue
        if can_open_herestring and ch == "@" and i + 1 < n and content[i + 1] in POWERSHELL_QUOTES:
            hq_closers = POWERSHELL_DQUOTES if content[i + 1] in POWERSHELL_DQUOTES else POWERSHELL_SQUOTES
            j = i + 2
            while j < n and content[j] in " \t":
                j += 1
            if j < n and content[j] in ("\r", "\n"):
                nl_end = j + 2 if (content[j] == "\r" and j + 1 < n and content[j + 1] == "\n") else j + 1
                out.append("''")
                out.extend("\n" if content[k] == "\n" else " " for k in range(i + 2, nl_end))
                i, here_closers = nl_end, hq_closers
                at_line_start = True
                at_tok_start = can_open_herestring = False
                continue
        if ch in POWERSHELL_QUOTES:
            end = _scan_ps_quoted_end(content, i, double=(ch in POWERSHELL_DQUOTES))
            seg = content[i:end]
            if "\n" in seg:
                out.append("''")
                out.extend("\n" if content[k] == "\n" else " " for k in range(i + 1, end))
            else:
                out.append(seg)
            at_line_start = seg.endswith("\n")
            i = end
            # Verified against pwsh: a standalone quoted literal (or expression-mode string like `!"str"<#...#>`)
            # ends the token so an adjacent `<# ... #>` starts a block comment.
            at_tok_start = at_tok_start or in_expr_mode
            can_open_herestring = False
            continue
        if at_tok_start and content.startswith("<#", i):
            close = content.find("#>", i + 2)
            end = (close + 2) if close != -1 else n
            out.extend("\n" if content[k] == "\n" else " " for k in range(i, end))
            i = end
            at_tok_start = can_open_herestring = True
            at_line_start = False
            continue
        if at_tok_start and ch == "#":
            in_line_comment = True
            out.append(" ")
            at_line_start = can_open_herestring = False
            i += 1
            continue
        if ch in POWERSHELL_COMMENT_PREFIXES:
            out.append(ch)
            at_line_start = ch == "\n"
            i += 1
            at_tok_start = can_open_herestring = True
            in_expr_mode = _update_ps_expr_mode(content, ch, i, in_expr_mode, expr_paren_stack)
            continue
        if in_expr_mode and ch in POWERSHELL_EXPR_OPERATORS:
            out.append(ch)
            at_line_start = False
            i += 1
            at_tok_start = can_open_herestring = True
            if ch == "=":
                # Assignment RHS may be a command (`$r = Write-Output value+#note`) or expression (`$r = 1+#...`).
                in_expr_mode = _is_ps_expr_start(content, i)
            continue
        if ch == "`" and i + 1 < n:
            out.append(content[i : i + 2])
            at_line_start = content[i + 1] == "\n"
            i += 2
            at_tok_start = can_open_herestring = False
            continue
        out.append(ch)
        at_line_start = at_tok_start = can_open_herestring = False
        i += 1

    return "".join(out)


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
                _strip_powershell_block_comments(token.content)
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


def _uv_run_target_tokens(tokens: list[str]) -> tuple[str | None, list[str]]:
    """Return (target, options) from argv tokens after `uv run`."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            next_tok = tokens[index + 1] if index + 1 < len(tokens) else None
            return next_tok, tokens[:index]
        if token == "-" or not token.startswith("-"):
            return token, tokens[:index]
        if "=" in token:
            index += 1
            continue
        if token in UV_VALUE_OPTIONS:
            index += 2
            continue
        if token.startswith("-") and not token.startswith("--") and len(token) > 2:
            # Combined short flags (e.g. `-sp 3.13` or `-wpyyaml`): check if a value short flag
            # sits at the end (consumes next token) vs has an attached value.
            flags = token[1:]
            takes_next = False
            for pos, ch in enumerate(flags):
                if ch in UV_SHORT_VALUE_OPTIONS:
                    takes_next = (pos == len(flags) - 1)
                    break
                if ch not in UV_SHORT_BOOL_OPTIONS:
                    break
            index += 2 if takes_next else 1
            continue
        index += 1
    return None, tokens


def _python_target_tokens(tokens: list[str]) -> str | None:
    """Return the script target passed to python/python3, handling combined flags like `-uX utf8`."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            return tokens[index + 1] if index + 1 < len(tokens) else None
        if token == "-" or not token.startswith("-"):
            return None if token == "-" else token
        if token.startswith("--"):
            if token in PYTHON_LONG_VALUE_OPTIONS:
                index += 2
            else:
                index += 1
            continue
        # Short option or combined short option cluster (e.g. `-uB`, `-uX utf8`, `-uXutf8`, `-uc`).
        flags = token[1:]
        takes_next = False
        for pos, ch in enumerate(flags):
            if ch in PYTHON_SHORT_STOP_OPTIONS:
                return None
            if ch in PYTHON_SHORT_VALUE_OPTIONS:
                takes_next = (pos == len(flags) - 1)
                break
        index += 2 if takes_next else 1
    return None


def _shell_mode(code: str, dialect: str) -> str:
    """Return shell lexer mode: 'powershell', 'cmd', 'windows', or 'posix'."""
    for names, mode in (
        (POWERSHELL_DIALECTS, "powershell"), (CMD_DIALECTS, "cmd"),
        (WINDOWS_DIALECTS, "windows"), (POSIX_DIALECTS, "posix"),
    ):
        if dialect in names:
            return mode
    return "windows" if WINDOWS_PATH_BACKSLASH.search(code) else "posix"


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


def _strip_shell_comment(code: str, mode: str) -> str:
    """Strip unquoted shell comments prior to shlex lexing (POSIX `#`, PowerShell `#`/`<#`, CMD `REM`/`::`)."""
    n, i = len(code), 0
    quote: str | None = None
    esc_char = "`" if mode == "powershell" else ("^" if mode == "cmd" else ("\\" if mode == "posix" else ""))
    quote_chars = ('"',) if mode == "cmd" else (POWERSHELL_QUOTES if mode == "powershell" else ('"', "'"))
    sep_chars = "|&()" if mode == "cmd" else ("|;&(){}" if mode == "powershell" else "|;&()")
    at_cmd_start = at_tok_start = True
    quote_started_at_tok = False
    in_expr_mode = (mode == "powershell") and _is_ps_expr_start(code, 0)
    expr_paren_stack: list[bool] = []
    out: list[str] = []

    while i < n:
        ch = code[i]
        if quote is not None:
            if esc_char and ch == esc_char and quote == '"' and mode in ("posix", "powershell") and i + 1 < n:
                out.append(code[i : i + 2])
                i += 2
                continue
            # Inside PowerShell double-quoted strings, `${...}` may contain literal `"` or `` `} ``:
            # escape inner `"` and double backtick before `}` so shlex preserves the whole token.
            if mode == "powershell" and quote == '"' and ch == "$" and i + 1 < n and code[i + 1] == "{":
                escaped, i = _escape_ps_braced_var(code, i, in_dquote=True)
                out.append(escaped)
                continue
            q_closers = (POWERSHELL_DQUOTES if quote == '"' else POWERSHELL_SQUOTES) if mode == "powershell" else (quote,)
            if ch in q_closers:
                if mode == "powershell" and i + 1 < n and code[i + 1] in q_closers:
                    # Verified against pwsh: doubled quotes (`''`/`‘’`/`""`/`“”`) emit the second
                    # code point verbatim (e.g. U+2019 stays U+2019, ASCII `'`/`"` stays ASCII).
                    lit = code[i + 1]
                    if quote == '"':
                        out.append('`"' if lit == '"' else lit)
                    else:
                        out.append("'\"'\"'" if lit == "'" else lit)
                    i += 2
                    at_tok_start = at_cmd_start = False
                    continue
                out.append(quote)
                quote = None
                at_tok_start = (mode == "powershell") and (quote_started_at_tok or in_expr_mode)
            else:
                out.append(ch)
                at_tok_start = False
            i += 1
            at_cmd_start = False
            continue

        # PowerShell `<# ... #>` block comment (unquoted).
        if mode == "powershell" and at_tok_start and code.startswith("<#", i):
            close = code.find("#>", i + 2)
            if close == -1:
                break
            out.append(" ")
            i = close + 2
            at_tok_start = True
            continue

        # Keep PowerShell `${...}` variable expressions (including spaces, `;`, `,`, `<#`, `#`)
        # intact as part of the current token by backtick-escaping shlex delimiters inside `${...}`.
        if mode == "powershell" and ch == "$" and i + 1 < n and code[i + 1] == "{":
            escaped, i = _escape_ps_braced_var(code, i, in_dquote=False)
            out.append(escaped)
            at_tok_start = at_cmd_start = False
            continue

        if ch in " \t":
            out.append(ch)
            i += 1
            at_tok_start = True
            continue
        if ch in sep_chars:
            # Convert standalone PowerShell `{` / `}` command-group braces to `;` so shlex splits
            # them cleanly while keeping `${...}` intact with `punctuation_chars="|;&()"`.
            out.append(" ; " if (mode == "powershell" and ch in "{}") else ch)
            i += 1
            at_tok_start = True
            at_cmd_start = True
            if mode == "powershell":
                in_expr_mode = _update_ps_expr_mode(code, ch, i, in_expr_mode, expr_paren_stack)
            continue
        if mode == "powershell" and (
            ch in POWERSHELL_COMMENT_PREFIXES or (in_expr_mode and ch in POWERSHELL_EXPR_OPERATORS)
        ):
            out.append(ch)
            i += 1
            at_tok_start = True
            at_cmd_start = False
            if ch == "=" and in_expr_mode:
                in_expr_mode = _is_ps_expr_start(code, i)
            continue

        if mode != "cmd":
            if at_tok_start and ch == "#":
                break
        elif at_cmd_start:
            rest = code[i:]
            if rest.startswith("::"):
                break
            low = rest.casefold()
            # Verified against native cmd.exe /d /c: REM/@REM comments out the rest of the line
            # when followed by EOL or whitespace / `&|(;,=<>` (NOT `)`, `"`, `.`, `/`, which execute `&`).
            if low.startswith("@rem") and (len(rest) == 4 or rest[4] in " \t&|(;,=<>"):
                break
            if low.startswith("rem") and (len(rest) == 3 or rest[3] in " \t&|(;,=<>"):
                break

        if esc_char and ch == esc_char and i + 1 < n:
            out.append(code[i : i + 2])
            i += 2
            at_tok_start = at_cmd_start = False
            continue
        if ch in quote_chars:
            quote_started_at_tok = at_tok_start
            quote = ('"' if ch in POWERSHELL_DQUOTES else "'") if mode == "powershell" else ch
            out.append(quote)
            i += 1
            at_tok_start = at_cmd_start = False
            continue

        out.append(ch)
        i += 1
        at_tok_start = at_cmd_start = False

    return "".join(out)


def _iter_shell_segments(code: str, *, dialect: str = "") -> list[list[str]]:
    """Split a shell snippet into simple-command token lists using shlex per fence dialect."""
    mode = _shell_mode(code, dialect)
    cleaned = _strip_shell_comment(code, mode)
    if not cleaned.strip():
        return []
    punct = "|&()" if mode == "cmd" else "|;&()"
    lex = shlex.shlex(cleaned, posix=True, punctuation_chars=punct)
    lex.whitespace_split = True
    lex.commenters = ""
    if mode == "powershell":
        lex.escape, lex.escapedquotes = "`", '"'
    elif mode == "cmd":
        lex.escape, lex.escapedquotes, lex.quotes = "^", "", '"'
    elif mode == "windows":
        lex.escape = ""

    segments: list[list[str]] = []
    current: list[str] = []
    nested: list[str] = []
    try:
        while True:
            start_pos = lex.instream.tell() - len(lex._pushback_chars)
            tok = lex.get_token()
            if tok is lex.eof:
                break
            end_pos = lex.instream.tell() - len(lex._pushback_chars)
            raw_slice = cleaned[start_pos:end_pos].strip()
            # An unquoted shell separator token contains only separator chars AND matches its
            # raw source slice verbatim (so `"&&"`, `\;`, `` `; ``, or `^&^&` stays a literal
            # argument, while `);` or `&&` splits commands).
            is_unquoted_sep = bool(tok) and all(ch in punct for ch in tok) and raw_slice == tok
            if is_unquoted_sep:
                if current:
                    segments.append(current)
                    current = []
            else:
                current.append(tok)
                if mode != "cmd" and "$(" in tok:
                    nested.extend(_extract_subshells(tok))
    except ValueError:
        return []
    if current:
        segments.append(current)
    for sub in nested:
        segments.extend(_iter_shell_segments(sub, dialect=dialect))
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
            wrapper = tok
            i += 1
            val_opts = WRAPPER_VALUE_OPTIONS.get(wrapper, frozenset())
            short_val_opts = WRAPPER_SHORT_VALUE_OPTIONS.get(wrapper, frozenset())
            while i < n:
                cur = segment[i]
                if cur == "--":
                    i += 1
                    break
                if wrapper in ("env", "sudo") and SHELL_ASSIGN.match(cur):
                    i += 1
                    continue
                if cur.startswith("-") and cur != "-":
                    if "=" in cur:
                        i += 1
                        continue
                    if cur in val_opts:
                        i += 2
                        continue
                    if not cur.startswith("--") and len(cur) > 2 and short_val_opts:
                        # Clustered short flags like `env -iu FOO` or `sudo -Eu nobody`.
                        flags = cur[1:]
                        takes_next = False
                        for pos, ch in enumerate(flags):
                            if ch in short_val_opts:
                                takes_next = pos == len(flags) - 1
                                break
                        i += 2 if takes_next else 1
                        continue
                    i += 1
                    continue
                break
            if wrapper == "timeout" and i < n and re.match(r"^\d+(?:\.\d+)?[smhd]?$", segment[i]):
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
        for number, code, dialect in _code_spans_with_dialect(path):
            where = f"{where_file}:{number}"
            for raw_segment in _iter_shell_segments(code, dialect=dialect):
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
