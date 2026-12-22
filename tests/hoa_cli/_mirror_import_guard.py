"""Static import and call checks for the mirror overhead test."""

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path


def _import_names(node: ast.Import | ast.ImportFrom, package: str) -> Iterator[str]:
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    else:
        base = resolve_name("." * node.level + (node.module or ""), package)
        yield base
        # A from-import may name a submodule rather than a symbol.
        yield from (f"{base}.{alias.name}" for alias in node.names if alias.name != "*")


def _local_sources(root: Path, name: str) -> Iterator[Path]:
    top, _, local = name.partition(".")
    if top != "hoa_cli" or local.partition(".")[0] not in {"mirror", "history"}:
        return
    path = root.joinpath(*local.split("."))
    init = path / "__init__.py"
    if init.is_file():
        yield init
    elif (module := path.with_suffix(".py")).is_file():
        yield module
    for parent in path.parents:
        if parent == root:
            break
        if (init := parent / "__init__.py").is_file():
            yield init


def assert_mirror_import_surface(root: Path) -> None:
    usage = sorted((root / "history").glob("usage*.py"))
    missing = {
        "usage.py",
        "usage_codex.py",
        "usage_codex_reconcile.py",
        "usage_common.py",
        "usage_gdd.py",
        "usage_hosts.py",
    } - {path.name for path in usage}
    assert not missing, f"Missing usage modules: {', '.join(sorted(missing))}"

    pending = [*sorted((root / "mirror").glob("*.py")), *usage]
    seen: set[Path] = set()
    forbidden_modules = {
        "socket",
        "ssl",
        "urllib",
        "http",
        "requests",
        "httpx",
        "subprocess",
        "threading",
        "multiprocessing",
        "concurrent",
        "asyncio",
        "webbrowser",
    }
    forbidden_calls = {"Popen", "urlopen", "create_connection", "Thread", "system"}
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        relative = path.relative_to(root)
        package = ".".join(("hoa_cli", *relative.parts[:-1]))
        # The sole subprocess is a local Git worktree lookup in mirror/paths.py.
        is_git_lookup = relative.as_posix() == "mirror/paths.py"
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        permitted_git_import = (
                            is_git_lookup
                            and alias.name == "subprocess"
                            and alias.asname is None
                        )
                        assert permitted_git_import or top not in forbidden_modules, (
                            f"{relative} imports {alias.name}"
                        )
                elif node.module:
                    top = node.module.split(".")[0]
                    assert top not in forbidden_modules, (
                        f"{relative} imports from {node.module}"
                    )
                for name in _import_names(node, package):
                    pending.extend(_local_sources(root, name))
            elif isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "subprocess"
                ):
                    assert is_git_lookup and func.attr == "run"
                    argv = node.args[0]
                    assert isinstance(argv, ast.List)
                    assert [
                        item.value if isinstance(item, ast.Constant) else None
                        for item in argv.elts
                    ] == ["git", "-C", None, "rev-parse", "--show-toplevel"]
                    assert all(keyword.arg != "shell" for keyword in node.keywords)
                name = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else getattr(func, "id", "")
                )
                assert name not in forbidden_calls, f"{relative} calls {name}"
