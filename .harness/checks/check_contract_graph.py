"""Check the composition contract declared by custom skills.

Every skill must declare `metadata.kind` (controller, stage, mechanism, entry)
plus optional comma-separated `metadata.consumes` / `metadata.produces` artifact
names. The graph is valid only when every consumed artifact has exactly one
producer (or is registered external), every producer is unambiguous, and every
produced artifact is consumed by some skill or listed under `terminal:` in the
registry with a one-line reason. A hidden skill (`disable-model-invocation:
true`) is never a routing target, so it must not be a `must_pick`. A visible
mechanism must be named in another skill's SKILL.md or Markdown references.

Usage:
    uv run python .harness/checks/check_contract_graph.py          # exit 1 on violations
    uv run python .harness/checks/check_contract_graph.py --list   # print the graph
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

# A read-only check must not create an import cache beside the parser.
sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
from lib import skill_metadata as sm, skill_paths
from lib.result import CheckContext, CheckResult

ROOT = HARNESS_DIR.parent
REGISTRY = Path(".harness") / "contract_graph_registry.yaml"
TRIGGER_CASES = Path("evals") / "trigger-cases.json"
MAX_CONTROLLER_LINES = 120
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class Skill:
    name: str
    path: str
    kind: str | None
    consumes: tuple[str, ...]
    produces: tuple[str, ...]
    hidden: bool = False


@dataclass(frozen=True)
class Result:
    skills: tuple[Skill, ...]
    artifacts: frozenset[str]
    violations: tuple[str, ...]


def _artifacts(value: str) -> tuple[str, ...]:
    """Split a comma-separated artifact list, keeping declaration order."""
    return tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))


def _load_skills(ctx: CheckContext) -> tuple[Skill, ...]:
    skills = []
    for skill_md in skill_paths.skill_manifests(ctx.skill_dirs()):
        parsed = ctx.get_frontmatter(skill_md)
        parsed.require_catalog()
        contract = parsed.require_contract()
        kind = contract["kind"].strip() if "kind" in contract else None
        skills.append(Skill(
            name=skill_md.parent.name,
            path=skill_md.relative_to(ctx.root).as_posix(),
            kind=kind,
            consumes=_artifacts(contract.get("consumes", "")),
            produces=_artifacts(contract.get("produces", "")),
            hidden=parsed.hidden,
        ))
    return tuple(skills)


def _registry(root: Path) -> tuple[frozenset[str], frozenset[str], dict[str, str]]:
    path = root / REGISTRY
    if not path.is_file():
        return frozenset(), frozenset(), {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a YAML mapping")

    def names(key: str) -> tuple[str, ...]:
        value = data.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{path}: {key} must be a list of names")
        return tuple(dict.fromkeys(item.strip() for item in value if item.strip()))

    terminal_data = data.get("terminal", {})
    if not isinstance(terminal_data, dict):
        raise ValueError(f"{path}: terminal must be a mapping of artifact: reason")
    terminal = {}
    for artifact, reason in terminal_data.items():
        if not isinstance(artifact, str) or not artifact.strip():
            raise ValueError(f"{path}: terminal artifact names must be non-empty strings")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{path}: terminal.{artifact} needs a one-line reason")
        if "\n" in reason or "\r" in reason:
            raise ValueError(f"{path}: terminal.{artifact} reason must be one line")
        terminal[artifact.strip()] = reason.strip()

    return frozenset(names("external")), frozenset(names("shared")), terminal


def _trigger_cases(root: Path) -> tuple[tuple[str, tuple[str, ...]], ...]:
    path = root / TRIGGER_CASES
    if not path.is_file():
        return ()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error}") from error
    cases = data.get("cases", []) if isinstance(data, dict) else []
    if not isinstance(cases, list):
        raise ValueError(f"{path}: cases must be a list")
    parsed = []
    for index, case in enumerate(cases):
        picks = case.get("must_pick", []) if isinstance(case, dict) else []
        if not isinstance(picks, list):
            raise ValueError(f"{path}: must_pick must be a list in case {index}")
        parsed.append((str(case.get("id", index)), tuple(str(pick) for pick in picks)))
    return tuple(parsed)


def analyze(root: Path | None = None, *, ctx: CheckContext | None = None) -> Result:
    if ctx is None:
        ctx = CheckContext(ROOT if root is None else root)
    root = ctx.root
    skills = _load_skills(ctx)
    external, shared, terminal = _registry(root)
    cases = _trigger_cases(root)
    by_name = {skill.name: skill for skill in skills}
    violations: list[str] = []

    visible_mechanisms = {skill.name for skill in skills
                          if skill.kind == "mechanism" and not skill.hidden}
    referenced = set()
    for skill in skills:
        skill_md = root / skill.path
        candidates = visible_mechanisms - {skill.name} - referenced
        if not candidates:
            continue
        referenced.update(candidates.intersection(SKILL_NAME.findall(ctx.get_frontmatter(skill_md).text)))
        for document in skill_paths.reference_documents(skill_md.parent):
            referenced.update(candidates.intersection(
                SKILL_NAME.findall(document.read_text(encoding="utf-8"))))

    produced: dict[str, list[str]] = {}
    for skill in skills:
        for artifact in skill.produces:
            produced.setdefault(artifact, []).append(skill.name)

    for skill in skills:
        if skill.kind is None:
            violations.append(f"{skill.path}: R7: skill does not declare kind")
        if skill.kind is not None and skill.kind not in sm.KINDS:
            violations.append(f"{skill.path}: R1: invalid kind {skill.kind!r}; "
                              f"expected one of {', '.join(sm.KINDS)}")
        if skill.kind is None and (skill.consumes or skill.produces):
            violations.append(f"{skill.path}: R2: consumes/produces declared without kind")

        known = set(produced) | external
        for artifact in skill.consumes:
            if artifact not in known:
                violations.append(f"{skill.path}: R3: consumed artifact {artifact!r} is neither "
                                  f"produced by a skill nor registered external")

        if skill.kind == "mechanism":
            if skill.name in visible_mechanisms and skill.name not in referenced:
                violations.append(f"{skill.path}: R11: visible mechanism {skill.name!r} "
                                  "is not named or linked by another skill")
            for case_id, must_pick in cases:
                if skill.name in must_pick:
                    violations.append(f"{skill.path}: R4: mechanism is a must_pick in "
                                      f"trigger case {case_id!r}")

        if skill.hidden:
            for case_id, must_pick in cases:
                if skill.name in must_pick:
                    violations.append(f"{skill.path}: R10: hidden skill is a must_pick in "
                                      f"trigger case {case_id!r}")

        if skill.kind == "controller":
            if "chain-plan" not in skill.produces:
                violations.append(f"{skill.path}: R5: controller must produce 'chain-plan'")
            for artifact in skill.produces:
                if artifact != "chain-plan":
                    violations.append(f"{skill.path}: R5: controller produces {artifact!r} "
                                      f"in addition to 'chain-plan'")
            line_count = len(ctx.get_frontmatter(root / skill.path).text.splitlines())
            if line_count > MAX_CONTROLLER_LINES:
                violations.append(f"{skill.path}: R8: controller SKILL.md is "
                                  f"{line_count} lines; cap is {MAX_CONTROLLER_LINES}")

    for artifact, producers in produced.items():
        if len(producers) > 1 and artifact not in shared:
            violations.append(f"{by_name[producers[1]].path}: R6: artifact {artifact!r} "
                              f"produced by multiple skills: {', '.join(producers)}")

    consumed = {artifact for skill in skills for artifact in skill.consumes}
    for artifact, producers in produced.items():
        if artifact in consumed or artifact in terminal or artifact in external:
            continue
        violations.append(f"{by_name[producers[0]].path}: R9: artifact {artifact!r} produced "
                          f"by {', '.join(repr(name) for name in producers)} is neither "
                          f"consumed by a skill nor registered under terminal:")

    artifacts = frozenset(produced) | external | {
        artifact for skill in skills for artifact in skill.consumes}
    return Result(skills=skills, artifacts=artifacts, violations=tuple(sorted(violations)))


def _shown(values: tuple[str, ...]) -> str:
    return ",".join(values) if values else "-"


def run(ctx: CheckContext) -> CheckResult:
    try:
        result = analyze(ctx=ctx)
    except ValueError as error:
        return CheckResult("FAIL", f"check_contract_graph: {error}")
    if result.violations:
        return CheckResult(
            "FAIL",
            f"contract graph: {len(result.violations)} violation(s)",
            result.violations,
        )
    return CheckResult(
        "PASS",
        f"contract graph: {len(result.skills)} skills, {len(result.artifacts)} artifacts, ok",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="print the contract graph")
    parser.add_argument("--root", type=Path, default=ROOT,
                        help="repository root (defaults to parent of .harness/)")
    args = parser.parse_args(argv)

    try:
        result = analyze(args.root)
    except ValueError as error:
        print(f"check_contract_graph: {error}", file=sys.stderr)
        return 1

    if args.list:
        for skill in result.skills:
            if skill.kind is not None:
                print(f"{skill.name} → {skill.kind} → "
                      f"{_shown(skill.consumes)} → {_shown(skill.produces)}")
        return 0
    if result.violations:
        for violation in result.violations:
            print(violation)
        return 1
    print(f"contract graph: {len(result.skills)} skills, "
          f"{len(result.artifacts)} artifacts, ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
