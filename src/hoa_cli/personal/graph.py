"""Graph, closure, visibility, and host-discovery checks for personal skill roots."""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import HOSTS
from .skill_tree import _absolute, _SkillsTree
from .skillfile import (
    AUXILIARY_DIR_NAMES,
    MANIFEST_NAME,
    SLUG_RE,
    SNAPSHOT_DIR,
    PersonalError,
    is_snapshot_path,
    normalize_newlines,
    read_openai_policy,
    read_text_file,
    section_body,
    split_frontmatter,
)

AREAS = frozenset({"software-development", "work-management", "self-management"})
TARGETS = frozenset(
    {
        "runtime-agnostic",
        "repo-only",
        "claude-code",
        "codex",
        "opencode",
        "hermes",
        "pi",
        "kimi-code",
    }
)
KINDS = frozenset({"controller", "stage", "mechanism", "entry"})
HIDDEN_KEY = "disable-model-invocation"
VISIBLE_DESCRIPTION_MAX = 350
HIDDEN_DESCRIPTION_MAX = 1024
REFERENCE_RE = re.compile(
    rf"(?<![\w./-])((?:\.\./)+)([A-Za-z0-9][A-Za-z0-9._-]*|(?i:{re.escape(SNAPSHOT_DIR)}))/"
    r"([^\s)\]`'\"#]*)"
)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
ENTRY_DESCRIPTION_RE = re.compile(
    r"^User-owned personal (?:entry )?skill [a-z0-9-]+: (.*?)"
    r"(?:\. (?:Conditionally loads|Loads) .*)?$",
    re.DOTALL,
)
STOP_WORDS = frozenset(
    """
    the and for not use when with this that from into your you are any all its it's one two
    via per but than then them they their what which who how why can only also more most must
    should would will out off own same each other such skill skills agent agents user users
    asked request requests work task tasks a an to of in on or is be as at by it if do does
    asks conditionally entry load loads personal reference user-owned workflow workflows
    please help need needs want wants using trigger triggers example examples
    """.split()
)


@dataclass(frozen=True)
class SkillRecord:
    name: str
    dir: Path
    skill_md: Path
    rel_dir: str
    frontmatter: dict[str, Any]
    raw: str
    description: str
    hidden: bool
    codex_allow_implicit: bool | None
    codex_policy_error: str | None


def _is_hidden(frontmatter: dict[str, Any]) -> bool:
    return frontmatter.get(HIDDEN_KEY) is True


def _is_hoa_managed(
    record: SkillRecord,
    tree: _SkillsTree,
    *,
    personal: set[str] | None = None,
    referenced_by_personal: set[str] | None = None,
    known_catalog: frozenset[str] = frozenset(),
    targeted_dirs: set[Path] | None = None,
    manifest_overrides: dict[Path, dict[str, Any]] | None = None,
) -> bool:
    """Return True when a skill belongs to HOA or is actively targeted by a mutation."""
    if personal and record.dir.name in personal:
        return True
    if referenced_by_personal and record.dir.name in referenced_by_personal:
        return True
    if known_catalog and record.dir.name in known_catalog:
        return True
    if tree.is_file(record.dir / MANIFEST_NAME):
        return True
    abs_dir = _absolute(record.dir)
    if manifest_overrides and abs_dir in manifest_overrides:
        return True
    if targeted_dirs and abs_dir in targeted_dirs:
        return True
    metadata = record.frontmatter.get("metadata")
    return _has_hoa_metadata_signature(metadata)


CATALOG_CATEGORIES = frozenset(
    {"engineering", "gdd", "productivity", "research-writing", "skill-authoring"}
)


@lru_cache(maxsize=1)
def _installed_hoa_catalog_names() -> frozenset[str]:
    """Return canonical HOA skill names from exact catalog directory layouts only."""
    names: set[str] = set()
    repo_skills = Path(__file__).resolve().parents[3] / "skills"
    if repo_skills.is_dir():
        # Repo catalog layout: skills/<category>/<skill>/SKILL.md (exact known categories).
        for category in sorted(repo_skills.iterdir()):
            if (
                category.name not in CATALOG_CATEGORIES
                or not category.is_dir()
                or category.is_symlink()
                or category.is_junction()
            ):
                continue
            for skill_dir in sorted(category.iterdir()):
                if (
                    skill_dir.is_dir()
                    and not skill_dir.is_symlink()
                    and not skill_dir.is_junction()
                    and (skill_dir / "SKILL.md").is_file()
                ):
                    names.add(skill_dir.name)
    packaged_skills = Path(__file__).resolve().parents[1] / "data" / "personal_skills"
    if packaged_skills.is_dir():
        # Packaged starter layout: data/personal_skills/<skill>/SKILL.md (exact depth 1).
        for skill_dir in sorted(packaged_skills.iterdir()):
            if (
                skill_dir.is_dir()
                and not skill_dir.is_symlink()
                and not skill_dir.is_junction()
                and (skill_dir / "SKILL.md").is_file()
            ):
                names.add(skill_dir.name)
    return frozenset(names)


