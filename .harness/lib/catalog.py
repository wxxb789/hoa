"""Catalog facts shared by the generators, the checks, and the trigger-eval gate.

Each rule lives here once, so `index.md`, `llms.txt`, `check_frontmatter`, and the
trigger evals cannot read the catalog differently:

- `note`: an entry's one-line note, its summary or else its description's first sentence.
- `retired_skills`: the validated `.harness/retired_skills.toml` registry.
- `load_external_manifest` and `external_skills`: `catalog/external-skills.yaml`, parsed
  with duplicate keys rejected; `check_external_skills` owns its schema.
- `dependency_graph`: the declared sibling graph of curated packages.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Collection, Iterable
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

import yaml

from shared.skill_dependencies import DECLARATION, is_dependency_file, read_dependencies

RETIRED_REGISTRY = Path(".harness") / "retired_skills.toml"
EXTERNAL_MANIFEST = Path("catalog") / "external-skills.yaml"

_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


def note(summary: str | None, description: str | None = None) -> str:
    """The summary, else the first sentence of the description; empty when both are blank.

    Whitespace runs collapse to one space, and the sentence keeps its closing punctuation.
    """
    text = " ".join((summary or "").split())
    if text:
        return text
    return _SENTENCE_END.split(" ".join((description or "").split()), maxsplit=1)[0]


def retired_skills(root: Path, current: Collection[str]) -> dict[str, str]:
    """Retired skill names mapped to their replacement; an absent registry is empty.

    Raises ValueError naming the registry for invalid TOML, a `retired` key that is not a
    table, a retired name that is still a current skill, or an entry without a non-empty
    `replacement` and `reason`.
    """
    path = root / RETIRED_REGISTRY
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as handle:
            table = tomllib.load(handle).get("retired", {})
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"{path}: invalid TOML ({error})") from error
    if not isinstance(table, dict):
        raise ValueError(f"{path}: retired must be a table, got {table!r}")
    replacements = {}
    for name, entry in table.items():
        if name in current:
            raise ValueError(f"{path}: retired.{name} is a current skill")
        fields = entry if isinstance(entry, dict) else {}
        replacement, reason = fields.get("replacement"), fields.get("reason")
        if not all(
            isinstance(value, str) and value.strip() for value in (replacement, reason)
        ):
            raise ValueError(
                f"{path}: retired.{name} needs non-empty replacement and reason, "
                f"got {entry!r}"
            )
        replacements[name] = replacement.strip()
    return replacements


class ManifestError(ValueError):
    """Raised when catalog/external-skills.yaml cannot be read or violates its schema."""


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_mapping_unique(
    loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ManifestError(
                f"duplicate YAML key {key!r} at line {key_node.start_mark.line + 1}"
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_unique,
)


def load_external_manifest(path: Path) -> dict[str, Any]:
    """Load and parse the YAML manifest, rejecting duplicate keys."""
    if not path.is_file():
        raise ManifestError(f"manifest not found: {path}")
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestError(f"{path}: invalid UTF-8 ({exc})") from exc
    try:
        data = yaml.load(raw, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ManifestError(f"invalid YAML in {path}: {exc}") from exc
    except ManifestError as exc:
        raise ManifestError(f"{exc} in {path}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"manifest root must be a mapping: {path}")
    return data


def external_skills(root: Path) -> tuple[dict[str, str], set[str]]:
    """Included external skills (leaf name to reason) and excluded leaf names.

    Sources are read in name order and skills in path order, and a leaf keeps its first
    non-empty reason. An absent manifest yields neither, and one that cannot be parsed raises
    ManifestError. An include without a reason and parts of the wrong shape are skipped:
    `check_external_skills` rejects them.
    """
    path = root / EXTERNAL_MANIFEST
    included: dict[str, str] = {}
    excluded: set[str] = set()
    if not path.is_file():
        return included, excluded
    sources = load_external_manifest(path).get("sources")
    if not isinstance(sources, dict):
        return included, excluded
    for name in sorted(sources, key=str):
        spec = sources[name]
        if not isinstance(spec, dict):
            continue
        include, exclude = spec.get("include") or {}, spec.get("exclude") or {}
        if isinstance(include, dict):
            for rel in sorted(include, key=str):
                reason = include[rel]
                if isinstance(reason, str) and reason.strip():
                    included.setdefault(Path(str(rel)).name, reason.strip())
        if isinstance(exclude, dict):
            excluded.update(Path(str(rel)).name for rel in exclude)
    return included, excluded


def dependency_graph(
    packages: Iterable[Path], *, require_declarations: bool
) -> tuple[dict[Path, set[Path]], list[str]]:
    """Resolve the declared graph without inferring edges from consumer Markdown."""
    packages = list(packages)
    by_category = {(pkg.parent, pkg.name): pkg for pkg in packages}
    declared_names = {pkg.name for pkg in packages}
    graph: dict[Path, set[Path]] = {pkg: set() for pkg in packages}
    unavailable: set[Path] = set()
    required = set(packages) if require_declarations else set()
    errors: list[str] = []
    for package in packages:
        source = package / DECLARATION
        try:
            dependencies = read_dependencies(package)
        except ValueError as error:
            errors.append(str(error))
            continue
        if dependencies is None:
            unavailable.add(package)
            continue
        for dependency in dependencies:
            sibling = by_category.get((package.parent, dependency.skill))
            if sibling is None:
                reason = (
                    "belongs to a different category"
                    if dependency.skill in declared_names
                    else "is missing"
                )
                errors.append(f"{source}: sibling skill {dependency.skill!r} {reason}")
                continue
            required.add(sibling)
            target = sibling.joinpath(*dependency.path.parts)
            if not is_dependency_file(target, sibling):
                errors.append(
                    f"{source}: sibling target {dependency.skill}/{dependency.path} "
                    "must be an existing file inside the sibling skill"
                )
                continue
            graph[package].add(sibling)
    for package in sorted(required & unavailable):
        errors.append(
            f"{package / DECLARATION}: missing dependency declaration "
            "(use dependencies = [] for a leaf)"
        )
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as error:
        cycle = " -> ".join(package.name for package in reversed(error.args[1]))
        errors.append(f"skill dependency cycle: {cycle}")
    return graph, errors
