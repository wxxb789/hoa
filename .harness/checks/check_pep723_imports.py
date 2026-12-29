"""Verify portable script metadata and declared third-party imports.

Python tokens locate the authored header. `script_metadata` reads the header
the way uv selects it (uv-scripts `ScriptTag::parse`, ported line for line), so a
header uv would not run is reported, and returns its dependency names. AST
import checking follows sibling local modules without importing or running them.

Usage:
    uv run python .harness/checks/check_pep723_imports.py

Exit codes: 0 all scripts pass, 1 invalid metadata or undeclared imports.
"""

from __future__ import annotations

import ast
import codecs
import io
import sys
import tokenize
import tomllib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
SCRIPT_ROOTS = {"skills", "scripts", "evals"}
TEST_FILES = ("test_*.py", "test-*.py")
SCRIPT_START = "# /// script"
OPEN_DELIMITERS = {tokenize.LPAR, tokenize.LSQB, tokenize.LBRACE}
CLOSE_DELIMITERS = {tokenize.RPAR, tokenize.RSQB, tokenize.RBRACE}
# Keys uv accepts under [tool.uv] in a script (uv-settings 0.0.110 `ToolUv`, `GlobalOptions`,
# `ResolverInstallerSchema`); uv rejects any other key, so the gate does too.
TYPE_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
)
TOOL_UV_KEYS = frozenset(
    """
    required-version tls offline no-cache cache-dir preview python-preference python-downloads
    concurrent-downloads concurrent-builds concurrent-installs http-proxy https-proxy no-proxy
    allow-insecure-host index proxy-index index-url extra-index-url no-index find-links
    index-strategy keyring-provider resolution prerelease prerelease-package fork-strategy
    dependency-metadata config-settings config-settings-package no-build-isolation
    require-build-hashes no-build-isolation-package extra-build-dependencies
    extra-build-variables exclude-newer exclude-newer-package link-mode compile-bytecode
    no-sources no-sources-package upgrade upgrade-package reinstall reinstall-package no-build
    no-build-package no-binary no-binary-package torch-backend override-dependencies
    exclude-dependencies constraint-dependencies build-constraint-dependencies sources
    """.split()
)

# Map normalized PyPI distribution names -> top-level import package names when they differ.
DIST_TO_MODULES: dict[str, set[str]] = {
    "pyyaml": {"yaml"},
    "markdown-it-py": {"markdown_it"},
    "pillow": {"PIL"},
    "beautifulsoup4": {"bs4"},
    "python-dateutil": {"dateutil"},
    "scikit-learn": {"sklearn"},
}

STDLIB = set(sys.stdlib_module_names) | {"__future__"}


def _floor(spec: str, where: str) -> tuple[int, ...] | None:
    """The lowest version a PEP 440 specifier set admits, from its `>=` / `==` / `~=` clauses."""
    floors = []
    for clause in spec.split(","):
        clause = clause.strip()
        for operator in (">=", "~=", "=="):
            if clause.startswith(operator):
                version = clause[len(operator) :].strip().removesuffix(".*")
                try:
                    floors.append(tuple(int(part) for part in version.split(".")))
                except ValueError:
                    raise ValueError(f"{where}: unparsable requires-python {spec!r}")
                break
    # Pad to three parts so 3.14 and 3.14.0 compare equal.
    return max(floor + (0,) * (3 - len(floor)) for floor in floors) if floors else None


def _project_floor(root: Path) -> tuple[int, ...] | None:
    """The `requires-python` floor in the repo's pyproject.toml, if it declares one."""
    try:
        with (root / "pyproject.toml").open("rb") as handle:
            project = tomllib.load(handle).get("project", {})
    except FileNotFoundError:
        return None
    spec = project.get("requires-python")
    return _floor(spec, "pyproject.toml") if isinstance(spec, str) else None


def _header_metadata(text: str, start: int) -> dict:
    """TOML inside the PEP 723 block that begins at byte offset ``start``.

    Per PEP 723, the block runs over consecutive comment lines and closes at the last
    ``# ///`` among them, so a ``# ///`` inside a TOML multiline string does not close it.
    """
    lines = text.encode("utf-8")[start:].decode("utf-8").splitlines()[1:]
    comments = []
    for line in lines:
        if not line.startswith("#"):
            break
        comments.append(line)
    closing = max(i for i, line in enumerate(comments) if line.rstrip() == "# ///")
    body = [
        line[2:] if line.startswith("# ") else line[1:] for line in comments[:closing]
    ]
    return tomllib.loads("\n".join(body))


