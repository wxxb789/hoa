"""Which repository files a test file can observe: a static dependency graph over the Python sources.

A file depends on what it imports (`import x`, `from x import y`, relative imports, a module loaded
by name after a `sys.path` insert) and on what it names in a string literal: a file name (`"gdd.py"`,
`"cases.json"`, which is how tests launch scripts and read fixtures) or a directory beside it or its
parent (`SCRIPT_DIR / "routes"`, every file under it). Import edges are followed transitively: the
imported code runs with the importer. A named file is executed or read, so its own imports and the
files it names count too, but only one mention deep: a literal two scripts away is as likely a file
the script writes as one it reads, and following those chains makes every file depend on every
other. Every test also depends on the `conftest.py` and pytest configuration files above it.

Some literals are not reads, and only these are skipped:

* a docstring is documentation;
* in a skill package, the package's own name (`resolve("gdd", ...)` in gdd) is the skill, not
  `gdd.py`, unless the file turns names into modules (`import_module`, `-m`, `f"{name}.py"`);
* the file's own directory, when a path goes on from it (`root / "gdd" / "scripts" / "routes"` in
  `scripts/`), is a step: what follows is read, and the whole directory only when the graph cannot
  tell where that leads;
* the paths in `SCANS` and `LISTS` below describe what other files read.

The graph errs toward too much: a name that matches several files depends on the nearest ones, and
a file the graph cannot parse makes `closure` include every file. Code that reads or lists whole
directory trees (a scan of every skill, a glob for extension routes) cannot be seen this way:
`SCANS` and `LISTS` name those reads.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from itertools import pairwise
from pathlib import PurePosixPath
from typing import NamedTuple

TEST_FILE = re.compile(r"(^|/)test_[^/]*\.py$")
NAMED_FILE = re.compile(
    r"[A-Za-z0-9_.-]+\.(?:py|json|toml|ya?ml|md|txt|jsonl|ndjson|sql|csv|sh)"
)
DOTTED_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
WORD = re.compile(r"[A-Za-z0-9_.-]+")
FILE_SUFFIX = re.compile(
    r"\.(?:[a-z]*json[a-z]*|py|toml|ya?ml|md|txt|sql|csv|log|lock|zst|gz|sh)$"
)
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RELATIVE_MODULE = re.compile(r"\.+[A-Za-z_][A-Za-z0-9_.]*")
# A literal naming a directory reaches that directory when it sits beside the file or beside its
# parent. A top-level directory (`"skills"`, `"tests"`) is never reached this way: those are roots of
# walks, not plugin or fixture folders.
DIRECTORY_REACH = 2
# A file name shared by more files than this (`SKILL.md`, `README.md`, `openai.yaml`) names a kind
# of file a walker looks for, not one file a test reads; tests that walk them are listed in SCANS.
GENERIC_NAME = 3
# Functions that load a module by the name in a string, and calls that join segments into one path.
MODULE_LOADERS = frozenset(
    "import_module __import__ importorskip run_module find_spec resolve_name".split()
)
PATH_JOINS = frozenset({"join", "joinpath", "Path", "PurePath", "PurePosixPath"})
# The one file whose `SCANS` and `LISTS` are the registry below, not reads of its own.
REGISTRY_FILE = ".harness/lib/affected.py"
# The files pytest reads while it decides what to collect and how to run it, in a test's directory
# and every directory above it.
PYTEST_FILES = frozenset(
    {
        "conftest.py",
        "pytest.toml",
        ".pytest.toml",
        "pytest.ini",
        ".pytest.ini",
        "pyproject.toml",
        "tox.ini",
        "setup.cfg",
    }
)

# (module names imported, literals mentioned) for one source file. Mentions carry a one-character
# kind: "/" a bare word that may name a directory, "~" a bare identifier that may name a module,
# "=" a package-relative module, "#" one path segment, "^" what a path through the file's own
# directory goes on to, "" a file name.
Refs = tuple[list[str], list[str]]


def _text(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _identifier(node: ast.AST) -> str:
    """The name `node` refers to: `f`, `module.f` or `from module import f`."""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return node.name if isinstance(node, ast.alias) else ""


def _descriptions(tree: ast.Module, nodes: Iterable[ast.AST], rel: str) -> set[int]:
    """The ids of the literals that only describe: docstrings, and this module's registry."""
    documented = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    found = {
        id(node.body[0].value)
        for node in nodes
        if isinstance(node, documented)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and _text(node.body[0].value) is not None
    }
    if rel == REGISTRY_FILE:
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id in ("SCANS", "LISTS"):
                    found.update(map(id, ast.walk(node)))
    return found


