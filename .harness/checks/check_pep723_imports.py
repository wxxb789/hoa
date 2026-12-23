"""Verify portable script metadata and declared third-party imports.

Statically parses each PEP 723 script's AST imports and `# /// script`
`dependencies` block (recursively following sibling local-module imports).
Curated skill Python entrypoints require the block; repository-only scripts
with a block opt into the same validation. Python strings cannot declare it.

Usage:
    uv run python .harness/checks/check_pep723_imports.py

Exit codes: 0 all scripts pass, 1 invalid metadata or undeclared imports.
"""

from __future__ import annotations

import ast
import io
import sys
import tokenize
import tomllib
from collections.abc import Iterator
from itertools import chain
from pathlib import Path, PurePosixPath

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
SCRIPT_ROOTS = {"skills", "scripts", "evals"}
TEST_FILES = ("test_*.py", "test-*.py")
SCRIPT_START = "# /// script"
BLOCK_END = "# ///"
OPEN_DELIMITERS = {tokenize.LPAR, tokenize.LSQB, tokenize.LBRACE}
CLOSE_DELIMITERS = {tokenize.RPAR, tokenize.RSQB, tokenize.RBRACE}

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


def _script_block(text: str, tree: ast.Module) -> str | None:
    result = None
    body: list[str] = []
    start = previous = end = None
    for token in chain(_top_level_comments(text, tree), (None,)):
        row = token.start[0] if token is not None else None
        comment = token.string if token is not None else ""
        # The lexer has already proved these are real comments. PEP 723 uses
        # adjacent comment tokens and a one-space payload prefix for framing.
        payload = comment[1:2] == " "
        if start is not None and (
            row != previous + 1 or not (payload or comment == "#")
        ):
            if end is None:
                raise ValueError(f"unclosed PEP 723 script block at line {start}")
            result = "".join(body[:end])
            body.clear()
            start = end = None
        if comment == SCRIPT_START:
            if start is not None or result is not None:
                raise ValueError(f"duplicate PEP 723 script block at line {row}")
            start = row
        elif start is not None:
            if comment == BLOCK_END:
                # A later closing delimiter can leave this line in a TOML string.
                end = len(body)
            body.append(f"{comment[2:] if payload else ''}\n")
        previous = row
    return result


def _declared_modules(block: str) -> set[str]:
    try:
        meta = tomllib.loads(block)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"invalid PEP 723 TOML: {error}") from error
    if "requires-python" in meta:
        specifier = meta["requires-python"]
        if not isinstance(specifier, str):
            raise ValueError("PEP 723 requires-python must be a string")
        try:
            SpecifierSet(specifier)
        except InvalidSpecifier as error:
            raise ValueError(
                f"invalid PEP 723 requires-python: {specifier!r}"
            ) from error
    if "tool" in meta and not isinstance(meta["tool"], dict):
        raise ValueError("PEP 723 tool must be a table")
    dependencies = meta.get("dependencies", [])
    if not isinstance(dependencies, list) or any(
        not isinstance(dep, str) for dep in dependencies
    ):
        raise ValueError("PEP 723 dependencies must be an array of requirement strings")
    modules: set[str] = set()
    for dep in dependencies:
        try:
            norm = canonicalize_name(Requirement(dep).name)
        except InvalidRequirement as error:
            raise ValueError(
                f"invalid PEP 723 dependency requirement: {dep!r}"
            ) from error
        modules.add(norm.replace("-", "_"))
        modules.update(DIST_TO_MODULES.get(norm, set()))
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
    checked = 0
    for rel in candidates:
        path = ctx.root.joinpath(*rel.parts)
        try:
            source = path.read_bytes()
            tree = ast.parse(source, filename=str(rel))
            # Python accepts a BOM as an encoding marker; uv does not treat a
            # PEP 723 opening delimiter preceded by that BOM as a header.
            block = _script_block(source.decode("utf-8"), tree)
            if block is None:
                if rel.parts[0] == "skills" and _main_guard(tree):
                    raise ValueError("missing required PEP 723 script block")
                continue
            declared = _declared_modules(block)
            needed = _third_party_imports(
                path, tree, root=ctx.root, eval_script=rel.parts[0] == "evals"
            )
        except (OSError, ValueError, SyntaxError, tokenize.TokenError) as error:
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
