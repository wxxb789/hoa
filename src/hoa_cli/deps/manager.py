"""Load curated external skill dependencies and install/inspect them via `npx skills`."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_DATA_MANIFEST = Path(__file__).resolve().parents[1] / "data" / "external-skills.yaml"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

# Known agent skill directories matching `npx skills` conventions.
# Keys accept common runtime aliases; values are (global_subpath, project_subpath).
AGENT_SKILL_DIRS: dict[str, tuple[str, str]] = {
    "agents": (".agents/skills", ".agents/skills"),
    "default": (".agents/skills", ".agents/skills"),
    "claude-code": (".claude/skills", ".claude/skills"),
    "claude": (".claude/skills", ".claude/skills"),
    "codex": (".codex/skills", ".codex/skills"),
    "opencode": (".config/opencode/skills", ".opencode/skills"),
    "pi": (".pi/agent/skills", ".pi/skills"),
    "omp": (".omp/agent/skills", ".omp/skills"),
    "cursor": (".cursor/skills", ".cursor/skills"),
    "kimi-code": (".kimi/skills", ".kimi/skills"),
    "hermes": (".hermes/skills", ".hermes/skills"),
    "github-copilot": (".copilot/skills", ".github/skills"),
    "copilot": (".copilot/skills", ".github/skills"),
}

# Canonical `npx skills add -a <agent>` identifiers for shorthand aliases.
_AGENT_CLI_ALIAS: dict[str, str] = {
    "claude": "claude-code",
    "copilot": "github-copilot",
}


@dataclass(frozen=True)
class ExternalSkill:
    """One included external skill from a curated source."""

    source: str
    rel_path: str
    name: str
    reason: str


@dataclass(frozen=True)
class ExternalSource:
    """One upstream skill repository declared in external-skills.yaml."""

    name: str
    repo: str
    branch: str
    skill_root: str
    install_source: str
    group: str
    role: str
    used_by: tuple[str, ...]
    included: tuple[ExternalSkill, ...]
    excluded_count: int


def resolve_manifest_path(
    manifest: Path | None = None,
    *,
    cwd: Path | None = None,
) -> Path:
    """Resolve external-skills.yaml: explicit flag -> repo catalog/ -> bundled package data."""
    if manifest is not None:
        if not manifest.is_file():
            raise ValueError(f"manifest not found: {manifest}")
        return manifest

    base = (cwd or Path.cwd()).resolve()
    for candidate_root in (base, *base.parents):
        repo_manifest = candidate_root / "catalog" / "external-skills.yaml"
        if repo_manifest.is_file():
            return repo_manifest

    if _DATA_MANIFEST.is_file():
        return _DATA_MANIFEST

    raise ValueError(
        "external-skills.yaml not found in repository catalog/ or bundled package data"
    )


def load_sources(
    manifest: Path | None = None,
    *,
    cwd: Path | None = None,
) -> list[ExternalSource]:
    """Parse external-skills.yaml into structured ExternalSource entries."""
    path = resolve_manifest_path(manifest, cwd=cwd)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"invalid manifest root in {path}")
    sources_map = raw.get("sources")
    if not isinstance(sources_map, dict) or not sources_map:
        raise ValueError(f"manifest has no sources in {path}")

    out: list[ExternalSource] = []
    for name in sorted(sources_map):
        spec = sources_map[name]
        if not isinstance(spec, dict):
            continue
        include_raw = spec.get("include") or {}
        exclude_raw = spec.get("exclude") or {}
        if not isinstance(include_raw, dict):
            raise ValueError(f"sources.{name}.include must be a mapping")
        if not isinstance(exclude_raw, dict):
            raise ValueError(f"sources.{name}.exclude must be a mapping")

        included_skills = tuple(
            ExternalSkill(
                source=name,
                rel_path=str(rel),
                name=Path(str(rel)).name,
                reason=str(reason).strip(),
            )
            for rel, reason in sorted(include_raw.items())
        )
        used_by_raw = spec.get("used_by") or []
        used_by = (
            tuple(str(item).strip() for item in used_by_raw if str(item).strip())
            if isinstance(used_by_raw, list)
            else ()
        )
        out.append(
            ExternalSource(
                name=name,
                repo=str(spec.get("repo") or ""),
                branch=str(spec.get("branch") or "main"),
                skill_root=str(spec.get("skill_root") or "skills"),
                install_source=str(spec.get("install_source") or spec.get("repo") or ""),
                group=str(spec.get("group") or name),
                role=str(spec.get("role") or "").strip(),
                used_by=used_by,
                included=included_skills,
                excluded_count=len(exclude_raw),
            )
        )
    return out


def filter_sources(
    sources: list[ExternalSource],
    selected: list[str] | None = None,
    *,
    include_empty: bool = True,
) -> list[ExternalSource]:
    """Filter sources by name, raising ValueError on unknown source keys."""
    by_name = {src.name: src for src in sources}
    if selected:
        unknown = sorted(set(selected) - set(by_name))
        if unknown:
            known = ", ".join(sorted(by_name))
            raise ValueError(
                f"unknown source(s): {', '.join(unknown)} (known: {known})"
            )
        chosen = [by_name[name] for name in sorted(set(selected))]
    else:
        chosen = list(sources)
    if not include_empty:
        chosen = [src for src in chosen if src.included]
    return chosen


def normalize_agent_flag(agent: str | None) -> str | None:
    """Normalize shorthand agent names for `npx skills add -a <agent>`."""
    if agent is None:
        return None
    cleaned = agent.strip()
    if not cleaned:
        return None
    return _AGENT_CLI_ALIAS.get(cleaned.lower(), cleaned)


def build_install_argv(
    source: ExternalSource,
    *,
    agent: str | None = None,
    global_install: bool = True,
    yes: bool = True,
) -> list[str]:
    """Build the deterministic `npx skills add` argv list for one source."""
    leaf_names = sorted({skill.name for skill in source.included})
    if not leaf_names:
        return []
    cmd = ["npx", "skills", "add", source.install_source]
    if global_install:
        cmd.append("-g")
    norm_agent = normalize_agent_flag(agent)
    if norm_agent:
        cmd.extend(["-a", norm_agent])
    for name in leaf_names:
        cmd.extend(["-s", name])
    if yes:
        cmd.append("-y")
    return cmd


def format_command(argv: list[str]) -> str:
    """Render an argv list as a copy-pasteable shell command."""
    return " ".join(shlex.quote(part) for part in argv)


def resolve_skills_dir(
    *,
    agent: str | None = None,
    global_install: bool = True,
    cwd: Path | None = None,
    home: Path | None = None,
    skills_dir: Path | None = None,
) -> Path:
    """Resolve the target skills directory for status inspection."""
    if skills_dir is not None:
        return skills_dir.expanduser().resolve()

    base = (home or Path.home()).expanduser() if global_install else (cwd or Path.cwd())
    key = (agent or "default").strip().lower()
    if key in AGENT_SKILL_DIRS:
        global_rel, project_rel = AGENT_SKILL_DIRS[key]
        rel = global_rel if global_install else project_rel
        return (base / rel).resolve()

    # Unknown custom runtime name: follow standard ~/.<agent>/skills / .<agent>/skills layout.
    return (base / f".{key}" / "skills").resolve()


def _is_skill_installed(skills_dir: Path, skill_name: str) -> bool:
    candidate = skills_dir / skill_name
    return (candidate / "SKILL.md").is_file() or candidate.is_dir()


def compute_status(
    sources: list[ExternalSource],
    skills_dir: Path,
) -> list[dict[str, Any]]:
    """Inspect installed vs missing curated external skills in skills_dir."""
    report: list[dict[str, Any]] = []
    for src in sources:
        if not src.included:
            continue
        installed: list[str] = []
        missing: list[str] = []
        for skill in src.included:
            if _is_skill_installed(skills_dir, skill.name):
                installed.append(skill.name)
            else:
                missing.append(skill.name)
        report.append(
            {
                "source": src.name,
                "group": src.group,
                "repo": src.repo,
                "install_source": src.install_source,
                "used_by": list(src.used_by),
                "installed": sorted(installed),
                "missing": sorted(missing),
                "total": len(src.included),
            }
        )
    return report


def run_install(
    sources: list[ExternalSource],
    *,
    agent: str | None = None,
    global_install: bool = True,
    yes: bool = True,
    dry_run: bool = False,
) -> tuple[int, list[dict[str, Any]]]:
    """Execute (or print under dry_run) `npx skills add` for each selected source."""
    plan: list[tuple[ExternalSource, list[str]]] = []
    for src in sources:
        argv = build_install_argv(
            src, agent=agent, global_install=global_install, yes=yes
        )
        if argv:
            plan.append((src, argv))

    results: list[dict[str, Any]] = []
    if dry_run:
        for src, argv in plan:
            results.append(
                {
                    "source": src.name,
                    "group": src.group,
                    "skills": len(src.included),
                    "command": format_command(argv),
                    "argv": argv,
                    "status": "dry-run",
                }
            )
        return 0, results

    npx_exe = shutil.which("npx")
    if npx_exe is None:
        raise RuntimeError(
            "npx not found on PATH; install Node.js/npm or re-run with --dry-run to view commands"
        )

    overall_rc = 0
    for src, argv in plan:
        exec_argv = [npx_exe, *argv[1:]]
        proc = subprocess.run(exec_argv, check=False, creationflags=_NO_WINDOW)
        ok = proc.returncode == 0
        if not ok and overall_rc == 0:
            overall_rc = proc.returncode
        results.append(
            {
                "source": src.name,
                "group": src.group,
                "skills": len(src.included),
                "command": format_command(argv),
                "argv": argv,
                "returncode": proc.returncode,
                "status": "installed" if ok else "failed",
            }
        )
        if not ok:
            break
    return overall_rc, results