def _builds_module_file(node: ast.AST) -> bool:
    """`f"{name}.py"`, `f"{folder}/{name}.py"` and `name + ".py"`: a module file made from a name."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.right) == ".py"
    if not isinstance(node, ast.JoinedStr):
        return False
    parts = node.values
    return any(
        isinstance(stem, ast.FormattedValue)
        and _text(suffix) == ".py"
        and (i == 0 or (_text(parts[i - 1]) or "").endswith("/"))
        for i, (stem, suffix) in enumerate(pairwise(parts))
    )


def _own_name(nodes: Iterable[ast.AST], rel: str) -> str:
    """The skill package name `rel` only passes around as a name; "" when it may mean a module."""
    parts = PurePosixPath(rel).parts
    if parts[0] != "skills" or len(parts) < 4:
        return ""
    name = parts[2]
    for node in nodes:
        if _identifier(node) in MODULE_LOADERS or _builds_module_file(node):
            return ""
        if isinstance(node, ast.List | ast.Tuple | ast.Call):
            argv = node.args if isinstance(node, ast.Call) else node.elts
            # `-m` then the name, or then a value the graph cannot read.
            for flag, module in pairwise(map(_text, argv)):
                if flag == "-m" and module in (name, None):
                    return ""
    return name


def _path_steps(nodes: Iterable[ast.AST]) -> dict[int, str]:
    """For each literal a path goes on from, what follows it: `"x"` to `"y"` in `d / "x" / "y"` and
    `join(d, "x", "y")`."""
    steps: dict[int, str] = {}
    for node in nodes:
        pairs: Iterable[tuple[ast.expr, ast.expr]] = ()
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left = node.left
            if isinstance(left, ast.BinOp) and isinstance(left.op, ast.Div):
                left = left.right
            pairs = [(left, node.right)]
        elif isinstance(node, ast.Call) and _identifier(node.func) in PATH_JOINS:
            pairs = pairwise(node.args)
        for segment, onward in pairs:
            name = _text(onward)
            # A glob, `.`, `..` or a computed name may still read the directory itself.
            if name and name not in (".", "..") and WORD.fullmatch(name):
                steps[id(segment)] = name
    return steps


def references(data: bytes, rel: str) -> Refs | None:
    """What one source names; None when it does not parse."""
    try:
        tree = ast.parse(data, filename=rel)
    except SyntaxError, ValueError:
        return None
    modules: set[str] = set()
    mentions: set[str] = set()
    package = PurePosixPath(rel).parent
    nodes = list(ast.walk(tree))
    descriptions = _descriptions(tree, nodes, rel)
    own_name = _own_name(nodes, rel)
    steps = _path_steps(nodes)
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.update(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                modules.update(node.module.split("."))
            if node.level:
                modules.add(package.name)
            modules.update(alias.name for alias in node.names)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and len(node.value) < 200
            and id(node) not in descriptions
        ):
            value = node.value
            if DOTTED_MODULE.fullmatch(value) and not FILE_SUFFIX.search(value):
                modules.update(value.split("."))  # importlib.import_module("pkg.mod")
            elif RELATIVE_MODULE.fullmatch(
                value
            ):  # a lazy export table {"name": ".compose"}
                mentions.add("=" + value.lstrip(".").split(".")[0])
            elif IDENTIFIER.fullmatch(value) and value != own_name:
                mentions.add("~" + value)
            for part in value.split("/"):
                if WORD.fullmatch(part):
                    mentions.add("#" + part)
            mentions.update(NAMED_FILE.findall(value))
            if WORD.fullmatch(value):
                if value == package.name and id(node) in steps:
                    mentions.add("^" + steps[id(node)])
                else:
                    mentions.add("/" + value)
    return sorted(modules), sorted(mentions)


def _shared(a: PurePosixPath, b: PurePosixPath) -> int:
    n = 0
    for x, y in zip(a.parts, b.parts):
        if x != y:
            break
        n += 1
    return n


def _spelled(target: str, importer: str, words: set[str]) -> bool:
    """The importer spells the way to `target`'s directory, so a bare module name can load it.

    `importlib.import_module("nonconvergence")` works after the file puts a directory on `sys.path`,
    built from literals (`ROOT / "skills" / "change-delivery" / "gdd" / "scripts"`). A bare word resolves to a
    module only when every directory name between the two trees appears among the file's literals,
    so a dict key that equals a module name elsewhere (`"report"`) does not qualify.
    """
    here, there = PurePosixPath(importer).parent, PurePosixPath(target).parent
    return set(there.parts[_shared(here, there) :]) <= words


class Graph:
    """Dependencies between repository files, built from file contents only."""

    def __init__(self, refs: Mapping[str, Refs | None], files: Iterable[str]) -> None:
        self.files = sorted(set(files))
        self.tests = [f for f in self.files if TEST_FILE.search(f)]
        self.unparsable = sorted(path for path, ref in refs.items() if ref is None)
        by_name: dict[str, list[str]] = defaultdict(list)
        directories: dict[str, list[str]] = defaultdict(list)
        for path in self.files:
            pure = PurePosixPath(path)
            for parent in pure.parents:
                if str(parent) != ".":
                    directories[str(parent)].append(path)
            by_name[pure.name].append(path)
            if pure.suffix == ".py":
                by_name[pure.stem].append(path)
                if pure.stem == "__init__":
                    by_name[pure.parent.name].append(path)
        present = set(self.files)
        self.imports: dict[str, set[str]] = {}
        self.mentions: dict[str, set[str]] = {}
        for path, ref in refs.items():
            if ref is None:
                continue
            modules, mentions = ref
            pure = PurePosixPath(path)
            words = {m[1:] for m in mentions if m.startswith("#")}
            near = [
                str(a) for a in list(pure.parents)[:DIRECTORY_REACH] if str(a) != "."
            ]
            imported = {
                t for name in modules for t in self._resolve(name, path, by_name)
            }
            named: set[str] = set()
            for mention in mentions:
                kind, name = mention[:1], mention[1:]
                if kind == "=":
                    imported.update(
                        t
                        for t in by_name.get(name, ())
                        if t.endswith(".py") and PurePosixPath(t).parent == pure.parent
                    )
                elif kind == "~":
                    imported.update(
                        t
                        for t in by_name.get(name, ())
                        if t.endswith(".py") and _spelled(t, path, words)
                    )
                elif kind == "/":
                    for base in near:
                        named.update(directories.get(f"{base}/{name}", ()))
                elif kind == "^":
                    onward = f"{pure.parent}/{name}"
                    if onward in present or onward in directories:
                        named.update(directories.get(onward, [onward]))
                    elif not (NAMED_FILE.fullmatch(name) and name in by_name):
                        # Cannot tell where the path leads: count the step as a bare name.
                        for base in near:
                            named.update(
                                directories.get(f"{base}/{pure.parent.name}", ())
                            )
                elif kind != "#" and len(by_name.get(mention, ())) <= GENERIC_NAME:
                    named.update(by_name.get(mention, ()))
            imported.discard(path)
            self.imports[path] = imported
            # A test file is a root: a registry listing test files does not run them.
            self.mentions[path] = {
                t for t in named - imported if t != path and not TEST_FILE.search(t)
            }
        self.paths = sorted({*self.files, *directories})
        self._matches: dict[tuple[str, bool], frozenset[str]] = {}
        configs = [f for f in self.files if PurePosixPath(f).name in PYTEST_FILES]
        for test in self.tests:
            parents = set(PurePosixPath(test).parents)
            self.imports.setdefault(test, set()).update(
                c for c in configs if PurePosixPath(c).parent in parents
            )

    @staticmethod
    def _resolve(
        name: str, importer: str, by_name: Mapping[str, list[str]]
    ) -> list[str]:
        """The Python files `name` can mean from `importer`: the nearest by shared directory.

        A shared name (`commands`, `skill_config`) resolves to the candidates sharing the longest
        directory prefix with the importer, so a sibling wins over a namesake in another package.
        `__main__` and `__init__` name roles, not modules, so they never resolve by stem.
        """
        if name in ("__main__", "__init__"):
            return []
        candidates = [t for t in by_name.get(name, ()) if t.endswith(".py")]
        if len(candidates) <= 1:
            return candidates
        here = PurePosixPath(importer).parent
        best = max(_shared(here, PurePosixPath(c).parent) for c in candidates)
        return [c for c in candidates if _shared(here, PurePosixPath(c).parent) == best]

    def _imported(self, roots: Iterable[str]) -> set[str]:
        seen = set(roots)
        stack = list(seen)
        while stack:
            for nxt in self.imports.get(stack.pop(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return seen

    def matching(self, globs: Iterable[str], *, directories: bool = False) -> set[str]:
        """Files matching any of `globs`; with `directories`, the directories above files too."""
        found: set[str] = set()
        for pattern in set(globs):
            key = (pattern, directories)
            if key not in self._matches:
                pool = self.paths if directories else self.files
                self._matches[key] = frozenset(
                    p for p in pool if PurePosixPath(p).full_match(pattern)
                )
            found |= self._matches[key]
        return found

    def closure(self, start: str) -> set[str]:
        """What `start` imports, the files that set names, and theirs; every file if any source fails to parse."""
        if self.unparsable:
            return set(self.files)
        loaded = self._imported([start])
        named = self._imported(m for f in loaded for m in self.mentions.get(f, ()))
        return (
            loaded
            | named
            | {m for f in named - loaded for m in self.mentions.get(f, ())}
        )


# Files whose code reads whole directory trees the graph cannot name: the real repository's catalog,
# every tracked code file, every gdd script, extension routes found by glob. Each maps to the globs
# whose file contents it reads; a test reads the globs of every file it can reach. Measured, not
# guessed, by full-suite runs with an audit hook on "open", "os.listdir", "os.scandir" and
# "_winapi.CopyFile2" (a Windows copy raises no "open"). A new scanning file that is missing here is still covered by CI,
# which always runs the whole suite.
SCANS: dict[str, tuple[str, ...]] = {
    # `inspect_root` reads every catalog package's `SKILL.md`, agent metadata and references.
    ".harness/tests/test_category_parity.py": (
        "skills/*/*/SKILL.md",
        "skills/*/*/agents/openai.yaml",
        "skills/*/*/references/**/*.md",
    ),
    ".harness/tests/test_check_file_size.py": (
        ".harness/**",
        "evals/**",
        "paseo-plugins/**",
        "skills/**",
        "tests/**",
    ),
    ".harness/tests/test_check_runner.py": ("skills/**",),
    ".harness/tests/test_check_skill_hygiene.py": ("skills/**",),
    # It lists `.github/workflows/` and asserts over every workflow in it.
    ".harness/tests/test_ci_parity.py": (".github/workflows/**",),
    ".harness/tests/test_generate_manifests.py": ("skills/**",),
    ".harness/tests/test_skill_audit_catalog.py": ("skills/**",),
    # It builds and installs the wheel from `pyproject.toml`'s `only-include` trees, then runs
    # the installed CLI: what it observes is the package sources and the bundled base skills.
    ".harness/tests/test_wheel_packaging.py": (
        "pyproject.toml",
        "src/hoa_cli/**",
        "skills/verification/verification-probes/**",
        "skills/change-delivery/north-star/**",
        "skills/change-delivery/define-goal/**",
        "skills/change-delivery/gdd/**",
        "skills/change-delivery/spec-convergence/**",
        "skills/agent-equipment/hoa-skill-create/**",
    ),
    "evals/test_necessity_eval.py": ("skills/*/report-claim-audit/**",),
    "evals/test_judge_trigger_evals.py": (
        "agents/**",
        "orchestration/**",
        "prompts/**",
        "rules/**",
        "skills/**",
        "workflows/**",
    ),
    "evals/tests/test_next_change_eval.py": ("evals/_*.py",),
    # `discover_routes` loads every `gdd-route-*/scripts/route.py` beside the gdd package.
    "skills/change-delivery/gdd/scripts/agent_run.py": ("skills/change-delivery/gdd-route-*/**",),
    # These two copy the package's scripts, without `tests/`, into a temporary install and run the
    # copy.
    "skills/change-delivery/gdd/scripts/tests/test_gdd_commit.py": (
        "skills/change-delivery/gdd/scripts/*",
        "skills/change-delivery/gdd/scripts/adapters/**",
        "skills/change-delivery/gdd/scripts/routes/**",
    ),
    "skills/change-delivery/gdd/scripts/tests/test_route_loading.py": (
        "skills/change-delivery/gdd/scripts/*",
        "skills/change-delivery/gdd/scripts/adapters/**",
        "skills/change-delivery/gdd/scripts/routes/**",
    ),
    "skills/change-delivery/gdd/scripts/tests/test_no_window.py": ("skills/*/gdd*/**",),
    "tests/hoa_cli/test_personal.py": ("skills/**",),
    "tests/hoa_cli/test_personal_proposals.py": ("skills/**",),
    "tests/hoa_cli/test_personal_third_party.py": ("skills/change-delivery/**",),
}


# Test files that list directories of the real repository: each maps to globs of the paths (files
# and the directories above them) whose presence it observes. Such a test depends on which paths
# match, not on their bytes: adding, removing or renaming a match re-runs it, editing one does not
# (what it reads is in its closure or SCANS). Measured with the same audit hook as SCANS.
LISTS: dict[str, tuple[str, ...]] = {
    # `inspect_root` lists every package's `references/` tree for the documents in it.
    ".harness/tests/test_category_parity.py": ("skills/*/*/references/**",),
    # `catalog_skill` finds a task's package among `skills/<category>/<name>`.
    "evals/test_necessity_eval.py": ("skills/*/*",),
    "evals/test_wsl_pi.py": ("skills/*/*",),
    # omp's `_find_skill_in_root` looks for `<category>/<name>/SKILL.md`.
    "skills/change-delivery/gdd/scripts/tests/test_gdd_config_and_omp_skills.py": (
        "skills/*/*/SKILL.md",
    ),
}


class Inputs(NamedTuple):
    """What a test can observe: file contents it can read, and paths whose presence it can see."""

    read: set[str]
    listed: set[str]


def inputs(graph: Graph, test: str) -> Inputs:
    """The closure of `test` with the SCANS of every file in it, and the paths `test` LISTS."""
    read = graph.closure(test)
    read |= graph.matching(g for f in list(read) for g in SCANS.get(f, ()))
    return Inputs(read, graph.matching(LISTS.get(test, ()), directories=True))


def build(
    files: Iterable[str],
    blobs: Mapping[str, str],
    read: Callable[[str], bytes],
    memo: dict[str, Refs | None],
) -> Graph:
    """The graph for `files`, parsing only sources whose blob id is not in `memo` (updated in place)."""
    files = list(files)
    refs: dict[str, Refs | None] = {}
    for path in files:
        if not path.endswith(".py"):
            continue
        key = f"{path}:{blobs[path]}"
        if key not in memo:
            memo[key] = references(read(path), path)
        refs[path] = memo[key]
    return Graph(refs, files)
