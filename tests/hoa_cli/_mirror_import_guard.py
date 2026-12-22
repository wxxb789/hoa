"""Static import and call checks for the mirror overhead test."""

import ast
from collections import defaultdict
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path


_FORBIDDEN_MODULES = {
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
_FORBIDDEN_CALLS = {"Popen", "urlopen", "create_connection", "Thread", "system"}
_FORBIDDEN_MEMBERS = _FORBIDDEN_MODULES | _FORBIDDEN_CALLS


def _expression_names(node: ast.expr, aliases: dict[str, set[str]]) -> Iterator[str]:
    if isinstance(node, ast.Name):
        yield node.id
        yield from aliases.get(node.id, ())
    elif isinstance(node, ast.Attribute):
        yield node.attr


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


def _assert_source_import_surface(relative: Path, source: str | bytes) -> list[str]:
    package = ".".join(("hoa_cli", *relative.parts[:-1]))
    # The sole subprocess is a local Git worktree lookup in mirror/paths.py.
    is_git_lookup = relative.as_posix() == "mirror/paths.py"
    imports: list[str] = []
    # Keep all targets when scopes reuse an alias; the scan is intentionally static.
    aliases: dict[str, set[str]] = defaultdict(set)
    tree = ast.parse(source, filename=str(relative))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                permitted_git_import = (
                    is_git_lookup and alias.name == "subprocess" and alias.asname is None
                )
                assert permitted_git_import or top not in _FORBIDDEN_MODULES, (
                    f"{relative} imports {alias.name}"
                )
                imports.append(alias.name)
                if alias.asname:
                    aliases[alias.asname].add(alias.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert module.split(".", 1)[0] not in _FORBIDDEN_MODULES, (
                f"{relative} imports from {module}"
            )
            base = resolve_name("." * node.level + module, package)
            imports.append(base)
            for alias in node.names:
                assert alias.name != "*" and alias.name not in _FORBIDDEN_MEMBERS, (
                    f"{relative} imports {alias.name} from {base}"
                )
                # A from-import may name a submodule rather than a symbol.
                imports.append(f"{base}.{alias.name}")
                if alias.asname:
                    aliases[alias.asname].add(alias.name)

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in _FORBIDDEN_MEMBERS, f"{relative} accesses {node.attr}"
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and "subprocess" in _expression_names(
                func.value, aliases
            ):
                assert is_git_lookup and func.attr == "run"
                argv = node.args[0]
                assert isinstance(argv, ast.List)
                assert [
                    item.value if isinstance(item, ast.Constant) else None
                    for item in argv.elts
                ] == ["git", "-C", None, "rev-parse", "--show-toplevel"]
                assert all(keyword.arg != "shell" for keyword in node.keywords)
            for name in _expression_names(func, aliases):
                assert name not in _FORBIDDEN_CALLS, f"{relative} calls {name}"
                if name == "getattr" and len(node.args) >= 2:
                    assert "subprocess" not in _expression_names(node.args[0], aliases), (
                        f"{relative} accesses subprocess through getattr"
                    )
                    member = node.args[1]
                    if isinstance(member, ast.Constant) and isinstance(member.value, str):
                        assert member.value not in _FORBIDDEN_MEMBERS, (
                            f"{relative} accesses {member.value} through getattr"
                        )
    return imports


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
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        relative = path.relative_to(root)
        for name in _assert_source_import_surface(relative, path.read_bytes()):
            pending.extend(_local_sources(root, name))
