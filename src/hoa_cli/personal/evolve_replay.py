"""Replay HOA routing against live and projected skills, not model behavior."""

from __future__ import annotations

from typing import Any

from . import HOSTS
from .compose_render import CONDITION_RE
from .graph import (
    SkillRecord,
    _host_model_visible,
    _host_skill_dirs,
    _read_skill,
    extract_trigger_terms,
    prompt_matches_terms,
    trigger_terms,
)
from .skill_tree import _SkillsTree
from .skillfile import (
    MANIFEST_NAME,
    PersonalError,
    load_manifest,
    section_body,
    split_frontmatter,
)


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
                record = _read_skill(directory, tree)
                terms = None
                conditions = []
                if tree.is_file(directory / MANIFEST_NAME):
                    terms = extract_trigger_terms(record.raw)
                    _, _, body = split_frontmatter(record.raw, record.skill_md)
                    conditions = [
                        (trigger_terms(condition), capability)
                        for condition, capability in CONDITION_RE.findall(
                            section_body(body, "Conditional Capabilities") or ""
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
    tree: _SkillsTree, record: SkillRecord, manifest: dict[str, Any] | None
) -> list[str]:
    """Enforce promoted replay cases during normal personal composition checks."""
    from .proposal import _validate_examples

    path = tree.payload(record.dir / MANIFEST_NAME)
    if manifest is None:
        if not path.is_file():
            return []
        try:
            manifest = load_manifest(path.parent)
        except PersonalError as error:
            return [str(error)]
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
            terms = extract_trigger_terms(record.raw)
        try:
            for key, expected in (
                ("positive_examples", True),
                ("hard_negatives", False),
            ):
                for case in _validate_examples(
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