def _floor_error(text: str, start: int, floor: tuple[int, ...]) -> str | None:
    spec = _header_metadata(text, start).get("requires-python")
    found = _floor(spec, "PEP 723 header") if isinstance(spec, str) else None
    if found is None or found < floor:
        shown = repr(spec) if isinstance(spec, str) else "no requires-python"
        wanted = ".".join(map(str, floor)).removesuffix(".0")
        return f"PEP 723 requires-python {shown} is below the project floor >={wanted}"
    return None


def _python_files(ctx: CheckContext) -> Iterator[PurePosixPath]:
    for filename in ctx.tracked_files():
        rel = PurePosixPath(filename)
        if rel.parts[0] not in SCRIPT_ROOTS or rel.suffix != ".py":
            continue
        if "tests" in rel.parts or any(rel.match(pattern) for pattern in TEST_FILES):
            continue
        if ctx.root.joinpath(*rel.parts).is_file():
            yield rel


def _main_guard(tree: ast.Module) -> bool:
    for statement in tree.body:
        if not isinstance(statement, ast.If):
            continue
        match statement.test:
            case ast.Compare(left=left, ops=[ast.Eq()], comparators=[right]):
                for name, value in ((left, right), (right, left)):
                    if (
                        isinstance(name, ast.Name)
                        and name.id == "__name__"
                        and isinstance(value, ast.Constant)
                        and value.value == "__main__"
                    ):
                        return True
    return False


def _top_level_comments(text: str, tree: ast.Module) -> Iterator[tokenize.TokenInfo]:
    spans = (
        (
            statement.decorator_list[0].lineno
            if isinstance(
                statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            )
            and statement.decorator_list
            else statement.lineno,
            statement.end_lineno,
        )
        for statement in tree.body
    )
    span = next(spans, None)
    depth = 0
    for token in tokenize.generate_tokens(io.StringIO(text, newline=None).readline):
        if token.type == tokenize.OP:
            depth += (token.exact_type in OPEN_DELIMITERS) - (
                token.exact_type in CLOSE_DELIMITERS
            )
        if depth or token.type != tokenize.COMMENT or token.start[1] != 0:
            continue
        row = token.start[0]
        while span is not None and span[1] < row:
            span = next(spans, None)
        if span is None or row < span[0]:
            yield token


def _authored_start(text: str, tree: ast.Module) -> int | None:
    row = None
    for token in _top_level_comments(text, tree):
        if token.string == SCRIPT_START:
            if row is not None:
                raise ValueError(
                    f"duplicate PEP 723 script block at line {token.start[0]}"
                )
            row = token.start[0]
    if row is None:
        return None
    # Token rows use universal line endings, but uv must receive the original bytes.
    stream = io.StringIO(text, newline="")
    for _ in range(row - 1):
        stream.readline()
    return len(text[: stream.tell()].encode("utf-8"))


def _rust_lines(text: str) -> list[str]:
    """Rust's `str::lines`: split after each LF and drop one CR right before it; other CRs stay."""
    lines = text.split("\n")
    last = lines.pop()
    return [line.removesuffix("\r") for line in lines] + ([last] if last else [])


def _block_end(lines: list[str], start: int) -> int | None:
    """Index after the last `# ///` of the comment block opened at `lines[start]`, if it closes."""
    body: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("#"):
            break
        rest = line[1:]
        if rest and not rest.startswith(" "):
            break
        body.append(rest[1:])
    for index in range(len(body) - 1, -1, -1):
        if body[index] == "///":
            return index
    return None


def _closed_script_block_after(lines: list[str]) -> bool:
    """uv's duplicate scan: a later typed block named `script` that closes.

    Each `# /// TYPE` line opens a block whose comment lines are consumed (so an opener inside
    another block's content is not a block); the block is closed by a `# ///` line that the comment
    run ends right after.
    """
    at = 0
    while at < len(lines):
        line = lines[at]
        at += 1
        kind = line.removeprefix("# /// ") if line.startswith("# /// ") else ""
        if not kind or not all(c in TYPE_CHARS for c in kind):
            continue
        closed = False
        while at < len(lines):
            line = lines[at]
            at += 1
            if not line.startswith("#") or not (line == "#" or line[1] == " "):
                break
            if line == "# ///":
                after = lines[at] if at < len(lines) else None
                if (
                    after is None
                    or not after.startswith("#")
                    or not (after == "#" or after[1] == " ")
                ):
                    closed = True
                    break
        if kind == "script" and closed:
            return True
    return False