def _vocab_subset(value: object, vocab: frozenset[str]) -> bool:
    """Return True iff ``value`` is a non-empty comma list whose tokens all belong to ``vocab``."""
    if not isinstance(value, str):
        return False
    parts = [part.strip() for part in value.split(",")]
    return bool(parts) and all(part in vocab for part in parts)


def _has_hoa_metadata_signature(metadata: object) -> bool:
    """Return True when metadata carries HOA's own multi-field schema signature.

    Requires at least two independent HOA-vocabulary matches across ``areas``,
    ``targets``, and ``kind`` (or ``summary_zh`` plus one vocabulary match) so:
    - generic third-party skills sharing common key names or a single generic
      token (e.g. ``targets: runtime-agnostic`` with ``areas: docs,ops`` and
      ``kind: guide``) are not misclassified as HOA;
    - standalone HOA skills with any single field deleted or corrupted (e.g.
      missing ``revision`` or invalid ``areas``) still match on the remaining
      two HOA vocabulary fields and fail closed under full HOA validation.
    """
    if not isinstance(metadata, dict):
        return False
    matches = 0
    if _vocab_subset(metadata.get("areas"), AREAS):
        matches += 1
    if _vocab_subset(metadata.get("targets"), TARGETS):
        matches += 1
    kind = metadata.get("kind")
    if isinstance(kind, str) and kind.strip() in KINDS:
        matches += 1
    if isinstance(metadata.get("summary_zh"), str) and metadata["summary_zh"].strip():
        matches += 1
    return matches >= 2


def discover_skill_dirs(root: Path) -> list[Path]:
    return _SkillsTree(root).discover()


def _read_skill(skill_dir: Path, tree: _SkillsTree) -> SkillRecord:
    skill_md = skill_dir / "SKILL.md"
    raw = tree.read_text(skill_md)
    frontmatter, _, _ = split_frontmatter(raw, skill_md)
    description = frontmatter.get("description")
    description = description if isinstance(description, str) else ""
    sidecar = skill_dir / "agents" / "openai.yaml"
    payload = tree.data(sidecar)
    try:
        if payload is None:
            policy, policy_error = None, None
        elif isinstance(payload, bytes):
            policy, policy_error = read_openai_policy(sidecar, contents=payload)
        else:
            policy, policy_error = read_openai_policy(payload)
            if policy_error is not None and payload != sidecar:
                policy_error = policy_error.replace(str(payload), str(sidecar))
    except UnicodeError as error:
        raise PersonalError(f"{sidecar}: cannot read UTF-8 text ({error})") from error
    return SkillRecord(
        name=str(frontmatter.get("name") or skill_dir.name),
        dir=skill_dir,
        skill_md=skill_md,
        rel_dir=skill_dir.relative_to(tree.root).as_posix(),
        frontmatter=frontmatter,
        raw=raw,
        description=description,
        hidden=_is_hidden(frontmatter),
        codex_allow_implicit=policy,
        codex_policy_error=policy_error,
    )


