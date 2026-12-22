"""Static import and call checks for the mirror overhead test."""

import ast
from collections import defaultdict
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path


_FORBIDDEN_MODULES = {
    "builtins",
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
    "importlib",
}
_FORBIDDEN_CALLS = {"Popen", "urlopen", "create_connection", "Thread", "system"}
_DYNAMIC_IMPORTS = {"__import__", "import_module"}
_DYNAMIC_NAMESPACE_CALLS = {"globals", "locals", "vars", "eval", "exec"}
_FORBIDDEN_MEMBERS = (
    _FORBIDDEN_MODULES | _FORBIDDEN_CALLS | _DYNAMIC_IMPORTS | _DYNAMIC_NAMESPACE_CALLS | {"__all__"}
)


def _expression_names(node: ast.expr, aliases: dict[str, set[str]]) -> Iterator[str]:
    if isinstance(node, ast.Name):
        pending = [node.id]
        seen: set[str] = set()
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                yield name
                pending.extend(aliases.get(name, ()))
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


def _assert_literal_exports(relative: Path, value: ast.expr) -> None:
    assert isinstance(value, (ast.List, ast.Tuple)), f"{relative} must assign a literal __all__"
    for item in value.elts:
        assert isinstance(item, ast.Constant) and isinstance(item.value, str), (
            f"{relative} __all__ must contain only string literals"
        )
        assert item.value not in _FORBIDDEN_MEMBERS, f"{relative} exports {item.value}"


def _assert_source_import_surface(relative: Path, source: str | bytes) -> list[str]:
    package = ".".join(("hoa_cli", *relative.parts[:-1]))
    # The sole subprocess is a local Git worktree lookup in mirror/paths.py.
    is_git_lookup = relative.as_posix() == "mirror/paths.py"
    imports: list[str] = []
    # Keep all targets when scopes reuse an alias; the scan is intentionally static.
    aliases: dict[str, set[str]] = defaultdict(set)
    export_targets: set[ast.Name] = set()
    tree = ast.parse(source, filename=str(relative))
    for statement in tree.body:
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(target := statement.targets[0], ast.Name)
            and target.id == "__all__"
        ):
            _assert_literal_exports(relative, statement.value)
            export_targets.add(target)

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
            permitted_git_timeout = (
                is_git_lookup
                and node.level == 0
                and module == "subprocess"
                and [(alias.name, alias.asname) for alias in node.names]
                == [("TimeoutExpired", "_TimeoutExpired")]
            )
            assert permitted_git_timeout or module.split(".", 1)[0] not in _FORBIDDEN_MODULES, (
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
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            value = node.value
            binding = value.id if isinstance(value, ast.Name) else (
                value.attr if isinstance(value, ast.Attribute) else None
            )
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            for target in targets:
                if isinstance(target, ast.Name) and binding is not None:
                    aliases[target.id].add(binding)

    # ast.walk visits a call before its receiver, so only the exact receiver can be exempted.
    git_receivers: set[ast.Name] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            assert node.id != "subprocess" or node in git_receivers, (
                f"{relative} accesses subprocess outside the Git worktree lookup"
            )
            assert node.id != "importlib", f"{relative} accesses importlib"
            assert node.id != "__all__" or node in export_targets, (
                f"{relative} uses __all__ outside a literal declaration"
            )
        elif isinstance(node, ast.Attribute):
            assert node.attr not in _FORBIDDEN_MEMBERS, f"{relative} accesses {node.attr}"
        elif isinstance(node, ast.alias):
            assert "__all__" not in (node.name, node.asname), (
                f"{relative} imports __all__ outside a literal declaration"
            )
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
            ):
                assert is_git_lookup and func.attr == "run", (
                    f"{relative} accesses subprocess.{func.attr} outside the Git worktree lookup"
                )
                assert len(node.args) == 1 and isinstance(node.args[0], ast.List), (
                    f"{relative} must pass one Git argv list to subprocess.run"
                )
                args = node.args[0].elts
                assert [
                    item.value if isinstance(item, ast.Constant) else None for item in args
                ] == ["git", "-C", None, "rev-parse", "--show-toplevel"] and not isinstance(
                    args[2], ast.Starred
                ), f"{relative} subprocess.run is not the Git worktree lookup"
                for keyword in node.keywords:
                    assert keyword.arg not in {None, "shell", "executable"}, (
                        f"{relative} subprocess.run uses {keyword.arg or '**kwargs'}"
                    )
                git_receivers.add(func.value)
            for name in _expression_names(func, aliases):
                assert name not in _DYNAMIC_IMPORTS, (
                    f"{relative} calls dynamic import {name}"
                )
                assert name not in _FORBIDDEN_CALLS and name not in _DYNAMIC_NAMESPACE_CALLS, (
                    f"{relative} calls {name}"
                )
                if name in {"getattr", "setattr", "delattr"} and len(node.args) >= 2:
                    if name == "getattr":
                        assert "subprocess" not in _expression_names(node.args[0], aliases), (
                            f"{relative} accesses subprocess through getattr"
                        )
                    member = node.args[1]
                    if isinstance(member, ast.Constant) and isinstance(member.value, str):
                        assert member.value not in _FORBIDDEN_MEMBERS, (
                            f"{relative} accesses {member.value} through {name}"
                        )
    return imports


def assert_mirror_import_surface(repo_root: Path) -> None:
    root = repo_root / "src" / "hoa_cli"
    usage = sorted((root / "history").glob("usage*.py"))
    assert usage, "Missing usage modules"
    assert any(path.name == "usage.py" for path in usage), "Missing usage.py facade"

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
