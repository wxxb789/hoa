"""Graph, closure, visibility, and host-discovery checks for personal skill roots."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .skillfile import (
    MANIFEST_NAME,
    SNAPSHOT_DIR,
    PersonalError,
    normalize_newlines,
    read_openai_policy,
    read_text_file,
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
HOSTS = ("claude", "omp", "pi", "codex")
HIDDEN_KEY = "disable-model-invocation"
VISIBLE_DESCRIPTION_MAX = 350
HIDDEN_DESCRIPTION_MAX = 1024
SKIP_DIR_NAMES = frozenset({"node_modules", "__pycache__", "tests", SNAPSHOT_DIR})
SKIP_RELATIVE_PARTS = frozenset({"references", "scripts", "assets", "tests"})
REFERENCE_RE = re.compile(
    r"(?<![\w./-])((?:\.\./)+)([A-Za-z0-9][A-Za-z0-9._-]*)/([^\s)\]`'\"#]*)"
)
STOP_WORDS = frozenset(
    """
    the and for not use when with this that from into your you are any all its it's one two
    via per but than then them they their what which who how why can only also more most must
    should would will out off own same each other such skill skills agent agents user users
    asked request requests work task tasks a an to of in on or is be as at by it if do does
    """.split()
)


@dataclass(frozen=True)
class SkillRecord:
    name: str
    dir: Path
    skill_md: Path
    rel_dir: str
    frontmatter: dict[str, Any]
    body: str
    raw: str
    description: str
    hidden: bool
    codex_allow_implicit: bool | None


def _is_hidden(frontmatter: dict[str, Any]) -> bool:
    return frontmatter.get(HIDDEN_KEY) is True


def discover_skill_dirs(root: Path) -> list[Path]:
    root = Path(root)
    if not root.is_dir():
        raise PersonalError(f"{root}: missing skills root")
    found: list[Path] = []
    visited = {os.path.normcase(os.path.realpath(root))}
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if (
                name.startswith(".")
                or name in SKIP_DIR_NAMES
                or name in SKIP_RELATIVE_PARTS
            ):
                continue
            if not entry.is_dir(follow_symlinks=True):
                continue
            child = directory / name
            real = os.path.normcase(os.path.realpath(child))
            if real in visited:
                continue
            visited.add(real)
            if (child / "SKILL.md").is_file():
                found.append(child)
            stack.append(child)
    unique: list[Path] = []
    seen: set[str] = set()
    for package in found:
        key = os.path.normcase(str(package.resolve()))
        if key not in seen:
            seen.add(key)
            unique.append(package)
    return sorted(unique, key=lambda path: (path.name, path.as_posix()))


def _override_for(overrides: dict[Path, str] | None, path: Path) -> str | None:
    if not overrides:
        return None
    for key, value in overrides.items():
        if key.resolve() == path.resolve():
            return value
    return None


def read_skill(
    skill_dir: Path,
    *,
    root: Path,
    overrides: dict[Path, str] | None = None,
) -> SkillRecord:
    skill_md = skill_dir / "SKILL.md"
    override = _override_for(overrides, skill_md)
    raw = override if override is not None else read_text_file(skill_md)
    raw_lf = normalize_newlines(raw)
    frontmatter, _, body = split_frontmatter(raw_lf, skill_md)
    description = frontmatter.get("description")
    description = description if isinstance(description, str) else ""
    policy, _ = read_openai_policy(skill_dir / "agents" / "openai.yaml")
    return SkillRecord(
        name=str(frontmatter.get("name") or skill_dir.name),
        dir=skill_dir,
        skill_md=skill_md,
        rel_dir=skill_dir.relative_to(root).as_posix(),
        frontmatter=frontmatter,
        body=body,
        raw=raw_lf,
        description=description,
        hidden=_is_hidden(frontmatter),
        codex_allow_implicit=policy,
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
        findings.append(f"{skill_md}: metadata.version is retired; use metadata.revision")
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


def _visibility_findings(
    skill_dir: Path, skill_md: Path, frontmatter: dict[str, Any]
) -> list[str]:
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
    sidecar = skill_dir / "agents" / "openai.yaml"
    policy, policy_error = read_openai_policy(sidecar)
    if policy_error is not None:
        findings.append(policy_error)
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
    skill_md: Path, frontmatter: dict[str, Any]
) -> list[str]:
    findings: list[str] = []
    name = frontmatter.get("name")
    if not isinstance(name, str) or not name.strip():
        findings.append(f"{skill_md}: name must be a non-empty string")
    elif name.strip() != skill_md.parent.name:
        findings.append(
            f"{skill_md}: name {name!r} does not match directory {skill_md.parent.name!r}"
        )
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        findings.append(f"{skill_md}: description must be a non-empty string")
    else:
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
    findings.extend(_metadata_findings(skill_md, frontmatter))
    findings.extend(_visibility_findings(skill_md.parent, skill_md, frontmatter))
    return findings


def _clean_token(token: str) -> str:
    if token.endswith("..."):
        token = token[:-3]
    while token and token[-1] in ".,;:":
        if token.endswith("..") and (len(token) == 2 or token[-3] == "/"):
            break
        token = token[:-1]
    return token


def content_hash_dir(directory: Path) -> str:
    digest = hashlib.sha256()
    if not directory.is_dir():
        return ""
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(directory)
        if any(
            part in SKIP_DIR_NAMES or part.startswith(".")
            for part in rel.parts
        ) or rel.as_posix() == MANIFEST_NAME:
            continue
        digest.update(rel.as_posix().encode("utf-8") + b"\0")
        digest.update(
            path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n") + b"\0"
        )
    return digest.hexdigest()


@dataclass(frozen=True)
class ReferenceEdge:
    source_skill: str
    source: Path
    line: int
    text: str
    target_name: str
    lexical: Path
    physical: Path
    lexical_exists: bool
    physical_exists: bool
    status: str


def _skill_files(
    skill_dir: Path, root: Path, overrides: dict[Path, str] | None
) -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    skill_md = skill_dir / "SKILL.md"
    override = _override_for(overrides, skill_md)
    raw = normalize_newlines(override if override is not None else read_text_file(skill_md))
    files.append((skill_md, raw))
    references = skill_dir / "references"
    if references.is_dir():
        for path in sorted(references.rglob("*.md")):
            if path.is_file():
                over = _override_for(overrides, path)
                text = normalize_newlines(over if over is not None else read_text_file(path))
                files.append((path, text))
    return files


def _reference_edges(
    record: SkillRecord,
    root: Path,
    skill_names: set[str],
    overrides: dict[Path, str] | None,
) -> tuple[list[ReferenceEdge], list[str]]:
    edges: list[ReferenceEdge] = []
    findings: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    lexical_base = Path(os.path.abspath(record.dir))
    physical_base = Path(os.path.realpath(record.dir))
    for source, text in _skill_files(record.dir, root, overrides):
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
                lexical = Path(os.path.normpath(os.path.join(source.parent, token)))
                physical = Path(
                    os.path.normpath(os.path.join(os.path.realpath(source.parent), token))
                )
                if ups < depth + 1:
                    continue
                if ups > depth + 1:
                    findings.append(
                        f"{source}:{number}: {token} escapes host skills root "
                        f"(lexical {lexical})"
                    )
                    continue
                key = (source.as_posix(), name, token)
                if key in seen:
                    continue
                seen.add(key)
                lexical_exists = lexical.exists()
                physical_exists = physical.exists()
                if lexical_exists and physical_exists:
                    if os.path.realpath(lexical) == os.path.realpath(physical):
                        status = "ok"
                    else:
                        lexical_sibling = lexical_base.parent / name
                        physical_sibling = physical_base.parent / name
                        if (
                            content_hash_dir(lexical_sibling)
                            and content_hash_dir(lexical_sibling)
                            == content_hash_dir(physical_sibling)
                        ):
                            status = "ok-identical"
                        else:
                            status = "diverged"
                elif lexical_exists:
                    status = "lexical-only"
                elif physical_exists:
                    status = "physical-only"
                else:
                    status = "missing"
                edge = ReferenceEdge(
                    source_skill=record.name,
                    source=source,
                    line=number,
                    text=token,
                    target_name=name,
                    lexical=lexical,
                    physical=physical,
                    lexical_exists=lexical_exists,
                    physical_exists=physical_exists,
                    status=status,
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


def _cycle_findings(
    edges_by_skill: dict[str, list[ReferenceEdge]],
    skill_md_by_name: dict[str, Path],
) -> list[str]:
    adjacency: dict[str, set[str]] = {name: set() for name in skill_md_by_name}
    for skill, edges in edges_by_skill.items():
        for edge in edges:
            if edge.target_name in adjacency:
                adjacency[skill].add(edge.target_name)
    cycles: dict[tuple[str, ...], str] = {}
    visiting: list[str] = []
    visited_global: set[str] = set()

    def dfs(node: str, visited_here: set[str]) -> None:
        visiting.append(node)
        visited_here.add(node)
        for nxt in sorted(adjacency.get(node, ())):
            if nxt in visited_here:
                start = visiting.index(nxt)
                core = visiting[start:]
                rotations = [tuple(core[i:] + core[:i]) for i in range(len(core))]
                canonical = min(rotations)
                if canonical not in cycles:
                    cycle = list(canonical) + [canonical[0]]
                    locations = "; ".join(
                        f"{name}: {skill_md_by_name[name].as_posix()}"
                        for name in canonical
                    )
                    cycles[canonical] = (
                        "reference cycle: "
                        + " -> ".join(cycle)
                        + f" ({locations})"
                    )
            elif nxt not in visited_global:
                dfs(nxt, visited_here)
        visiting.pop()
        visited_here.remove(node)
        visited_global.add(node)

    for name in sorted(adjacency):
        if name not in visited_global:
            dfs(name, set())
    return [cycles[key] for key in sorted(cycles)]


def inspect_root(
    root: Path,
    *,
    overrides: dict[Path, str] | None = None,
) -> dict[str, Any]:
    root = Path(root)
    directories = discover_skill_dirs(root)
    findings: list[str] = []
    records: list[SkillRecord] = []
    by_leaf: dict[str, list[Path]] = {}
    by_declared: dict[str, list[Path]] = {}
    for directory in directories:
        skill_md = directory / "SKILL.md"
        leaf = directory.name
        try:
            record = read_skill(directory, root=root, overrides=overrides)
        except PersonalError as error:
            findings.append(str(error))
            by_leaf.setdefault(leaf, []).append(skill_md)
            continue
        records.append(record)
        by_leaf.setdefault(leaf, []).append(skill_md)
        by_declared.setdefault(record.name, []).append(skill_md)
    for label, groups in (("directory name", by_leaf), ("frontmatter name", by_declared)):
        for name, paths in sorted(groups.items()):
            if len(paths) > 1:
                listed = ", ".join(path.as_posix() for path in paths)
                findings.append(
                    f"name collision: {label} {name!r} is used by {listed}"
                )
    records.sort(key=lambda record: record.name)
    edges: list[ReferenceEdge] = []
    skill_names = {record.name for record in records}
    skill_md_by_name = {record.name: record.skill_md for record in records}
    edges_by_skill: dict[str, list[ReferenceEdge]] = {}
    for record in records:
        findings.extend(_frontmatter_findings(record.skill_md, record.frontmatter))
        skill_edges, edge_findings = _reference_edges(
            record, root, skill_names, overrides
        )
        edges.extend(skill_edges)
        edges_by_skill[record.name] = skill_edges
        findings.extend(edge_findings)
    findings.extend(_cycle_findings(edges_by_skill, skill_md_by_name))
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
    }


def check_skills_root(
    root: Path, *, overrides: dict[Path, str] | None = None
) -> list[str]:
    return list(inspect_root(root, overrides=overrides)["findings"])


def host_model_visible(
    skill_dir: Path,
    host: str,
    *,
    frontmatter: dict[str, Any] | None = None,
) -> bool:
    if host not in HOSTS:
        raise PersonalError(f"unknown host {host!r}; expected one of {', '.join(HOSTS)}")
    if frontmatter is None:
        _data, _raw, _body = split_frontmatter(
            read_text_file(skill_dir / "SKILL.md"), skill_dir / "SKILL.md"
        )
        frontmatter = _data
    if host in ("claude", "omp", "pi"):
        return frontmatter.get(HIDDEN_KEY) is not True
    policy, _error = read_openai_policy(skill_dir / "agents" / "openai.yaml")
    return policy is not False


def host_visible_names(root: Path, host: str) -> list[str]:
    names: list[str] = []
    for directory in discover_skill_dirs(root):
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


def visible_footprint(root: Path, *, host: str | None = None) -> dict[str, int]:
    total = 0
    visible_count = 0
    description_chars = 0
    name_chars = 0
    for directory in discover_skill_dirs(root):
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


def extract_trigger_terms(skill_text: str, extra_text: str = "") -> set[str]:
    raw = normalize_newlines(skill_text)
    frontmatter, _fm, body = split_frontmatter(raw, Path("<skill>"))
    description = frontmatter.get("description")
    parts = [description if isinstance(description, str) else ""]
    for heading in ("Triggers", "When to Use"):
        match = re.search(
            rf"^##[ \t]+{re.escape(heading)}[ \t]*\n(.*?)(?=^##[ \t]|\Z)",
            body,
            re.MULTILINE | re.DOTALL,
        )
        if match:
            parts.append(match.group(1))
    parts.append(extra_text)
    return trigger_terms("\n".join(parts))


def prompt_matches_terms(prompt: str, terms: set[str]) -> bool:
    prompt_terms = trigger_terms(prompt)
    if not terms or not prompt_terms:
        return False
    return bool(terms & prompt_terms)


def prompt_matches_skill(skill_dir: Path, prompt: str, extra_text: str = "") -> bool:
    text = read_text_file(skill_dir / "SKILL.md")
    return prompt_matches_terms(prompt, extract_trigger_terms(text, extra_text))
