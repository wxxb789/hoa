"""Load curated external skill dependencies and install/inspect them via `npx skills`."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_DATA_MANIFEST = Path(__file__).resolve().parents[1] / "data" / "external-skills.yaml"

# Strict safe token regexes preventing Windows `npx.CMD` / `cmd.exe` metacharacter injection.
_SAFE_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SAFE_INSTALL_SOURCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_SAFE_AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Universal agents from upstream `vercel-labs/skills` (`docs/agents.md`):
# project path `.agents/skills`, global path `~/.agents/skills`.
_UNIVERSAL_AGENTS: tuple[str, ...] = (
    "amp",
    "antigravity-cli",
    "autohand-code",
    "augment",
    "cline",
    "codestudio",
    "codex",
    "command-code",
    "crush",
    "cursor",
    "deepagents",
    "devin",
    "dexto",
    "droid",
    "firebender",
    "fx",
    "gemini-cli",
    "github-copilot",
    "goose",
    "grok",
    "junie",
    "kilo",
    "kimchi",
    "kimi-code-cli",
    "kiro-cli",
    "loaf",
    "mcpjam",
    "minimax-code",
    "mistral-vibe",
    "mux",
    "opencode",
    "openhands",
    "pi",
    "pochi",
    "posit-assistant",
    "qoder",
    "qoder-cn",
    "qwen-code",
    "reasonix",
    "roo",
    "rovodev",
    "sarvam-code",
    "tabnine-cli",
    "warp",
    "windsurf",
    "zcode",
    "zed",
    "zencoder",
    "zenflow",
)

# Canonical `npx skills add -a <agent>` identifiers mapped to (global_subpath, project_subpath).
# `None` means the upstream runtime does not support global installs (project-only).
# Strictly aligned with upstream `vercel-labs/skills` (`docs/agents.md`).
AGENT_SKILL_DIRS: dict[str, tuple[str | None, str]] = {
    **{agent_id: (".agents/skills", ".agents/skills") for agent_id in _UNIVERSAL_AGENTS},
    "adal": (".adal/skills", ".adal/skills"),
    "aider-desk": (".aider-desk/skills", ".aider-desk/skills"),
    "antigravity": (".gemini/config/skills", ".agents/skills"),
    "astrbot": (".astrbot/data/skills", "data/skills"),
    "bob": (".bob/skills", ".bob/skills"),
    "claude-code": (".claude/skills", ".claude/skills"),
    "codearts-agent": (".codeartsdoer/skills", ".codeartsdoer/skills"),
    "codebuddy": (".codebuddy/skills", ".codebuddy/skills"),
    "codemaker": (".codemaker/skills", ".codemaker/skills"),
    "continue": (".continue/skills", ".continue/skills"),
    "cortex": (".snowflake/cortex/skills", ".agents/skills"),
    "eve": (None, "agent/skills"),
    "forgecode": (".agents/skills", ".forge/skills"),
    "hermes-agent": (".hermes/skills", ".agents/skills"),
    "inference-sh": (".inferencesh/skills", ".inferencesh/skills"),
    "jazz": (".agents/skills", ".jazz/skills"),
    "kode": (".kode/skills", ".kode/skills"),
    "lingma": (".lingma/skills", ".lingma/skills"),
    "moxby": (".moxby/skills", ".moxby/skills"),
    "neovate": (".neovate/skills", ".neovate/skills"),
    "ona": (".ona/skills", ".agents/skills"),
    "openclaw": (".openclaw/skills", ".agents/skills"),
    "promptscript": (None, ".agents/skills"),
    "replit": (None, ".agents/skills"),
    "terramind": (".terramind/skills", ".terramind/skills"),
    "tinycloud": (".tinycloud/skills", ".tinycloud/skills"),
    "trae": (".trae/skills", ".trae/skills"),
    "trae-cn": (".trae-cn/skills", ".trae/skills"),
    "universal": (".config/agents/skills", ".agents/skills"),
}

_DEFAULT_SKILL_SUBDIRS: tuple[str, str] = (".agents/skills", ".agents/skills")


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


def resolve_manifest_path(manifest: Path | None = None) -> Path:
    """Resolve external-skills.yaml: explicit --manifest override, else bundled package data."""
    if manifest is not None:
        if not manifest.is_file():
            raise ValueError(f"manifest not found: {manifest}")
        return manifest

    if _DATA_MANIFEST.is_file():
        return _DATA_MANIFEST

    raise ValueError(
        f"bundled external-skills.yaml not found at {_DATA_MANIFEST}"
    )


def load_sources(manifest: Path | None = None) -> list[ExternalSource]:
    """Parse external-skills.yaml into structured ExternalSource entries."""
    path = resolve_manifest_path(manifest)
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


def validate_agent_id(agent: str | None) -> str | None:
    """Validate `--agent` against the upstream `vercel-labs/skills` canonical table."""
    if agent is None:
        return None
    cleaned = agent.strip().lower()
    if not cleaned:
        return None
    if not _SAFE_AGENT_ID_RE.match(cleaned) or cleaned not in AGENT_SKILL_DIRS:
        supported = ", ".join(sorted(AGENT_SKILL_DIRS))
        raise ValueError(
            f"unsupported agent {agent!r}; must be a canonical `npx skills` agent ID "
            f"(supported: {supported})"
        )
    return cleaned


def build_npx_skills_add_argv(
    install_source: str,
    skill_names: list[str] | tuple[str, ...],
    *,
    agent: str | None = None,
    global_install: bool = True,
    yes: bool = True,
) -> list[str]:
    """Single shared `npx skills add` argv builder with strict token validation."""
    clean_source = install_source.strip()
    if not _SAFE_INSTALL_SOURCE_RE.match(clean_source) or ".." in clean_source.split("/"):
        raise ValueError(f"invalid install_source token: {install_source!r}")
    leaf_names = sorted({Path(str(name)).name for name in skill_names})
    if not leaf_names:
        return []
    for name in leaf_names:
        if not _SAFE_SKILL_NAME_RE.match(name):
            raise ValueError(f"invalid skill name token: {name!r}")
    norm_agent = validate_agent_id(agent)
    if norm_agent and global_install and AGENT_SKILL_DIRS[norm_agent][0] is None:
        raise ValueError(
            f"agent {norm_agent!r} only supports project-local installs (pass --project)"
        )
    cmd = ["npx", "skills", "add", clean_source]
    if global_install:
        cmd.append("-g")
    if norm_agent:
        cmd.extend(["-a", norm_agent])
    for name in leaf_names:
        cmd.extend(["-s", name])
    if yes:
        cmd.append("-y")
    return cmd


def build_install_argv(
    source: ExternalSource,
    *,
    agent: str | None = None,
    global_install: bool = True,
    yes: bool = True,
) -> list[str]:
    """Build the deterministic `npx skills add` argv list for one source."""
    return build_npx_skills_add_argv(
        source.install_source,
        [skill.name for skill in source.included],
        agent=agent,
        global_install=global_install,
        yes=yes,
    )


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

    norm_agent = validate_agent_id(agent)
    base = (home or Path.home()).expanduser() if global_install else (cwd or Path.cwd())
    if norm_agent is None:
        global_rel, project_rel = _DEFAULT_SKILL_SUBDIRS
    else:
        global_rel, project_rel = AGENT_SKILL_DIRS[norm_agent]
    rel = global_rel if global_install else project_rel
    if rel is None:
        raise ValueError(
            f"agent {norm_agent!r} only supports project-local skills directories (pass --project)"
        )
    return (base / rel).resolve()


def _is_skill_installed(skills_dir: Path, skill_name: str) -> bool:
    candidate = skills_dir / skill_name
    return (candidate / "SKILL.md").is_file()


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
    json_output: bool = False,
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
        # Keep stdout strictly reserved for JSON when `--json` is requested.
        proc = subprocess.run(
            exec_argv,
            check=False,
            stdout=sys.stderr if json_output else None,
        )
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