class MetadataError(ValueError):
    """uv would refuse to run the script with this header."""


def script_metadata(source: bytes) -> list[str] | None:
    """Dependency names from the PEP 723 `script` block uv selects; None when uv selects none.

    A port of uv-scripts 0.0.110 `ScriptTag::parse` and `Pep723Metadata::from_str`: the first
    `# /// script` at a line start opens the block; it closes at the last `# ///` among the
    following comment lines; a second closed `script` block after it is an error; the body is TOML
    whose `dependencies` are PEP 508 requirements, `requires-python` a PEP 440 specifier set and
    `[tool.uv]` limited to uv's own keys.
    """
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.specifiers import InvalidSpecifier, SpecifierSet
    from packaging.utils import canonicalize_name

    index = source.find(SCRIPT_START.encode())
    if index < 0 or (index and source[index - 1] not in b"\r\n"):
        return None
    try:
        source[:index].decode("utf-8")
        text = source[index:].decode("utf-8")
    except UnicodeDecodeError as error:
        raise MetadataError(f"not UTF-8: {error}") from error
    lines = _rust_lines(text)
    if not lines or lines[0] != SCRIPT_START:
        return None
    body: list[str] = []
    for line in lines[1:]:
        if not line.startswith("#"):
            break
        rest = line[1:]
        if rest and not rest.startswith(" "):
            break
        body.append(rest[1:])
    closing = _block_end(lines, 0)
    if closing is None:
        trailing = any(line.startswith("///") for line in body)
        raise MetadataError(
            "the closing `# ///` has trailing content"
            if trailing
            else "unclosed `# /// script` block"
        )
    if _closed_script_block_after(lines[closing + 2 :]):
        raise MetadataError("the script contains multiple PEP 723 metadata blocks")
    try:
        data = tomllib.loads("\n".join(body[:closing]) + "\n")
    except tomllib.TOMLDecodeError as error:
        raise MetadataError(f"TOML: {error}") from error
    dependencies = data.get("dependencies", [])
    if not isinstance(dependencies, list) or not all(
        isinstance(d, str) for d in dependencies
    ):
        raise MetadataError("`dependencies` must be an array of strings")
    try:
        names = [Requirement(item).name for item in dependencies]
    except InvalidRequirement as error:
        raise MetadataError(f"dependencies: {error}") from error
    requires = data.get("requires-python")
    if requires is not None:
        if not isinstance(requires, str):
            raise MetadataError("`requires-python` must be a string")
        try:
            SpecifierSet(requires)
        except InvalidSpecifier as error:
            raise MetadataError(f"requires-python: {error}") from error
    tool = data.get("tool")
    if tool is not None:
        if not isinstance(tool, dict):
            raise MetadataError("`tool` must be a table")
        uv = tool.get("uv")
        if uv is not None:
            unknown = (
                sorted(set(uv) - TOOL_UV_KEYS)
                if isinstance(uv, dict)
                else ["(not a table)"]
            )
            if unknown:
                raise MetadataError(f"unknown field in [tool.uv]: {', '.join(unknown)}")
    return [canonicalize_name(name) for name in names]


def _selected(source: bytes, start: int | None) -> list[str] | None:
    """The dependency names uv reads, checked against the header Python tokens found at `start`."""
    names = script_metadata(source)
    if names is None:
        return None
    if start is None:
        raise MetadataError(
            "uv selected metadata outside a top-level Python comment block"
        )
    # uv reads the first opener in the file. Equal metadata would not prove equal selection, so the
    # bytes before the authored opener must hold no block at all.
    try:
        earlier = script_metadata(source[:start])
    except MetadataError:
        earlier = []
    if earlier is not None:
        raise MetadataError("uv selected a different PEP 723 opener than Python tokens")
    return names


def _declared_modules(names: list[str]) -> set[str]:
    modules: set[str] = set()
    for name in names:
        modules.add(name.replace("-", "_"))
        modules.update(DIST_TO_MODULES.get(name, set()))
    return modules


def _direct_imports(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".", 1)[0])
    return names