def _metadata_findings(skill_md: Path, frontmatter: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    if "version" in frontmatter:
        findings.append(f"{skill_md}: version is retired; use metadata.revision")
    metadata = frontmatter.get("metadata")
    if not isinstance(metadata, dict):
        findings.append(f"{skill_md}: metadata must be a YAML mapping")
        return findings
    if "version" in metadata:
        findings.append(
            f"{skill_md}: metadata.version is retired; use metadata.revision"
        )
    for key in ("revision", "areas", "targets", "kind"):
        if key not in metadata:
            findings.append(f"{skill_md}: missing metadata.{key}")
    revision = metadata.get("revision")
    if revision is not None and not (
        isinstance(revision, str) and re.fullmatch(r"[1-9][0-9]*", revision)
    ):
        findings.append(
            f"{skill_md}: metadata.revision must be a positive integer string, got {revision!r}"
        )
    for key, allowed in (("areas", AREAS), ("targets", TARGETS)):
        value = metadata.get(key)
        if not isinstance(value, str):
            if value is not None:
                findings.append(f"{skill_md}: metadata.{key} must be a YAML string")
            continue
        parts = [part.strip() for part in value.split(",")]
        if not parts or any(not part for part in parts):
            findings.append(f"{skill_md}: metadata.{key} has an empty value")
        unknown = [part for part in parts if part and part not in allowed]
        if unknown:
            findings.append(f"{skill_md}: unknown metadata.{key} value(s) {unknown}")
    kind = metadata.get("kind")
    if isinstance(kind, str) and kind.strip() and kind.strip() not in KINDS:
        findings.append(
            f"{skill_md}: metadata.kind {kind!r} must be one of {sorted(KINDS)}"
        )
    elif kind is not None and not isinstance(kind, str):
        findings.append(f"{skill_md}: metadata.kind must be a YAML string")
    return findings


def _visibility_findings(record: SkillRecord) -> list[str]:
    skill_md, frontmatter = record.skill_md, record.frontmatter
    findings: list[str] = []
    for key in frontmatter:
        if (
            isinstance(key, str)
            and key != HIDDEN_KEY
            and re.sub(r"[-_]", "", key).lower() == HIDDEN_KEY.replace("-", "")
        ):
            findings.append(
                f"{skill_md}: {key!r} is misspelled; hosts read only {HIDDEN_KEY!r}"
            )
    if HIDDEN_KEY in frontmatter and not isinstance(frontmatter.get(HIDDEN_KEY), bool):
        findings.append(
            f"{skill_md}: {HIDDEN_KEY} must be a YAML boolean, "
            f"got {frontmatter.get(HIDDEN_KEY)!r}"
        )
    if frontmatter.get("user-invocable") is False:
        findings.append(
            f"{skill_md}: user-invocable: false removes the skill from the user menu; "
            "hide with disable-model-invocation instead"
        )
    sidecar = record.dir / "agents" / "openai.yaml"
    policy = record.codex_allow_implicit
    if record.codex_policy_error is not None:
        findings.append(record.codex_policy_error)
        return findings
    hidden = frontmatter.get(HIDDEN_KEY)
    if hidden is True and policy is not False:
        findings.append(
            f"{skill_md}: {HIDDEN_KEY}: true needs {sidecar} with "
            "policy.allow_implicit_invocation: false (Codex ignores the flag)"
        )
    elif policy is False and hidden is not True:
        findings.append(
            f"{sidecar}: policy.allow_implicit_invocation: false needs "
            f"{HIDDEN_KEY}: true in {skill_md}"
        )
    return findings


def _frontmatter_findings(
    record: SkillRecord, *, hoa_managed: bool = True
) -> list[str]:
    skill_md, frontmatter = record.skill_md, record.frontmatter
    findings: list[str] = []
    name = frontmatter.get("name")
    if not isinstance(name, str) or not name.strip():
        findings.append(f"{skill_md}: name must be a non-empty string")
    else:
        if len(name) > 64 or not SLUG_RE.fullmatch(name):
            findings.append(
                f"{skill_md}: name {name!r} must be a lowercase kebab-case slug "
                "(at most 64 characters)"
            )
        if name != skill_md.parent.name:
            findings.append(
                f"{skill_md}: name {name!r} does not match directory {skill_md.parent.name!r}"
            )
    reserved = skill_md.parent.name
    if reserved not in AUXILIARY_DIR_NAMES and isinstance(name, str):
        reserved = name
    if reserved in AUXILIARY_DIR_NAMES:
        findings.append(
            f"{skill_md}: skill name {reserved!r} is reserved for auxiliary directories"
        )
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        findings.append(f"{skill_md}: description must be a non-empty string")
    elif hoa_managed:
        cap = (
            HIDDEN_DESCRIPTION_MAX
            if frontmatter.get(HIDDEN_KEY) is True
            else VISIBLE_DESCRIPTION_MAX
        )
        if len(description) > cap:
            kind = "hidden" if cap == HIDDEN_DESCRIPTION_MAX else "model-visible"
            findings.append(
                f"{skill_md}: description is {len(description)} characters; "
                f"cap for a {kind} skill is {cap}"
            )
    if hoa_managed:
        findings.extend(_metadata_findings(skill_md, frontmatter))
    findings.extend(_visibility_findings(record))
    return findings


def _clean_token(token: str) -> str:
    if token.endswith("..."):
        token = token[:-3]
    while token and token[-1] in ".,;:":
        if token.endswith("..") and (len(token) == 2 or token[-3] == "/"):
            break
        token = token[:-1]
    return token


@dataclass(frozen=True)
class ReferenceEdge:
    source_dir: Path
    source: Path
    line: int
    text: str
    target_name: str
    lexical: Path
    physical: Path
    lexical_exists: bool
    physical_exists: bool
    status: str
    targets_skill: bool


def _skill_files(record: SkillRecord, tree: _SkillsTree) -> Iterator[tuple[Path, str]]:
    yield record.skill_md, record.raw
    references = record.dir / "references"
    payload = tree.data(references)
    if isinstance(payload, Path) and payload.is_dir():
        for path in sorted(payload.rglob("*.md")):
            source = references / path.relative_to(payload)
            if tree.is_file(source):
                yield source, tree.read_text(source)


def _path_status(lexical_exists: bool, physical_exists: bool) -> str:
    if lexical_exists:
        return "lexical-only"
    if physical_exists:
        return "physical-only"
    return "missing"


def skill_path_status(lexical: Path, physical: Path) -> tuple[bool, bool, str]:
    """Report whether a SKILL.md resolves to the same file or exact bytes."""
    lexical_exists, physical_exists = lexical.is_file(), physical.is_file()
    if not (lexical_exists and physical_exists):
        return (
            lexical_exists,
            physical_exists,
            _path_status(lexical_exists, physical_exists),
        )
    if lexical.resolve() == physical.resolve():
        return True, True, "ok"
    identical = lexical.read_bytes() == physical.read_bytes()
    return True, True, "ok-identical" if identical else "diverged"


def _sibling_target(
    tree: _SkillsTree, sibling: Path, suffix: str
) -> tuple[Path, Path] | None:
    """Resolve a sibling tail without letting it climb above the package boundary."""
    relative = Path(suffix)
    if relative.anchor:
        return None
    real_sibling = tree.realpath(sibling)
    if ".." in relative.parts:
        lexical, real = sibling, real_sibling
        for part in relative.parts:
            lexical = _absolute(lexical / part)
            real = tree.realpath(real / part)
            if not lexical.is_relative_to(sibling) or not real.is_relative_to(
                real_sibling
            ):
                return None
    else:
        real = tree.realpath(sibling / relative)
        if not real.is_relative_to(real_sibling):
            return None
    return real_sibling, real


def _reference_edges(
    record: SkillRecord,
    tree: _SkillsTree,
) -> tuple[list[ReferenceEdge], list[str]]:
    edges: list[ReferenceEdge] = []
    findings: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    lexical_base = _absolute(record.dir)
    physical_base = tree.realpath(lexical_base)
    for source, text in _skill_files(record, tree):
        lexical_source = _absolute(source.parent)
        physical_source = tree.realpath(lexical_source)
        depth = len(source.relative_to(record.dir).parts) - 1
        for number, line in enumerate(text.splitlines(), start=1):
            for match in REFERENCE_RE.finditer(line):
                token = _clean_token(match.group(0))
                name = match.group(2)
                rest = _clean_token(match.group(3))
                if "<" in token or ">" in token or "*" in token or "..." in token:
                    continue
                if any(ch in rest for ch in "<>*{}"):
                    continue
                ups = match.group(1).count("../")
                key = (source.as_posix(), name, token)
                if key in seen:
                    continue
                seen.add(key)
                lexical = _absolute(lexical_source / token)
                physical = _absolute(physical_source / token)
                if is_snapshot_path(Path(token)):
                    findings.append(
                        f"{source}:{number}: {token} references internal {SNAPSHOT_DIR}"
                    )
                    continue
                if ups > depth + 1:
                    findings.append(
                        f"{source}:{number}: {token} escapes host skills root "
                        f"(lexical {lexical})"
                    )
                    continue
                if ups < depth + 1:
                    real = tree.realpath(physical_source / token)
                    if is_snapshot_path(real):
                        findings.append(
                            f"{source}:{number}: {token} references internal {SNAPSHOT_DIR}"
                        )
                    elif not lexical.is_relative_to(
                        lexical_base
                    ) or not real.is_relative_to(physical_base):
                        findings.append(
                            f"{source}:{number}: {token} escapes skill {record.dir}"
                        )
                    continue
                lexical_sibling = lexical_base.parent / name
                physical_sibling = physical_base.parent / name
                lexical_real = tree.realpath(lexical)
                lexical_target = _sibling_target(tree, lexical_sibling, rest)
                physical_target = (
                    lexical_target
                    if physical_sibling == lexical_sibling
                    else _sibling_target(tree, physical_sibling, rest)
                )
                if not (
                    lexical.is_relative_to(lexical_sibling)
                    and lexical_target is not None
                    and lexical_real.is_relative_to(lexical_target[0])
                    and _absolute(physical_source / match.group(1))
                    == physical_sibling.parent
                    and physical.is_relative_to(physical_sibling)
                    and physical_target is not None
                ):
                    findings.append(
                        f"{source}:{number}: {token} escapes expected sibling {lexical_sibling} "
                        f"(lexical {lexical}; physical {physical})"
                    )
                    continue
                physical_root, physical_real = physical_target
                if any(
                    is_snapshot_path(path)
                    for path in (lexical_real, lexical_target[1], physical_real)
                ):
                    findings.append(
                        f"{source}:{number}: {token} references internal {SNAPSHOT_DIR}"
                    )
                    continue
                if ".." in Path(rest).parts and physical_real != tree.realpath(
                    physical
                ):
                    physical = physical_real
                if lexical.name == "SKILL.md" or physical.name == "SKILL.md":
                    lexical_exists = tree.is_file(lexical_real)
                    physical_exists = tree.is_file(physical_real)
                else:
                    lexical_exists = tree.exists(lexical_real)
                    physical_exists = tree.exists(physical_real)
                if lexical_exists and physical_exists:
                    if lexical_real == physical_real:
                        status = "ok"
                    elif lexical_real.relative_to(
                        lexical_target[0]
                    ) != physical_real.relative_to(physical_root):
                        status = "diverged"
                    else:
                        lexical_hash = tree.content_hash(lexical_sibling)
                        if lexical_hash and lexical_hash == tree.content_hash(
                            physical_sibling
                        ):
                            status = "ok-identical"
                        else:
                            status = "diverged"
                else:
                    status = _path_status(lexical_exists, physical_exists)
                edge = ReferenceEdge(
                    source_dir=lexical_base,
                    source=source,
                    line=number,
                    text=token,
                    target_name=name,
                    lexical=lexical,
                    physical=physical,
                    lexical_exists=lexical_exists,
                    physical_exists=physical_exists,
                    status=status,
                    targets_skill=lexical == lexical_sibling / "SKILL.md",
                )
                edges.append(edge)
                if status == "missing":
                    findings.append(
                        f"missing sibling dependency: {source}:{number}: {token} "
                        f"(lexical {lexical} missing; physical {physical} missing)"
                    )
                elif status in ("lexical-only", "physical-only"):
                    findings.append(
                        f"broken sibling closure: {source}:{number}: {token} "
                        f"lexical={lexical} exists={lexical_exists}; "
                        f"physical={physical} exists={physical_exists}"
                    )
                elif status == "diverged":
                    findings.append(
                        f"broken sibling closure: {source}:{number}: {token} "
                        f"lexical={lexical} and physical={physical} resolve to different "
                        "skill content"
                    )
    return edges, findings


def _one_level_findings(edges: list[ReferenceEdge], entries: set[Path]) -> list[str]:
    children: dict[Path, list[ReferenceEdge]] = {}
    chains: list[ReferenceEdge] = []
    for edge in edges:
        if not edge.targets_skill:
            continue
        if edge.source_dir in entries:
            children.setdefault(edge.lexical, []).append(edge)
        chains.append(edge)
    return [
        f"{chain.source}:{chain.line}: {chain.text} violates one-level personal composition "
        f"(child loaded by {parent.source}:{parent.line})"
        for chain in chains
        for parent in children.get(chain.source_dir / "SKILL.md", ())
    ]


def _cycle_findings(
    edges_by_skill: dict[str, list[ReferenceEdge]],
    skill_md_by_name: dict[str, Path],
    *,
    managed_names: set[str] | None = None,
    reachable_names: set[str] | None = None,
) -> list[str]:
    adjacency: dict[str, set[str]] = {name: set() for name in skill_md_by_name}
    for skill, edges in edges_by_skill.items():
        for edge in edges:
            if edge.target_name in adjacency:
                adjacency[skill].add(edge.target_name)
    # Iterative Tarjan SCCs ensure shared third-party nodes cannot prune away a
    # mixed cycle that passes through an HOA-managed node, while remaining safe
    # on deep third-party chains that exceed Python's recursion limit.
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    for name in sorted(adjacency):
        if name in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = []
        indices[name] = index_counter
        lowlink[name] = index_counter
        index_counter += 1
        stack.append(name)
        on_stack.add(name)
        call_stack.append((name, sorted(adjacency.get(name, ())), 0))
        while call_stack:
            node, neighbors, pos = call_stack[-1]
            if pos < len(neighbors):
                nxt = neighbors[pos]
                call_stack[-1] = (node, neighbors, pos + 1)
                if nxt not in indices:
                    indices[nxt] = index_counter
                    lowlink[nxt] = index_counter
                    index_counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    call_stack.append((nxt, sorted(adjacency.get(nxt, ())), 0))
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nxt])
            else:
                if lowlink[node] == indices[node]:
                    component: list[str] = []
                    while True:
                        member = stack.pop()
                        on_stack.remove(member)
                        component.append(member)
                        if member == node:
                            break
                    sccs.append(component)
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])

    cycles: dict[tuple[str, ...], str] = {}
    for component in sccs:
        members = set(component)
        if len(members) == 1:
            only = component[0]
            if only not in adjacency.get(only, ()):
                continue
        scope = reachable_names if reachable_names is not None else managed_names
        if scope is not None and not (members & scope):
            continue
        # Extract a concrete shortest simple cycle rooted at the lexicographically
        # first managed node in the SCC when present, else first reachable/SCC node.
        if managed_names is not None and (members & managed_names):
            seeds = sorted(members & managed_names)
        elif scope is not None:
            seeds = sorted(members & scope)
        else:
            seeds = sorted(members)
        start = seeds[0]
        queue: deque[str] = deque([start])
        predecessor: dict[str, str] = {}
        found: list[str] | None = None
        while queue and found is None:
            node = queue.popleft()
            for nxt in sorted(adjacency.get(node, ())):
                if nxt not in members:
                    continue
                if nxt == start:
                    path = [node]
                    cur = node
                    while cur != start:
                        cur = predecessor[cur]
                        path.append(cur)
                    path.reverse()
                    found = path
                    break
                if nxt not in predecessor:
                    predecessor[nxt] = node
                    queue.append(nxt)
        if found is None:
            continue
        # Simple cycle nodes are distinct, so the lexicographically smallest
        # rotation starts at the unique minimum node name in O(len(found)).
        min_idx = min(range(len(found)), key=found.__getitem__)
        canonical = tuple(found[min_idx:] + found[:min_idx])
        if canonical not in cycles:
            cycle = list(canonical) + [canonical[0]]
            locations = "; ".join(
                f"{name}: {skill_md_by_name[name].as_posix()}" for name in canonical
            )
            cycles[canonical] = (
                "reference cycle: " + " -> ".join(cycle) + f" ({locations})"
            )
    return [cycles[key] for key in sorted(cycles)]


