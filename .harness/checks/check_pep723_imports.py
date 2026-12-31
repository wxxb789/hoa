"""Verify portable script metadata and declared third-party imports.

Python tokens locate the authored header; uv's native parser validates which
header the launcher selects and returns its dependency names. AST import
checking follows sibling local modules without importing or running them.

Usage:
    uv run python .harness/checks/check_pep723_imports.py

Exit codes: 0 all scripts pass, 1 invalid metadata or undeclared imports.
"""

from __future__ import annotations

import ast
import codecs
import importlib.util
import io
import json
import os
import subprocess
import sys
import tokenize
import tomllib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.proc import NO_WINDOW  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
SCRIPT_ROOTS = {"skills", "scripts", "evals"}
TEST_FILES = ("test_*.py", "test-*.py")
SCRIPT_START = "# /// script"
OPEN_DELIMITERS = {tokenize.LPAR, tokenize.LSQB, tokenize.LBRACE}
CLOSE_DELIMITERS = {tokenize.RPAR, tokenize.RSQB, tokenize.RBRACE}
NATIVE_DIR = HARNESS_DIR / "pep723-native"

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


def _native_binary() -> Path:
    try:
        outcome = subprocess.run(
            ["cargo", "metadata", "--format-version", "1", "--no-deps", "--frozen"],
            cwd=NATIVE_DIR,
            env={**os.environ, "RUSTUP_AUTO_INSTALL": "0"},
            capture_output=True,
            creationflags=NO_WINDOW,
            timeout=30,
        )
    except FileNotFoundError as error:
        raise ValueError(
            f"cargo is required to locate the native parser in {NATIVE_DIR}"
        ) from error
    if outcome.returncode:
        detail = outcome.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(
            f"cargo metadata for {NATIVE_DIR} exited {outcome.returncode}: {detail}"
        )
    metadata = json.loads(outcome.stdout)
    target = metadata.get("target_directory") if isinstance(metadata, dict) else None
    if not isinstance(target, str) or not Path(target).is_absolute():
        raise ValueError(
            f"cargo metadata for {NATIVE_DIR} returned no absolute target_directory"
        )
    name = "hoa-pep723-native.exe" if sys.platform == "win32" else "hoa-pep723-native"
    binary = Path(target) / "debug" / name
    if not binary.is_file():
        raise ValueError(
            f"missing native parser {binary}; run cargo build --frozen in {NATIVE_DIR}"
        )
    return binary


def _native_metadata(requests: list[tuple[int | None, str]]) -> list[object]:
    binary = _native_binary()
    outcome = subprocess.run(
        [binary],
        cwd=NATIVE_DIR,
        input=json.dumps(requests, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        creationflags=NO_WINDOW,
        timeout=30,
    )
    if outcome.returncode:
        detail = outcome.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(
            f"native PEP 723 parser {binary} exited {outcome.returncode}: {detail}"
        )
    response = json.loads(outcome.stdout)
    if (
        not isinstance(response, list)
        or len(response) != 2
        or response[0] != "hoa-pep723-native:v2"
    ):
        raise ValueError(
            f"incompatible native parser {binary}; run cargo build --frozen in {NATIVE_DIR}"
        )
    results = response[1]
    if not isinstance(results, list) or len(results) != len(requests):
        raise ValueError("native PEP 723 parser returned the wrong number of results")
    return results


def _declared_modules(names: object) -> set[str]:
    if isinstance(names, dict) and isinstance(names.get("error"), str):
        raise ValueError(f"uv rejected PEP 723 metadata: {names['error']}")
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("native PEP 723 parser returned invalid dependency names")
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
    if not any(any((base / name).glob("*.py")) for base in extra_dirs):
        return False
    # Python imports a directory without `__init__.py` only when no installed module has its name:
    # `.harness/pytest/` does not stand in for pytest.
    spec = importlib.util.find_spec(name)
    return spec is None or spec.origin in (None, "namespace")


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
    requests: list[tuple[int | None, str]] = []
    parsed: list[tuple[PurePosixPath, ast.Module]] = []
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
            requests.append((start, text))
            parsed.append((rel, tree))
        except (OSError, ValueError, SyntaxError, tokenize.TokenError) as error:
            errors.append(f"{rel}: {error}")

    try:
        results = _native_metadata(requests) if requests else []
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return CheckResult(
            "FAIL", f"check_pep723_imports: {error}", tuple(errors), setup_error=True
        )

    try:
        floor = _project_floor(ctx.root)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        return CheckResult("FAIL", f"check_pep723_imports: pyproject.toml: {error}")
    checked = len(errors)
    for (rel, tree), (start, text), names in zip(
        parsed, requests, results, strict=True
    ):
        path = ctx.root.joinpath(*rel.parts)
        try:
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
        except (OSError, ValueError, SyntaxError, tomllib.TOMLDecodeError) as error:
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
