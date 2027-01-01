"""Stage slots: skills the operator binds to gdd stages and hook points.

A binding only adds: `attach` appends each bound skill's SKILL.md to the stage prompt, which stays
as rendered. `check_slots` is pure (the caller supplies the skill finder), so the kernel's contract
check can call it; `goal_slots` gives it the operator's layers. Repository config cannot bind a
slot. Reference: references/stage-slots.md.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, cast

import agent_run
import skill_config
from skill_lookup import find_skill

STAGE_SLOTS = ("implement", "simplify", "apply", "review", "fix", "land-fix")
HOOK_SLOTS = ("pre_review", "pre_seal")

# One layer's bindings: a stage slot names one skill, a hook slot lists several.
type BindingTable = Mapping[str, str | list[str]]
type SlotReason = Literal[
    "config", "not_a_table", "unknown_slot", "not_a_skill_name", "skill_missing", "skill_unreadable"
]

_PREAMBLE = """\
## Stage slot skills

The operator bound these skills to this stage. Do what the stage instructions say and also what
these skills add. They never remove a step: where one disagrees with the stage instructions or the
owner notes (range, report-only or write mode, gates, stage result), those win. Resolve a skill's
relative paths from its `dir`.
"""
_HOOK_RULES = """\
Run a `pre_review` skill before your own review and a `pre_seal` skill last, and report what either
finds with your own results: in a review a blocking finding means `MUST_FIX`; in a fix run, fix it
or report `BLOCKED`.
"""
_CLOSING = "Finish as the stage instructions say, ending with the stage result they define.\n"


@dataclass(frozen=True)
class SlotProblem:
    """Why the bindings cannot hold; `key` is the exact offending key."""

    key: str
    reason: SlotReason
    detail: str
    source: str = ""  # the layer that holds the key: a config file, GDD_STAGES, run plan or --bind
    failure: Literal["contract_invalid"] = "contract_invalid"

    def refuse(self) -> int:
        """Print this problem as one JSON object on stderr; the refusal exit code."""
        print(json.dumps(asdict(self)), file=sys.stderr)
        return 3


@dataclass(frozen=True)
class SlotSkill:
    name: str
    path: Path  # its SKILL.md
    text: str


@dataclass(frozen=True)
class Slots:
    stages: Mapping[str, SlotSkill]
    hooks: Mapping[str, tuple[SlotSkill, ...]]

    def for_stage(self, stage: str) -> tuple[tuple[str, SlotSkill], ...]:
        """(slot, skill) for one agent run, in the order the run applies them.

        `stage` is the run's stage, or `land-fix` for a fix of a refused merge, which takes that
        slot's skill (else `fix`'s). `pre_seal` goes to every run that can be the last one before a
        seal: each review and each fix.
        """
        slot = "fix" if stage == "land-fix" and stage not in self.stages else stage
        pre_review = self.hooks.get("pre_review", ()) if stage == "review" else ()
        pre_seal = self.hooks.get("pre_seal", ()) if stage in ("review", "fix", "land-fix") else ()
        return (
            *(("pre_review", skill) for skill in pre_review),
            *(((slot, self.stages[slot]),) if slot in self.stages else ()),
            *(("pre_seal", skill) for skill in pre_seal),
        )


def table_problem(table: object, source: str = "") -> SlotProblem | None:
    """Why one layer's table is malformed, or None. `check_slots` looks the skills up."""
    if not isinstance(table, Mapping):
        return SlotProblem("stages", "not_a_table", f"{table!r} is not an object of slot bindings", source)
    for slot, value in table.items():
        key = f"stages.{slot}"
        if slot in HOOK_SLOTS:
            shape = "a non-empty list of skill names"
            valid = isinstance(value, list) and value and all(isinstance(item, str) and item for item in value)
        elif slot in STAGE_SLOTS:
            shape = "one skill name"
            valid = isinstance(value, str) and value
        else:
            known = ", ".join((*STAGE_SLOTS, *HOOK_SLOTS))
            detail = f"not a slot (no skill replaces gates or merge); the slots are {known}"
            return SlotProblem(key, "unknown_slot", detail, source)
        if not valid:
            return SlotProblem(key, "not_a_skill_name", f"{value!r} is not {shape}", source)
    return None


def _names(value: str | list[str]) -> list[str]:
    return [value] if isinstance(value, str) else value


def merge_tables(low: BindingTable, high: BindingTable) -> dict[str, str | list[str]]:
    """Two valid tables as one: `high` replaces a stage slot's skill and adds to a hook's list."""
    merged = {**low, **high}
    for hook in HOOK_SLOTS:
        if hook in low and hook in high:
            merged[hook] = list(dict.fromkeys([*_names(low[hook]), *_names(high[hook])]))
    return merged


