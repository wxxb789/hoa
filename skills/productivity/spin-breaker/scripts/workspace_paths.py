#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Resolve HOA's configurable 4-way non-tracked workspace paths (temp, scratch, artifacts, worktree, state).

Resolution order (matching scripts/skill_config.py):
    CLI flag -> environment variable -> $XDG_CONFIG_HOME/hoa/workspace.{toml,json,yaml,yml}
    (fallback ~/.config/hoa/workspace.toml) -> portable OS/XDG default.

Zero hardcoded personal paths or drive letters.

Usage:
    uv run scripts/workspace_paths.py --repo . --slug my-task
    uv run scripts/workspace_paths.py --repo . --slug my-task --explain
    uv run scripts/workspace_paths.py --repo . --slug my-task --key artifacts
    uv run scripts/workspace_paths.py --repo . --slug my-task --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import skill_config

CONFIG_DIR_NAME = "hoa"
CONFIG_STEM = "workspace"
CONFIG_FILE_NAME = "workspace.toml"

DEFAULT_TEMPLATES: dict[str, str] = {
    "temp_root": "{os_temp}/hoa/{repo}",
    "scratch_root": "{xdg_cache}/hoa/scratch/{repo}/{slug}",
    "artifacts_dir": "{scratch}/artifacts",
    "worktree_root": "{repo_parent}/.wt/{repo}/{slug}",
    "state_root": "{xdg_state}/hoa/gdd",
    "repo_internal_forbidden": ".tmp,tmp,temp,.scratch,scratch,.context,.tmp-artifacts,.claude/worktrees",
}

ENV_KEYS: dict[str, str] = {
    "temp_root": "HOA_TEMP_ROOT",
    "scratch_root": "HOA_SCRATCH_ROOT",
    "artifacts_dir": "HOA_ARTIFACTS_DIR",
    "worktree_root": "HOA_WORKTREE_ROOT",
    "state_root": "HOA_STATE_ROOT",
    "repo_internal_forbidden": "HOA_REPO_INTERNAL_FORBIDDEN",
}

SHORT_KEY_TO_CONFIG: dict[str, str] = {
    "temp": "temp_root",
    "scratch": "scratch_root",
    "artifacts": "artifacts_dir",
    "worktree": "worktree_root",
    "state": "state_root",
}

_SLUG_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True)
class PathResolution:
    """One resolved workspace path with provenance."""

    key: str
    value: str
    template: str
    source: str
    detail: str | None


def sanitize_slug(raw: str) -> str:
    """Normalize a task/PR slug into a safe single path segment."""
    cleaned = _SLUG_SAFE_RE.sub("-", raw.strip()).strip("-.")
    if not cleaned:
        return "default"
    return cleaned


def _env_home(env: Mapping[str, str]) -> Path:
    home = env.get("HOME", "").strip()
    if home:
        return Path(home)
    profile = env.get("USERPROFILE", "").strip()
    if profile:
        return Path(profile)
    return Path.home()


def _expand_user(raw: str, env: Mapping[str, str]) -> Path:
    if raw == "~":
        return _env_home(env)
    if raw.startswith(("~/", "~\\")):
        return _env_home(env) / raw[2:]
    return Path(raw).expanduser()


