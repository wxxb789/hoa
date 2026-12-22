"""Resolve ``artifacts_dir`` using HOA's workspace_paths convention without .harness imports."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from subprocess import TimeoutExpired as _TimeoutExpired

from ..config import find_stem_file, read_config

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
    path = find_stem_file(_xdg_config_home(env) / "hoa", "workspace")
    return read_config(path) if path is not None else {}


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
    return Path(expanded).expanduser()


def _checkout_ancestor(path: Path) -> Path | None:
    return next(
        (
            parent
            for parent in (path, *path.parents)
            if os.path.lexists(parent / ".git")
        ),
        None,
    )


def _git_root(start: Path) -> Path | None:
    # Use Git's own worktree resolution; the marker also works without Git on PATH.
    try:
        result = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=5,
            check=False,
        )
    except FileNotFoundError:
        return _checkout_ancestor(start)
    except _TimeoutExpired as exc:
        raise ValueError(
            f"timed out resolving the git working tree for {start}"
        ) from exc
    if result.returncode == 0 and result.stdout.rstrip("\r\n"):
        return Path(result.stdout.rstrip("\r\n")).resolve()
    return _checkout_ancestor(start)


def _check_artifact_location(path: Path, repo_root: Path | None) -> None:
    if (repo_root is not None and path.is_relative_to(repo_root)) or _checkout_ancestor(
        path
    ) is not None:
        raise ValueError(
            f"artifact path resolves inside a git working tree ({path}); "
            "configure artifacts_dir to a path outside the repository"
        )
    if any(part.casefold() == ".tmp-artifacts" for part in path.parts):
        raise ValueError(
            f"artifact path must not use .tmp-artifacts ({path}); "
            "use the configured artifacts_dir outside the working tree"
        )


@dataclass(frozen=True, slots=True)
class BundlePaths:
    name: str
    directory: Path
    html_path: Path
    data_path: Path


def resolve_bundle_paths(
    *,
    bundle: str,
    flag: str | None = None,
    repo: Path | None = None,
    env: dict | None = None,
) -> BundlePaths:
    env_map = os.environ if env is None else env
    start = (repo or Path.cwd()).expanduser().resolve()
    repo_root = _git_root(start)
    repo_path = repo_root or start
    config = _workspace_config(env_map)
    safe_bundle = sanitize_slug(bundle)
    variables = {
        "repo": sanitize_slug(repo_path.name),
        "slug": safe_bundle,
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
    artifacts_dir = _expand(artifacts_template, variables).resolve()
    _check_artifact_location(artifacts_dir, repo_root)
    directory = (artifacts_dir / safe_bundle).resolve()
    _check_artifact_location(directory, repo_root)
    if directory == artifacts_dir or not directory.is_relative_to(artifacts_dir):
        raise ValueError(
            f"bundle directory resolves outside artifacts_dir: {directory}"
        )

    html_path = (directory / f"{safe_bundle}.html").resolve()
    data_path = (directory / f"_{safe_bundle}.json").resolve()
    for path in (html_path, data_path):
        _check_artifact_location(path, repo_root)
        if path == directory or not path.is_relative_to(directory):
            raise ValueError(
                f"bundle output resolves outside its bundle directory: {path}"
            )
    return BundlePaths(safe_bundle, directory, html_path, data_path)


def validate_output_paths(
    outputs: dict[str, Path], input_files: Iterable[Path]
) -> None:
    """Check all local writes before any output is created or truncated."""
    seen: dict[Path, str] = {}
    existing: dict[tuple[int, int], str] = {}
    for label, path in outputs.items():
        for other in seen:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError(f"{label} conflicts with {seen[other]}: {path}")
        seen[path] = label
        try:
            info = path.stat()
        except FileNotFoundError:
            for parent in path.parents:
                try:
                    parent_info = parent.stat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISDIR(parent_info.st_mode):
                    raise ValueError(f"{label} parent is not a directory: {parent}")
                break
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} is not a regular file: {path}")
        key = (info.st_dev, info.st_ino)
        if key in existing:
            raise ValueError(f"{label} aliases {existing[key]}: {path}")
        existing[key] = label
    if not existing:
        return
    for source in input_files:
        try:
            info = source.stat()
        except FileNotFoundError:
            continue
        label = existing.get((info.st_dev, info.st_ino))
        if label is not None:
            raise ValueError(f"{label} would overwrite an analysis input: {source}")