def check_slots(
    layers: Sequence[tuple[str, object]], find: Callable[[str], SlotSkill | None]
) -> Slots | SlotProblem:
    """The bindings in force from `layers` ((source, table), lowest priority first), or why not.

    Pure: `find`, which returns an installed skill or None, is its only view of the machine.
    """
    merged: dict[str, str | list[str]] = {}
    named_by: dict[tuple[str, str], str] = {}
    for source, table in layers:
        if problem := table_problem(table, source):
            return problem
        valid = cast("BindingTable", table)
        merged = merge_tables(merged, valid)
        for slot, value in valid.items():
            named_by.update(((slot, name), source) for name in _names(value))
    found: dict[str, SlotSkill] = {}
    for slot, value in merged.items():
        for name in _names(value):
            if name in found:
                continue
            key, source = f"stages.{slot}", named_by[slot, name]
            try:
                skill = find(name)
            except (OSError, ValueError) as error:
                return SlotProblem(key, "skill_unreadable", f"skill {name!r}: {error}", source)
            if skill is None:
                detail = f"skill {name!r} is not installed in any skills root"
                return SlotProblem(key, "skill_missing", detail, source)
            found[name] = skill
    return Slots(
        stages={slot: found[value] for slot, value in merged.items() if isinstance(value, str)},
        hooks={
            slot: tuple(found[name] for name in dict.fromkeys(value))
            for slot, value in merged.items()
            if isinstance(value, list)
        },
    )


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object that names no key twice: the earlier binding would be dropped."""
    table: dict[str, object] = {}
    for key, value in pairs:
        if key in table:
            raise ValueError(f"duplicate key {key!r}")
        table[key] = value
    return table


def _json_table(text: str, source: str) -> object:
    try:
        return json.loads(text, object_pairs_hook=_unique_keys)
    except ValueError as error:
        raise ValueError(f"{source}: invalid JSON: {error}") from error


def _user_layer(repo: str) -> tuple[str, object] | None:
    """User config's `[gdd.stages]` table or `stages` JSON string, as one layer."""
    environ = {key: value for key, value in os.environ.items() if key != "GDD_STAGES"}
    # Reading with the repository root also refuses a binding in `<repo>/.hoa/skills.*`.
    scalar = skill_config.explain("gdd", "GDD_STAGES", env=environ, repo_root=repo, allow_repo=False)
    path = skill_config.find_stem_file(skill_config.hoa_config_dir(), skill_config.SKILLS_STEM)
    table = None
    if path is not None and path.suffix.lower() in (".toml", ".json"):
        text = path.read_text(encoding="utf-8-sig")
        data = tomllib.loads(text) if path.suffix.lower() == ".toml" else json.loads(text)
        table = data.get("gdd", {}).get("stages")
    if isinstance(table, dict):
        if scalar.value is not None:
            raise ValueError(f"{path}: stages is set both as a [gdd.stages] table and as a string")
        return str(path), table
    if scalar.value is None:
        return None
    return str(scalar.detail), _json_table(scalar.value, f"{scalar.detail}: stages")


def _bind_layer(bindings: Sequence[str]) -> dict[str, str | list[str]]:
    """`--bind SLOT=SKILL` values as one table. A stage slot named twice is a list, so refused."""
    table: dict[str, list[str]] = {}
    for item in bindings:
        slot, _, name = item.partition("=")
        table.setdefault(slot, []).append(name)
    return {
        slot: names if slot in HOOK_SLOTS or len(names) > 1 else names[0]
        for slot, names in table.items()
    }


def goal_slots(
    repo: str, plan: Mapping[str, object] | None = None, bindings: Sequence[str] = ()
) -> Slots | SlotProblem:
    """One goal's slots in `repo`, lowest priority first: user config, GDD_STAGES, run plan, --bind."""
    try:
        layers = [layer for layer in (_user_layer(repo),) if layer]
        if env := os.environ.get("GDD_STAGES"):
            layers.append(("GDD_STAGES", _json_table(env, "GDD_STAGES")))
        if plan and plan.get("stages") is not None:
            layers.append(("run plan", plan["stages"]))
        if bindings:
            layers.append(("--bind", _bind_layer(bindings)))
    except (OSError, ValueError) as error:  # skill_config.ConfigError is a ValueError
        return SlotProblem("stages", "config", str(error))
    return check_slots(layers, _installed)


def _installed(name: str) -> SlotSkill | None:
    path = find_skill(name, agent_run.skills_root())
    return None if path is None else SlotSkill(name, path, path.read_text(encoding="utf-8-sig"))


def attach(rendered: str, skills: Sequence[tuple[str, SlotSkill]]) -> str:
    """The stage prompt followed by each bound skill's SKILL.md; unchanged when none is bound."""
    if not skills:
        return rendered
    blocks = [
        f'<slot-skill slot="{slot}" name="{skill.name}" dir="{skill.path.parent}">\n'
        f"{skill.text.rstrip()}\n</slot-skill>\n"
        for slot, skill in skills
    ]
    head = rendered if rendered.endswith("\n") else rendered + "\n"
    rules = _PREAMBLE + (_HOOK_RULES if any(slot in HOOK_SLOTS for slot, _ in skills) else "")
    return "\n".join([head, rules, *blocks, _CLOSING])