def workspace_config_path(*, root: Path | str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Return `$XDG_CONFIG_HOME/hoa/workspace.{toml,json,yaml,yml}` (defaulting to `workspace.toml`)."""
    env_map = os.environ if env is None else env
    if root is not None:
        base = _expand_user(os.fspath(root), env_map)
    else:
        xdg = env_map.get("XDG_CONFIG_HOME", "").strip()
        base = _expand_user(xdg, env_map) if xdg else _env_home(env_map) / ".config"
    return skill_config.stem_path(base / CONFIG_DIR_NAME, CONFIG_STEM)


def _default_xdg_cache(env: Mapping[str, str]) -> Path:
    xdg = env.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return _expand_user(xdg, env)
    if os.name == "nt":
        local_app_data = env.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            return Path(local_app_data) / "cache"
    return _env_home(env) / ".cache"


def _default_xdg_state(env: Mapping[str, str]) -> Path:
    xdg = env.get("XDG_STATE_HOME", "").strip()
    if xdg:
        return _expand_user(xdg, env)
    if os.name == "nt":
        local_app_data = env.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            return Path(local_app_data) / "state"
    return _env_home(env) / ".local" / "state"


def _default_os_temp(env: Mapping[str, str]) -> Path:
    for var in ("TMPDIR", "TEMP", "TMP"):
        val = env.get(var, "").strip()
        if val:
            return Path(val)
    return Path(tempfile.gettempdir())


def _resolve_raw(
    config_key: str,
    *,
    flag: str | None = None,
    env: Mapping[str, str] | None = None,
    config_values: Mapping[str, str] | None = None,
    cfg_path: Path | None = None,
) -> tuple[str, str, str | None]:
    env_map = os.environ if env is None else env
    if flag is not None and flag.strip() != "":
        return flag.strip(), "flag", None
    env_var = ENV_KEYS[config_key]
    env_val = env_map.get(env_var, "").strip()
    if env_val:
        return env_val, "env", env_var
    if config_values and config_key in config_values and config_values[config_key].strip() != "":
        return config_values[config_key].strip(), "config", str(cfg_path) if cfg_path else None
    return DEFAULT_TEMPLATES[config_key], "default", None


def _expand_template(template: str, variables: Mapping[str, str]) -> str:
    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise ValueError(f"unknown template variable {{{name}}} in {template!r}")
        return variables[name]

    expanded = _PLACEHOLDER_RE.sub(_replace, template)
    return str(Path(expanded).expanduser())


def resolve_all(
    *,
    repo: Path | str = ".",
    slug: str = "default",
    flags: Mapping[str, str | None] | None = None,
    env: Mapping[str, str] | None = None,
    config_root: Path | str | None = None,
) -> dict[str, PathResolution]:
    """Resolve temp, scratch, artifacts, worktree, and state paths with provenance."""
    env_map = os.environ if env is None else env
    flag_map = flags or {}
    repo_path = Path(repo).expanduser().resolve()
    repo_name = sanitize_slug(repo_path.name)
    repo_parent = str(repo_path.parent)
    safe_slug = sanitize_slug(slug)

    cfg_path = workspace_config_path(root=config_root, env=env_map)
    config_values = skill_config.read_config(cfg_path)

    variables: dict[str, str] = {
        "repo": repo_name,
        "slug": safe_slug,
        "repo_parent": repo_parent,
        "os_temp": str(_default_os_temp(env_map)),
        "xdg_cache": str(_default_xdg_cache(env_map)),
        "xdg_state": str(_default_xdg_state(env_map)),
    }

    results: dict[str, PathResolution] = {}
    # Resolve scratch before artifacts so `{scratch}` is available to `artifacts_dir`.
    order = ("temp", "scratch", "artifacts", "worktree", "state")
    for short_key in order:
        cfg_key = SHORT_KEY_TO_CONFIG[short_key]
        template, source, detail = _resolve_raw(
            cfg_key,
            flag=flag_map.get(short_key) or flag_map.get(cfg_key),
            env=env_map,
            config_values=config_values,
            cfg_path=cfg_path,
        )
        resolved = _expand_template(template, variables)
        if short_key == "scratch":
            variables["scratch"] = resolved
        results[short_key] = PathResolution(
            key=short_key,
            value=resolved,
            template=template,
            source=source,
            detail=detail,
        )
    return results


def resolve_forbidden_paths(
    *,
    flag: str | None = None,
    env: Mapping[str, str] | None = None,
    config_root: Path | str | None = None,
) -> tuple[list[str], str, str | None]:
    """Return (forbidden_relative_paths, source, detail)."""
    env_map = os.environ if env is None else env
    cfg_path = workspace_config_path(root=config_root, env=env_map)
    config_values = skill_config.read_config(cfg_path)
    raw, source, detail = _resolve_raw(
        "repo_internal_forbidden",
        flag=flag,
        env=env_map,
        config_values=config_values,
        cfg_path=cfg_path,
    )
    items = [item.strip().strip("/\\") for item in raw.split(",") if item.strip().strip("/\\")]
    return items, source, detail


def _format_origin(res: PathResolution) -> str:
    if res.source == "env" and res.detail:
        return f"env:{res.detail}"
    if res.source == "config" and res.detail:
        return f"config:{res.detail}"
    return res.source


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Target repository directory (default: .)")
    parser.add_argument("--slug", default="default", help="Task or PR slug (default: default)")
    parser.add_argument("--config-root", default=None, help="Override XDG_CONFIG_HOME for testing/isolation")
    parser.add_argument("--temp-root", default=None, help="Override temp_root template")
    parser.add_argument("--scratch-root", default=None, help="Override scratch_root template")
    parser.add_argument("--artifacts-dir", default=None, help="Override artifacts_dir template")
    parser.add_argument("--worktree-root", default=None, help="Override worktree_root template")
    parser.add_argument("--state-root", default=None, help="Override state_root template")
    parser.add_argument(
        "--key",
        choices=("temp", "scratch", "artifacts", "worktree", "state"),
        default=None,
        help="Print only the single resolved path for this key",
    )
    parser.add_argument("--explain", action="store_true", help="Show provenance (flag/env/config/default)")
    parser.add_argument("--json", action="store_true", help="Emit JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    flags = {
        "temp": args.temp_root,
        "scratch": args.scratch_root,
        "artifacts": args.artifacts_dir,
        "worktree": args.worktree_root,
        "state": args.state_root,
    }
    try:
        resolved = resolve_all(
            repo=args.repo,
            slug=args.slug,
            flags=flags,
            config_root=args.config_root,
        )
    except (ValueError, skill_config.ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.key:
        res = resolved[args.key]
        if args.json:
            print(
                json.dumps(
                    {
                        "key": res.key,
                        "value": res.value,
                        "template": res.template,
                        "source": res.source,
                        "detail": res.detail,
                    },
                    indent=2,
                )
            )
        elif args.explain:
            print(f"{res.key}={res.value} ({_format_origin(res)})")
        else:
            print(res.value)
        return 0

    if args.json:
        payload = {
            k: {
                "value": v.value,
                "template": v.template,
                "source": v.source,
                "detail": v.detail,
            }
            for k, v in resolved.items()
        }
        print(json.dumps(payload, indent=2))
        return 0

    for k, v in resolved.items():
        if args.explain:
            print(f"{k}: {v.value}  [{_format_origin(v)}]")
        else:
            print(f"{k}: {v.value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
