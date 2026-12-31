"""omp CLI route for gdd's shared runner."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import agent_run
import skill_config
from agent_run import Route, flags, fold_message_events, message_succeeded

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace


_OPT_OUT_VALUES = frozenset({"all", "on", "true", "1", "with-skills"})
_OPT_IN_NO_SKILLS = frozenset({"none", "off", "false", "0", "no-skills"})
_SAFE_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*$", re.DOTALL | re.MULTILINE)
_HIDDEN_RE = re.compile(
    r"^(?:disable-model-invocation|disableModelInvocation|hide):[ \t]*(?:true|True|TRUE)[ \t]*(?:#.*)?$",
    re.MULTILINE,
)


def _parse_stage_skills_config(raw: str | None) -> tuple[bool | None, dict[str, list[str]]]:
    """Parse GDD_OMP_STAGE_SKILLS into (opt_out_no_skills, {stage: [skill_specs]}).

    Supported values:
    - "all" | "on" | "true" | "1" | "with-skills": opt out of --no-skills
    - "none" | "off" | "false" | "0" | "no-skills": enforce --no-skills only
    - JSON mapping: '{"simplify": "my-simplify", "review": ["/path/to/SKILL.md"]}'
    - Comma-separated mapping: 'simplify=my-simplify,review=/path/to/SKILL.md'
    """
    if not raw or not raw.strip():
        return None, {}
    cleaned = raw.strip()
    low = cleaned.lower()
    if low in _OPT_OUT_VALUES:
        return True, {}
    if low in _OPT_IN_NO_SKILLS:
        return False, {}
    stage_map: dict[str, list[str]] = {}
    if cleaned.startswith("{"):
        try:
            parsed = json.loads(cleaned)
        except ValueError:
            return None, {}
        if isinstance(parsed, dict):
            for stage_key, val in parsed.items():
                key = str(stage_key).strip().lower()
                if isinstance(val, str) and val.strip():
                    stage_map[key] = [val.strip()]
                elif isinstance(val, list):
                    items = [str(v).strip() for v in val if isinstance(v, str) and str(v).strip()]
                    if items:
                        stage_map[key] = items
        return None, stage_map
    for part in cleaned.split(","):
        item = part.strip()
        if not item or "=" not in item:
            continue
        stage_key, spec = item.split("=", 1)
        key, val = stage_key.strip().lower(), spec.strip()
        if key and val:
            stage_map.setdefault(key, []).append(val)
    return None, stage_map


def _find_skill_in_root(resolved_root: Path, skill_name: str) -> str | None:
    """Resolve a literal skill name under a flat or category-grouped skills root (no glob)."""
    flat = resolved_root / skill_name / "SKILL.md"
    if flat.is_file():
        return str(flat)
    try:
        children = sorted(p for p in resolved_root.iterdir() if p.is_dir())
    except OSError:
        return None
    for category_dir in children:
        candidate = category_dir / skill_name / "SKILL.md"
        if candidate.is_file():
            return str(candidate)
    return None


def _resolve_skill_path(spec: str) -> str | None:
    """Resolve a skill file path, skill directory, or literal skill name safely to an existing path."""
    cleaned = spec.strip()
    if not cleaned:
        return None
    direct = Path(os.path.expanduser(cleaned))
    if direct.is_file():
        return str(direct.resolve())
    if direct.is_dir():
        skill_md = direct / "SKILL.md"
        if skill_md.is_file():
            return str(skill_md.resolve())
    if any(ch in cleaned for ch in "*?[]"):
        return None
    if _SAFE_SKILL_NAME_RE.fullmatch(cleaned) and cleaned not in (".", ".."):
        roots: list[Path] = []
        try:
            roots.append(agent_run.skills_root())
        except Exception:
            pass
        home = Path(os.path.expanduser("~"))
        roots.extend((home / ".agents" / "skills", home / ".omp" / "agent" / "skills"))
        seen: set[Path] = set()
        for root in roots:
            if not root.is_dir():
                continue
            try:
                resolved_root = root.resolve()
            except OSError:
                continue
            if resolved_root in seen:
                continue
            seen.add(resolved_root)
            if found := _find_skill_in_root(resolved_root, cleaned):
                return found
            parent_root = resolved_root.parent
            if parent_root != resolved_root and parent_root.is_dir():
                if found := _find_skill_in_root(parent_root, cleaned):
                    return found
    return None


def _is_hidden_skill(skill_md: str) -> bool:
    """Whether OMP keeps this skill out of the worker's listing, going by its frontmatter."""
    head = _FRONTMATTER_RE.match(Path(skill_md).read_text(encoding="utf-8-sig", errors="replace"))
    return bool(head and _HIDDEN_RE.search(head.group(1)))


def _stage_skill_flags(args: Namespace, extra: list[str]) -> list[str]:
    stage = (getattr(args, "stage", None) or "").strip().lower()
    with_skills = bool(getattr(args, "with_skills", False))
    requested_cli = [s for s in (getattr(args, "skill", None) or ()) if isinstance(s, str) and s.strip()]
    if any(tok in ("--no-skills", "--skill") or tok.startswith("--skill=") for tok in extra):
        return []
    if not stage and not requested_cli:
        return []

    try:
        cfg_raw = skill_config.resolve("gdd", "GDD_OMP_STAGE_SKILLS", default=None, allow_repo=False)
    except skill_config.ConfigError:
        cfg_raw = None
    cfg_opt_out, stage_map = _parse_stage_skills_config(cfg_raw)

    if with_skills or (cfg_opt_out is True and not requested_cli):
        return []

    requested = list(requested_cli)
    if not requested and stage:
        requested = list(stage_map.get(stage, ()))
        if len(requested) == 1 and requested[0].lower() in _OPT_OUT_VALUES:
            return []
        if len(requested) == 1 and requested[0].lower() in _OPT_IN_NO_SKILLS:
            requested = []

    resolved_skills: list[str] = []
    for spec in requested:
        resolved = _resolve_skill_path(spec)
        if resolved:
            if resolved not in resolved_skills:
                resolved_skills.append(resolved)
        else:
            print(
                f"gdd (omp route): warning: requested skill {spec!r} not found; falling back cleanly",
                file=sys.stderr,
            )

    out = ["--no-skills"]
    for skill_path in resolved_skills:
        out.extend(["--skill", skill_path])
    return out


def omp_argv(args: Namespace, extra: list[str]) -> list[str]:
    skill_flags = _stage_skill_flags(args, extra)
    # A hidden skill passed with --skill is loaded but never listed, so attach its text to the prompt.
    attached = [f"@{path}" for flag, path in zip(skill_flags, skill_flags[1:])
                if flag == "--skill" and _is_hidden_skill(path)]
    return ["-p", "--mode=json", "--approval-mode", "yolo",
            *flags(("--model", args.model), ("--thinking", args.thinking), ("-r", args.resume),
                   ("--profile", args.profile)),
            *skill_flags, *extra, *attached]


ROUTE = Route("omp", "argv", omp_argv, fold_message_events, "the last assistant message_end stopReason",
              message_succeeded, legacy=("backend", "profile"))