def _resolve_local_module(
    directory: Path, name: str, *, extra_dirs: tuple[Path, ...] = ()
) -> Path | None:
    # Check the script's directory, its immediate parent (e.g. scripts/adapters -> scripts/),
    # and any repo-local search roots (e.g. .harness/, .harness/lib/, .harness/checks/, src/ for evals/).
    for candidate_dir in (directory, directory.parent, *extra_dirs):
        py = candidate_dir / f"{name}.py"
        if py.is_file():
            return py
        pkg = candidate_dir / name / "__init__.py"
        if pkg.is_file():
            return pkg
    return None


def _is_local_namespace_pkg(name: str, extra_dirs: tuple[Path, ...]) -> bool:
    for candidate_dir in extra_dirs:
        sub = candidate_dir / name
        if sub.is_dir() and any(sub.glob("*.py")):
            return True
    return False


def _third_party_imports(
    path: Path, tree: ast.Module, *, root: Path, eval_script: bool
) -> set[str]:
    """Return all non-stdlib, non-local top-level imports reachable via sibling local modules."""
    extra_dirs: tuple[Path, ...] = ()
    if eval_script:
        extra_dirs = (
            root,
            root / ".harness",
            root / ".harness" / "lib",
            root / ".harness" / "checks",
            root / "src",
        )
    path = path.resolve()
    visited: set[Path] = set()
    queue = [path]
    third_party: set[str] = set()
    while queue:
        cur = queue.pop()
        if cur in visited:
            continue
        visited.add(cur)
        syntax = tree if cur == path else ast.parse(cur.read_bytes(), filename=str(cur))
        for mod in _direct_imports(syntax):
            if mod in STDLIB:
                continue
            local = _resolve_local_module(cur.parent, mod, extra_dirs=extra_dirs)
            if local is not None:
                queue.append(local.resolve())
            elif _is_local_namespace_pkg(mod, extra_dirs):
                continue
            else:
                third_party.add(mod)
    return third_party


def run(ctx: CheckContext) -> CheckResult:
    errors: list[str] = []
    try:
        candidates = list(_python_files(ctx))
    except (RuntimeError, OSError) as exc:
        return CheckResult("FAIL", f"check_pep723_imports: {exc}")
    try:
        floor = _project_floor(ctx.root)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        return CheckResult("FAIL", f"check_pep723_imports: pyproject.toml: {error}")
    checked = 0
    for rel in candidates:
        path = ctx.root.joinpath(*rel.parts)
        try:
            source = path.read_bytes()
            tree = ast.parse(source, filename=str(rel))
            text = source.decode("utf-8")
            encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
            bom = encoding == "utf-8-sig"
            # Python consumes the BOM before lexing. uv receives it unchanged.
            start = _authored_start(text[1:] if bom else text, tree)
            if bom and start is not None:
                start += len(codecs.BOM_UTF8)
            try:
                names = _selected(source, start)
            except MetadataError as error:
                raise ValueError(f"uv rejected PEP 723 metadata: {error}") from error
            if names is None:
                if start is not None:
                    raise ValueError("uv did not select the authored PEP 723 header")
                if rel.parts[0] == "skills" and _main_guard(tree):
                    raise ValueError("missing required PEP 723 script block")
                continue
            if floor is not None and start is not None:
                below = _floor_error(text, start, floor)
                if below:
                    raise ValueError(below)
            declared = _declared_modules(names)
            needed = _third_party_imports(
                path, tree, root=ctx.root, eval_script=rel.parts[0] == "evals"
            )
        except (
            OSError,
            ValueError,
            SyntaxError,
            tokenize.TokenError,
            tomllib.TOMLDecodeError,
        ) as error:
            checked += 1
            errors.append(f"{rel}: {error}")
            continue
        checked += 1
        missing = sorted(needed - declared)
        if missing:
            errors.append(
                f"{rel}: imports {', '.join(missing)} not declared in PEP 723 dependencies"
            )
    if errors:
        return CheckResult(
            "FAIL",
            f"check_pep723_imports: {len(errors)}/{checked} script(s) failed",
            tuple(errors),
        )
    return CheckResult("PASS", f"check_pep723_imports: {checked} script(s) OK")


def main() -> int:
    result = run(CheckContext(ROOT))
    for err in result.lines:
        print(err)
    print(result.detail, file=sys.stderr if result.status == "FAIL" else sys.stdout)
    return int(result.status == "FAIL")


if __name__ == "__main__":
    sys.exit(main())
