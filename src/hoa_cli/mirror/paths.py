"""Resolve ``artifacts_dir`` using HOA's workspace_paths convention without .harness imports."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from ..config import ConfigError, find_stem_file, read_config

DEFAULT_TEMPLATES = {
    "scratch_root": "{xdg_cache}/hoa/scratch/{repo}/{slug}",
    "artifacts_dir": "{scratch}/artifacts",
}
ENV_KEYS = {
    "scratch_root": "HOA_SCRATCH_ROOT",
    "artifacts_dir": "HOA_ARTIFACTS_DIR",
}
_SLUG_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def sanitize_slug(raw: str) -> str:
    cleaned = _SLUG_SAFE_RE.sub("-", raw.strip()).strip("-.")
    return cleaned or "default"


def _env_home(env: dict) -> Path:
    home = env.get("HOME", "").strip()
    if home:
        return Path(home)
    profile = env.get("USERPROFILE", "").strip()
    if profile:
        return Path(profile)
    return Path.home()


def _expand_user(raw: str, env: dict) -> Path:
    if raw == "~":
        return _env_home(env)
    if raw.startswith(("~/", "~\\")):
        return _env_home(env) / raw[2:]
    return Path(raw).expanduser()


def _xdg_config_home(env: dict) -> Path:
    xdg = env.get("XDG_CONFIG_HOME", "").strip()
    return _expand_user(xdg, env) if xdg else _env_home(env) / ".config"


def _xdg_cache_home(env: dict) -> Path:
    xdg = env.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return _expand_user(xdg, env)
    if os.name == "nt":
        local = env.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local) / "cache"
    return _env_home(env) / ".cache"


def _xdg_state_home(env: dict) -> Path:
    xdg = env.get("XDG_STATE_HOME", "").strip()
    return _expand_user(xdg, env) if xdg else _env_home(env) / ".local" / "state"


def _os_temp(env: dict) -> Path:
    for var in ("TMPDIR", "TEMP", "TMP"):
        value = env.get(var, "").strip()
        if value:
            return Path(value)
    return Path(tempfile.gettempdir())


def _workspace_config(env: dict) -> dict[str, str]:
    config_dir = _xdg_config_home(env) / "hoa"
    try:
        path = find_stem_file(config_dir, "workspace")
        if path is None:
            return {}
        return read_config(path)
    except ConfigError as exc:
        raise ValueError(str(exc)) from exc


def _resolve_raw(
    key: str, *, flag: str | None, env: dict, config: dict[str, str]
) -> str:
    if flag is not None and flag.strip():
        return flag.strip()
    env_var = ENV_KEYS[key]
    value = env.get(env_var, "").strip()
    if value:
        return value
    value = config.get(key, "").strip()
    if value:
        return value
    return DEFAULT_TEMPLATES[key]


def _expand(template: str, variables: dict[str, str]) -> Path:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise ValueError(
                f"unknown workspace template variable {{{name}}} in {template!r}"
            )
        return variables[name]

    expanded = _PLACEHOLDER_RE.sub(replace, template)
    return Path(expanded).expanduser().resolve()


def resolve_artifacts_dir(
    *,
    bundle: str,
    flag: str | None = None,
    repo: Path | None = None,
    env: dict | None = None,
) -> Path:
    env_map = dict(os.environ if env is None else env)
    repo_path = (repo or Path.cwd()).expanduser().resolve()
    config = _workspace_config(env_map)
    if (
        env_map.get("XDG_CACHE_HOME", "").strip()
        and "scratch_root" in config
        and not env_map.get("HOA_SCRATCH_ROOT", "").strip()
    ):
        # An explicit XDG_CACHE_HOME selects the portable cache-root layout rather than a
        # machine-specific scratch_root override (tests and isolated runs rely on this).
        config = {key: value for key, value in config.items() if key != "scratch_root"}
    variables = {
        "repo": sanitize_slug(repo_path.name),
        "slug": sanitize_slug(bundle),
        "repo_parent": str(repo_path.parent),
        "os_temp": str(_os_temp(env_map)),
        "xdg_cache": str(_xdg_cache_home(env_map)),
        "xdg_state": str(_xdg_state_home(env_map)),
    }
    scratch_template = _resolve_raw(
        "scratch_root", flag=None, env=env_map, config=config
    )
    scratch = _expand(scratch_template, variables)
    variables["scratch"] = str(scratch)
    artifacts_template = _resolve_raw(
        "artifacts_dir", flag=flag, env=env_map, config=config
    )
    resolved = _expand(artifacts_template, variables)
    if resolved == repo_path or repo_path in resolved.parents:
        raise ValueError(
            f"artifacts_dir resolves inside the git working tree ({resolved}); "
            "configure HOA_ARTIFACTS_DIR or hoa/workspace.toml to a path outside the repository"
        )
    if any(part == ".tmp-artifacts" for part in resolved.parts):
        raise ValueError(
            f"artifacts_dir must not use repo-internal .tmp-artifacts ({resolved}); "
            "use the configured artifacts_dir outside the working tree"
        )
    return resolved