def inspect_root(
    root: Path,
    *,
    overrides: dict[Path, str] | None = None,
    staged: dict[Path, Path] | None = None,
    personal: set[str] | None = None,
    restored: dict[Path, bytes | None] | None = None,
    removed: set[Path] | None = None,
    manifest_overrides: dict[Path, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Inspect the live tree or project rollback bytes and package removals in memory."""
    root = Path(root)
    tree = _SkillsTree(
        root, staged=staged, overrides=overrides, restored=restored, removed=removed
    )
    directories = tree.discover()
    findings = [
        f"{destination / 'SKILL.md'}: missing regular SKILL.md file"
        for destination, payload in sorted(tree.staged.items())
        if not (payload / "SKILL.md").is_file()
    ]
    records: list[SkillRecord] = []
    by_leaf: dict[str, list[Path]] = {}
    by_declared: dict[str, list[Path]] = {}
    for directory in directories:
        skill_md = directory / "SKILL.md"
        leaf = directory.name.casefold()
        try:
            record = _read_skill(directory, tree)
        except PersonalError as error:
            findings.append(str(error))
            by_leaf.setdefault(leaf, []).append(skill_md)
            continue
        records.append(record)
        by_leaf.setdefault(leaf, []).append(skill_md)
        by_declared.setdefault(record.name.casefold(), []).append(skill_md)
    for label, groups in (
        ("directory name", by_leaf),
        ("frontmatter name", by_declared),
    ):
        for name, paths in sorted(groups.items()):
            if len(paths) > 1:
                listed = ", ".join(path.as_posix() for path in paths)
                findings.append(f"name collision: {label} {name!r} is used by {listed}")
    records.sort(key=lambda record: record.name)
    edges: list[ReferenceEdge] = []
    skill_md_by_name = {record.name: record.skill_md for record in records}
    edges_by_skill: dict[str, list[ReferenceEdge]] = {}
    from .evolve_replay import routing_check_findings

    entries: set[Path] = set()
    manifests = {
        _absolute(path): data for path, data in (manifest_overrides or {}).items()
    }
    referenced_by_personal: set[str] = set()
    known_hoa_catalog_names = _installed_hoa_catalog_names()
    for record in records:
        abs_dir = _absolute(record.dir)
        manifest_data = manifests.get(abs_dir)
        if manifest_data is None and tree.is_file(record.dir / MANIFEST_NAME):
            try:
                manifest_data = json.loads(tree.read_text(record.dir / MANIFEST_NAME))
            except (PersonalError, ValueError):
                manifest_data = None
        if isinstance(manifest_data, dict):
            base_refs = manifest_data.get("base_refs")
            if isinstance(base_refs, list):
                referenced_by_personal.update(
                    item for item in base_refs if isinstance(item, str)
                )
            snapshots = manifest_data.get("snapshots")
            if isinstance(snapshots, list):
                for snap in snapshots:
                    if not isinstance(snap, dict):
                        continue
                    siblings = snap.get("siblings")
                    if isinstance(siblings, dict):
                        referenced_by_personal.update(
                            k for k in siblings if isinstance(k, str)
                        )
                    state = snap.get("state")
                    if isinstance(state, dict) and isinstance(
                        state.get("base_refs"), list
                    ):
                        referenced_by_personal.update(
                            item for item in state["base_refs"] if isinstance(item, str)
                        )
    abs_root = _absolute(root)
    targeted_dirs: set[Path] = set()
    if staged:
        targeted_dirs.update(_absolute(path) for path in staged)
    for mapping in (overrides, restored):
        if not mapping:
            continue
        for path in mapping:
            abs_path = _absolute(path)
            if abs_path.is_relative_to(abs_root):
                rel_parts = abs_path.relative_to(abs_root).parts
                if rel_parts:
                    targeted_dirs.add(abs_root / rel_parts[0])
    managed_dirs = {
        _absolute(record.dir)
        for record in records
        if _is_hoa_managed(
            record,
            tree,
            personal=personal,
            referenced_by_personal=referenced_by_personal,
            targeted_dirs=targeted_dirs,
            manifest_overrides=manifests,
            known_catalog=known_hoa_catalog_names,
        )
    }
    scan_errors: list[str] = []
    deferred_by_skill: dict[str, list[str]] = {}
    for record in records:
        hoa_managed = _absolute(record.dir) in managed_dirs
        findings.extend(_frontmatter_findings(record, hoa_managed=hoa_managed))
        if (personal and record.dir.name in personal) or tree.is_file(
            record.dir / MANIFEST_NAME
        ):
            entries.add(_absolute(record.dir))
            findings.extend(
                routing_check_findings(
                    tree, record, manifests.get(_absolute(record.dir))
                )
            )
        try:
            skill_edges, edge_findings = _reference_edges(record, tree)
        except PersonalError as error:
            scan_errors.append(str(error))
            deferred_by_skill.setdefault(record.name, []).append(str(error))
            if hoa_managed:
                findings.append(str(error))
            continue
        edges.extend(skill_edges)
        edges_by_skill.setdefault(record.name, []).extend(skill_edges)
        if hoa_managed:
            findings.extend(edge_findings)
        else:
            non_missing = [
                f
                for f in edge_findings
                if not f.startswith("missing sibling dependency:")
            ]
            scan_errors.extend(non_missing)
            if edge_findings:
                deferred_by_skill.setdefault(record.name, []).extend(edge_findings)
    if entries:
        findings.extend(_one_level_findings(edges, entries))
    managed_names = {
        record.name for record in records if _absolute(record.dir) in managed_dirs
    }
    # Compute full HOA-reachable closure once so both deferred third-party edge
    # checks and SCC cycle detection enforce fail-closed checks on any third-party
    # skill reachable from an HOA-managed skill while ignoring unrelated third-party graphs.
    reachable: set[str] = set(managed_names)
    frontier = list(managed_names)
    while frontier:
        current_name = frontier.pop()
        for edge in edges_by_skill.get(current_name, ()):
            if edge.target_name not in reachable:
                reachable.add(edge.target_name)
                frontier.append(edge.target_name)
    if deferred_by_skill:
        for name in sorted(reachable & deferred_by_skill.keys()):
            findings.extend(deferred_by_skill[name])
    findings.extend(
        _cycle_findings(
            edges_by_skill,
            skill_md_by_name,
            managed_names=managed_names,
            reachable_names=reachable,
        )
    )
    unique_findings = list(dict.fromkeys(findings))
    return {
        "root": str(root),
        "skills": [
            {
                "name": record.name,
                "path": record.rel_dir,
                "hidden": record.hidden,
                "codex_allow_implicit": record.codex_allow_implicit,
                "description_chars": len(record.description),
            }
            for record in records
        ],
        "references": [
            {
                "source": edge.source.relative_to(root).as_posix(),
                "line": edge.line,
                "ref": edge.text,
                "target": edge.target_name,
                "lexical": str(edge.lexical),
                "physical": str(edge.physical),
                "status": edge.status,
            }
            for edge in edges
        ],
        "findings": unique_findings,
        "scan_errors": scan_errors,
    }


def check_skills_root(
    root: Path,
    *,
    overrides: dict[Path, str] | None = None,
    staged: dict[Path, Path] | None = None,
    personal: set[str] | None = None,
    restored: dict[Path, bytes | None] | None = None,
    removed: set[Path] | None = None,
    manifest_overrides: dict[Path, dict[str, Any]] | None = None,
) -> list[str]:
    return list(
        inspect_root(
            root,
            overrides=overrides,
            staged=staged,
            personal=personal,
            restored=restored,
            removed=removed,
            manifest_overrides=manifest_overrides,
        )["findings"]
    )


def _check_host(host: str) -> None:
    if host not in HOSTS:
        raise PersonalError(
            f"unknown host {host!r}; expected one of {', '.join(HOSTS)}"
        )


def _host_skill_dirs(
    tree: _SkillsTree, host: str, *, catalog: bool = False
) -> list[Path]:
    if catalog:
        return tree.discover(max_depth=2, stop_at_skill=True)
    if host == "pi":
        return tree.discover(stop_at_skill=True)
    if host == "codex":
        return tree.discover()
    return tree.discover(max_depth=1)


def host_skill_dirs(
    root: Path, host: str, *, catalog: bool | None = None
) -> list[Path]:
    """List discovered packages, regardless of their model visibility."""
    _check_host(host)
    tree = _SkillsTree(root)
    if catalog is None:
        catalog = tree.real_root == Path(__file__).resolve().parents[3] / "skills"
    return _host_skill_dirs(tree, host, catalog=catalog)


def _host_model_visible(
    frontmatter: dict[str, Any], host: str, *, codex_allow_implicit: bool | None
) -> bool:
    if host == "codex":
        return codex_allow_implicit is not False
    if host == "opencode":
        metadata = frontmatter.get("metadata")
        if isinstance(metadata, dict) and metadata.get("opencode/autoinvoke") is False:
            return False
    return not _is_hidden(frontmatter)


def host_model_visible(
    skill_dir: Path,
    host: str,
    *,
    frontmatter: dict[str, Any] | None = None,
) -> bool:
    _check_host(host)
    if frontmatter is None:
        _data, _raw, _body = split_frontmatter(
            read_text_file(skill_dir / "SKILL.md"), skill_dir / "SKILL.md"
        )
        frontmatter = _data
    policy, _error = (
        read_openai_policy(skill_dir / "agents" / "openai.yaml")
        if host == "codex"
        else (None, None)
    )
    return _host_model_visible(frontmatter, host, codex_allow_implicit=policy)


def host_visible_names(
    root: Path, host: str, *, catalog: bool | None = None
) -> list[str]:
    names: list[str] = []
    for directory in host_skill_dirs(root, host, catalog=catalog):
        try:
            frontmatter, _raw, _body = split_frontmatter(
                read_text_file(directory / "SKILL.md"), directory / "SKILL.md"
            )
        except PersonalError:
            continue
        if host_model_visible(directory, host, frontmatter=frontmatter):
            declared = frontmatter.get("name")
            names.append(declared if isinstance(declared, str) else directory.name)
    return sorted(names)


def visible_footprint(
    root: Path, *, host: str | None = None, catalog: bool | None = None
) -> dict[str, int]:
    total = 0
    visible_count = 0
    description_chars = 0
    name_chars = 0
    if host is not None:
        directories = host_skill_dirs(root, host, catalog=catalog)
    elif catalog:
        directories = _SkillsTree(root).discover(max_depth=2, stop_at_skill=True)
    else:
        directories = discover_skill_dirs(root)
    for directory in directories:
        try:
            frontmatter, _raw, _body = split_frontmatter(
                read_text_file(directory / "SKILL.md"), directory / "SKILL.md"
            )
        except PersonalError:
            continue
        total += 1
        if host is None:
            visible = frontmatter.get(HIDDEN_KEY) is not True
        else:
            visible = host_model_visible(directory, host, frontmatter=frontmatter)
        if not visible:
            continue
        visible_count += 1
        description = frontmatter.get("description")
        if isinstance(description, str):
            description_chars += len(description)
        name = frontmatter.get("name")
        if isinstance(name, str):
            name_chars += len(name)
    return {
        "skills": total,
        "visible_skills": visible_count,
        "hidden_skills": total - visible_count,
        "visible_description_chars": description_chars,
        "visible_name_chars": name_chars,
        "estimated_visible_tokens": (description_chars + 3) // 4,
    }


def trigger_terms(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9_-]{2,}", text.lower())
    return {word for word in words if word not in STOP_WORDS}


def extract_trigger_terms(skill_text: str) -> set[str]:
    raw = normalize_newlines(skill_text)
    frontmatter, _fm, body = split_frontmatter(raw, Path("<skill>"))
    description = frontmatter.get("description")
    parts = []
    if isinstance(description, str):
        template = ENTRY_DESCRIPTION_RE.fullmatch(description)
        parts.append(template.group(1) if template else description)
    body = HTML_COMMENT_RE.sub("", body)
    for heading in ("Triggers", "When to Use"):
        section = section_body(body, heading)
        if section:
            parts.append(section)
    return trigger_terms(HTML_COMMENT_RE.sub("", "\n".join(parts)))


def prompt_matches_terms(prompt: str, terms: set[str]) -> bool:
    return not terms.isdisjoint(trigger_terms(prompt))


def prompt_matches_skill(skill_dir: Path, prompt: str) -> bool:
    text = read_text_file(skill_dir / "SKILL.md")
    return prompt_matches_terms(prompt, extract_trigger_terms(text))
