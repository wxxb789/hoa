"""Verify that every PEP 723 non-test script declares all third-party imports it uses.

Statically parses each PEP 723 script's AST imports and `# /// script`
`dependencies` block (recursively following sibling local-module imports in the
same script directory), ensuring no third-party module is imported without
being declared in `# /// script`. Runs in milliseconds with zero subprocesses.

Usage:
    uv run python .harness/checks/check_pep723_imports.py

Exit codes: 0 all scripts pass, 1 at least one script has undeclared imports.
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.proc import NO_WINDOW  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
TEST_PREFIXES = ("test_", "test-")

PEP723_BLOCK_RE = re.compile(
    r"(?m)^# /// script\s*\r?\n((?:#(?: .*)?\r?\n)+?)# ///\s*$"
)
DIST_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+")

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

# Runtime-injected host packages loaded via sys.path at runtime (e.g. Hermes install tree).
HOST_RUNTIME_MODULES: dict[str, set[str]] = {
    "hermes-skills/": {"hermes_cli"},
}


def discover_scripts(
    root: Path, *, tracked_files: tuple[str, ...] | None = None
) -> list[Path]:
    roots = ["skills"]
    if (root / "scripts").is_dir():
        roots.append("scripts")
    if (root / "hermes-skills").is_dir():
        roots.append("hermes-skills")
    if (root / "evals").is_dir():
        roots.append("evals")
    prefixes = tuple(f"{r}/" for r in roots)
    if tracked_files is None:
        out = subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "-z", *roots],
            creationflags=NO_WINDOW,
        )
        rels = [raw.decode("utf-8", "surrogateescape") for raw in out.split(b"\0") if raw]
    else:
        rels = [rel for rel in tracked_files if rel.startswith(prefixes)]
    found: list[Path] = []
    for rel in rels:
        if not rel.endswith(".py"):
            continue
        p = root / rel
        if not p.is_file():
            continue
        parts = Path(rel).parts
        if "tests" in parts or p.name.startswith(TEST_PREFIXES):
            continue
        head = p.read_text(encoding="utf-8", errors="replace")[:600]
        if "# /// script" in head:
            found.append(p)
    return sorted(found)


def parse_declared_modules(text: str) -> set[str]:
    match = PEP723_BLOCK_RE.search(text)
    if not match:
        return set()
    body = "\n".join(
        line[2:] if line.startswith("# ") else line[1:]
        for line in match.group(1).splitlines()
    )
    meta = tomllib.loads(body)
    modules: set[str] = set()
    for dep in meta.get("dependencies") or []:
        m = DIST_NAME_RE.match(str(dep).strip())
        if not m:
            continue
        norm = m.group(0).lower().replace("_", "-")
        modules.add(norm.replace("-", "_"))
        modules.update(DIST_TO_MODULES.get(norm, set()))
    return modules


def _direct_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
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


def collect_third_party_imports(path: Path, *, root: Path | None = None) -> set[str]:
    """Return all non-stdlib, non-local top-level imports reachable via sibling local modules."""
    extra_dirs: tuple[Path, ...] = ()
    if root is not None:
        try:
            rel = path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel = ""
        if rel.startswith("evals/"):
            extra_dirs = (
                root,
                root / ".harness",
                root / ".harness" / "lib",
                root / ".harness" / "checks",
                root / "src",
            )
    visited: set[Path] = set()
    queue = [path.resolve()]
    third_party: set[str] = set()
    while queue:
        cur = queue.pop()
        if cur in visited:
            continue
        visited.add(cur)
        for mod in _direct_imports(cur):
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


def check_repo(
    root: Path, *, scripts: list[Path] | None = None
) -> list[str]:
    errors: list[str] = []
    for path in (discover_scripts(root) if scripts is None else scripts):
        text = path.read_text(encoding="utf-8")
        declared = parse_declared_modules(text)
        needed = collect_third_party_imports(path, root=root)
        rel = path.relative_to(root).as_posix()
        host_ok = {
            mod
            for prefix, mods in HOST_RUNTIME_MODULES.items()
            if rel.startswith(prefix)
            for mod in mods
        }
        missing = sorted(needed - declared - host_ok)
        if missing:
            errors.append(
                f"{rel}: imports {', '.join(missing)} not declared in PEP 723 dependencies"
            )
    return errors


def run(ctx: CheckContext) -> CheckResult:
    try:
        scripts = discover_scripts(ctx.root, tracked_files=ctx.tracked_files())
    except (RuntimeError, OSError) as exc:
        return CheckResult("FAIL", f"check_pep723_imports: {exc}")
    errors = check_repo(ctx.root, scripts=scripts)
    if errors:
        return CheckResult(
            "FAIL",
            f"check_pep723_imports: {len(errors)}/{len(scripts)} script(s) failed",
            tuple(errors),
        )
    return CheckResult("PASS", f"check_pep723_imports: {len(scripts)} script(s) OK")


def main() -> int:
    scripts = discover_scripts(ROOT)
    errors = check_repo(ROOT)
    for err in errors:
        print(err)
    if errors:
        print(f"check_pep723_imports: {len(errors)}/{len(scripts)} script(s) failed", file=sys.stderr)
        return 1
    print(f"check_pep723_imports: {len(scripts)} script(s) OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
