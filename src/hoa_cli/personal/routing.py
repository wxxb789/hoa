"""Host discovery, visibility, and deterministic routing for Personal skills."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..proposal_record import validate_examples
from . import HOSTS
from .skill_tree import _SkillsTree
from .skillfile import (
    MANIFEST_NAME,
    PersonalError,
    read_openai_policy,
    read_text_file,
    section_body,
    split_frontmatter,
)

HIDDEN_KEY = "disable-model-invocation"
VISIBLE_DESCRIPTION_MAX = 350
HIDDEN_DESCRIPTION_MAX = 1024
CONDITION_RE = re.compile(
    r"^- When the request matches (.+): Read \.\./([a-z0-9-]+)/SKILL\.md\b", re.M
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
    body: str
    description: str
    hidden: bool
    codex_allow_implicit: bool | None
    codex_policy_error: str | None


def _is_hidden(frontmatter: dict[str, Any]) -> bool:
    return frontmatter.get(HIDDEN_KEY) is True


def read_skill(skill_dir: Path, tree: _SkillsTree) -> SkillRecord:
    skill_md = skill_dir / "SKILL.md"
    raw = tree.read_text(skill_md)
    frontmatter, _, body = split_frontmatter(raw, skill_md)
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
        body=body,
        description=description,
        hidden=_is_hidden(frontmatter),
        codex_allow_implicit=policy,
        codex_policy_error=policy_error,
    )


def visibility_findings(record: SkillRecord) -> list[str]:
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
        path = skill_dir / "SKILL.md"
        frontmatter, _, _ = split_frontmatter(read_text_file(path), path)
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
        directories = _SkillsTree(root).discover()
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
    frontmatter, _, body = split_frontmatter(skill_text, Path("<skill>"))
    return _trigger_terms(frontmatter.get("description"), body)


def _trigger_terms(description: object, body: str) -> set[str]:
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


def _visible(record: SkillRecord, host: str) -> bool:
    return _host_model_visible(
        record.frontmatter, host, codex_allow_implicit=record.codex_allow_implicit
    )


def _route_arm(
    tree: _SkillsTree, prompts: list[str]
) -> tuple[
    dict[str, list[str]], dict[str, list[dict[str, list[str]]]], dict[str, list[str]]
]:
    visibility = {}
    matches = {}
    discovered = {}
    compiled = {}
    prompt_terms = [trigger_terms(prompt) for prompt in prompts]
    for host in HOSTS:
        visibility[host] = visible = []
        matches[host] = cases = [{} for _ in prompts]
        discovered[host] = []
        if not tree.root.exists() and not tree.staged:
            continue
        directories = _host_skill_dirs(tree, host)
        discovered[host] = [
            directory.relative_to(tree.root).as_posix() for directory in directories
        ]
        for directory in directories:
            if directory not in compiled:
                record = read_skill(directory, tree)
                terms = None
                conditions = []
                if tree.is_file(directory / MANIFEST_NAME):
                    terms = _trigger_terms(record.description, record.body)
                    conditions = [
                        (trigger_terms(condition), capability)
                        for condition, capability in CONDITION_RE.findall(
                            section_body(record.body, "Conditional Capabilities") or ""
                        )
                    ]
                compiled[directory] = record, terms, conditions
            record, terms, conditions = compiled[directory]
            if not _visible(record, host):
                continue
            visible.append(record.name)
            if terms:
                for case, words in zip(cases, prompt_terms, strict=True):
                    if not words.isdisjoint(terms):
                        case[record.name] = [
                            capability
                            for condition, capability in conditions
                            if not words.isdisjoint(condition)
                        ]
        visible.sort()
    return visibility, matches, discovered


def paired_replay(
    record: dict[str, Any], name: str, baseline: _SkillsTree, candidate: _SkillsTree
) -> dict[str, Any]:
    cases = [*record["positive_examples"], *record["hard_negatives"]]
    prompts = [case["prompt"] for case in cases]
    old_visible, old_cases, old_discovered = _route_arm(baseline, prompts)
    new_visible, new_cases, new_discovered = _route_arm(candidate, prompts)
    retiring = record.get("action") == "retire"
    output = []
    failures = []
    for host in HOSTS:
        if (
            retiring
            and [path for path in old_discovered[host] if path != name]
            != new_discovered[host]
        ):
            failures.append(
                f"{host}: retirement changes discovery of another skill or leaves an active alias"
            )
        for index, (case, old, new) in enumerate(
            zip(cases, old_cases[host], new_cases[host], strict=True)
        ):
            positive = case["expected_match"]
            baseline_match, candidate_match = name in old, name in new
            expected = positive and not retiring
            if candidate_match != expected or (
                retiring and positive and not baseline_match
            ):
                kind = "positive" if positive else "hard negative"
                failures.append(f"{host}: {kind} routing failed for {case['prompt']!r}")
            if {k: v for k, v in old.items() if k != name} != {
                k: v for k, v in new.items() if k != name
            }:
                failures.append(
                    f"{host}: unrelated route changed for {case['prompt']!r}"
                )
            output.append(
                {
                    "host": host,
                    "case": index,
                    "prompt": case["prompt"],
                    "expected_match": expected,
                    "baseline_match": baseline_match,
                    "candidate_match": candidate_match,
                    "baseline": old,
                    "candidate": new,
                }
            )
    if failures:
        raise PersonalError("routing replay failed: " + "; ".join(failures))
    return {
        "kind": "deterministic-routing",
        "model_behavior_evaluated": False,
        "baseline_visible": old_visible,
        "candidate_visible": new_visible,
        "cases": output,
    }


def routing_check_findings(
    tree: _SkillsTree, record: SkillRecord, manifest: dict[str, Any]
) -> list[str]:
    """Enforce promoted replay cases during normal personal composition checks."""
    path = tree.payload(record.dir / MANIFEST_NAME)
    active = manifest.get("active_proposals", [])
    receipts = manifest.get("proposal_adoptions", [])
    if not isinstance(receipts, list) or not isinstance(active, list):
        return [f"{path}: invalid proposal receipts or active proposals"]
    findings = []
    terms = None
    for receipt in receipts:
        if not isinstance(receipt, dict):
            return [f"{path}: invalid proposal receipt"]
        if (
            receipt.get("action") != "promote_to_check"
            or receipt.get("record_sha256") not in active
        ):
            continue
        label = (
            f"{record.skill_md}: promoted routing check {receipt.get('proposal_id')!r}"
        )
        check = receipt.get("routing_check")
        if not isinstance(check, dict):
            findings.append(f"{label}: missing routing check")
            continue
        if terms is None:
            terms = _trigger_terms(record.description, record.body)
        try:
            for key, expected in (
                ("positive_examples", True),
                ("hard_negatives", False),
            ):
                for case in validate_examples(
                    check.get(key), where=f"{label}.{key}", expected=expected
                ):
                    matches = prompt_matches_terms(case["prompt"], terms)
                    for host in HOSTS:
                        discovered = (
                            host in ("pi", "codex") or record.dir.parent == tree.root
                        )
                        actual = discovered and _visible(record, host) and matches
                        if actual != expected:
                            findings.append(
                                f"{label}: {host} {key} failed for {case['prompt']!r}"
                            )
        except PersonalError as error:
            findings.append(str(error))
    return findings
