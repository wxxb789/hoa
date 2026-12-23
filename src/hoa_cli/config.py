import ipaddress
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

from ._skill_config import (
    ConfigError as ConfigError,
    ConfigPolicy,
    FLAG_RANK,
    USER_RANK,
    _big_snake,
    _normalize_repo_root,
    _supplied,
    _validate_key,
    _validate_skill,
    config_path as config_path,
    discover_repo_root,
    explain as explain_config,
    find_stem_file as find_stem_file,
    hoa_config_dir as hoa_config_dir,
    key_aliases,
    read_config as read_config,
    read_skills_config as read_skills_config,
    stem_path,
)

SHARED_STEM = "decision"
SHARED_PREFIX = "HOA_DECISION"
SUPPORTED_APIS = ("decisions", "chat-completions", "gemini-decisions", "systemone")
DEFAULT_API = "decisions"
DEFAULT_EFFORT = "low"
DEFAULT_WORKERS = "6"
DEFAULT_MAX_RPS = "4"
# Security trust boundary (fail-closed allowlist): endpoint routing, credentials,
# model selection, effort, and rate/concurrency budgets are strictly operator-only
# and MUST NOT be supplied by untrusted repository `.hoa/skills.*` files.
_RANK_FLAG = FLAG_RANK
(
    _RANK_FALLBACK_ENV,
    _RANK_SHARED_ENV,
    _RANK_SHARED_CONFIG,
    _RANK_DEFAULT,
    _RANK_NONE,
) = range(USER_RANK + 1, USER_RANK + 6)


class EndpointNotConfigured(ConfigError):
    pass


@dataclass(frozen=True)
class Resolved:
    value: str | None
    source: str
    detail: str | None
    rank: int = _RANK_NONE


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    api: str
    model: str
    api_key_env: tuple[str, ...]


PROVIDERS = {
    "openai": Provider("openai", "https://api.openai.com/v1", "decisions", "gpt-6-luna",
                       ("OPENAI_API_KEY",)),
    "gemini": Provider("gemini", "https://generativelanguage.googleapis.com/v1beta", "gemini-decisions",
                       "gemini-decision-1", ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
    "typesafe": Provider("typesafe", "https://api.typesafe.ai/v1", "systemone", "jev-latest",
                         ("TYPESAFE_API_KEY",)),
}


class RequestOptions(TypedDict):
    api: str
    effort: str
    api_key: str | None


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    model: str
    api: str
    effort: str
    api_key: str | None = field(repr=False)
    workers: int
    sources: Mapping[str, Resolved] = field(default_factory=dict, repr=False)
    max_rps: float | None = 4.0

    def request_options(self) -> RequestOptions:
        return {"api": self.api, "effort": self.effort, "api_key": self.api_key}


def env_name(skill: str, key: str) -> str:
    """The HOA-owned environment variable for one CLI config key."""
    _validate_skill(skill)
    _validate_key(key)
    scope = re.sub(r"^hoa[-_]", "", skill, flags=re.IGNORECASE)
    return f"HOA_{_big_snake(scope)}_{_big_snake(key)}"


def _cli_aliases(skill: str, key: str) -> tuple[str, ...]:
    return key_aliases(skill, key, env_alias=env_name(skill, key), short_upper=False)


# Endpoint settings, model selection, credentials and budgets are operator-only.
_CLI_POLICY = ConfigPolicy(env_name, _cli_aliases, {}, False)


def shared_config_path(*, root: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Return ``hoa/decision.{toml,json,yaml,yml}`` (defaulting to ``decision.toml``)."""
    return stem_path(hoa_config_dir(root=root, env=env), SHARED_STEM)


class _ConfigCache:
    def __init__(
        self,
        root: Path | None,
        env: Mapping[str, str],
        repo_root: Path | None = None,
    ) -> None:
        self.root: Path | None = root
        self.env: Mapping[str, str] = env
        self.repo_root: Path | None = repo_root
        self._flat: dict[Path, dict[str, str]] = {}
        self._skills: dict[tuple[Path, bool], dict[str, dict[str, str]]] = {}

    def read_flat(self, path: Path) -> dict[str, str]:
        if path not in self._flat:
            self._flat[path] = read_config(path)
        return self._flat[path]

    def read_skills(self, path: Path, *, allow_structured_tables: bool) -> dict[str, dict[str, str]]:
        key = (path, allow_structured_tables)
        if key not in self._skills:
            self._skills[key] = read_skills_config(path, allow_structured_tables=allow_structured_tables)
        return self._skills[key]


def _resolve(
    skill: str,
    key: str,
    *,
    flag: object,
    configs: _ConfigCache,
    fallback_prefixes: tuple[str, ...],
    shared: bool,
    default: str | None,
    max_rank: int = _RANK_SHARED_CONFIG,
) -> Resolved:
    match = explain_config(
        skill, key, flag=flag, env=configs.env, root=configs.root,
        repo_root=configs.repo_root or False, policy=_CLI_POLICY,
        max_rank=max_rank, read_sections=configs.read_skills,
    )
    if match.source != "default":
        return Resolved(match.value, match.source, match.detail, match.rank)
    if max_rank >= _RANK_FALLBACK_ENV:
        for prefix in fallback_prefixes:
            alias = f"{prefix}_{key.upper()}"
            if value := configs.env.get(alias):
                return Resolved(value, "env", alias, _RANK_FALLBACK_ENV)
    if shared and max_rank >= _RANK_SHARED_ENV:
        alias = f"{SHARED_PREFIX}_{_big_snake(key)}"
        if value := configs.env.get(alias):
            return Resolved(value, "env", alias, _RANK_SHARED_ENV)
    if shared and max_rank >= _RANK_SHARED_CONFIG:
        shared_cfg = find_stem_file(hoa_config_dir(root=configs.root, env=configs.env), SHARED_STEM)
        if shared_cfg is not None:
            values = configs.read_flat(shared_cfg)
            if key in values and _supplied(values[key]):
                return Resolved(values[key], "config", str(shared_cfg), _RANK_SHARED_CONFIG)
    if default is not None:
        return Resolved(default, "default", None, _RANK_DEFAULT)
    return Resolved(None, "none", None, _RANK_NONE)


def is_loopback(base_url: str) -> bool:
    host = urlsplit(base_url).hostname
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _provider(value: str) -> Provider:
    try:
        return PROVIDERS[value]
    except KeyError:
        raise ConfigError(f"provider must be one of {', '.join(PROVIDERS)}, got {value!r}") from None


def resolve_endpoint(
    skill: str, flag_base_url: str | None = None, flag_model: str | None = None,
    flag_api: str | None = None, flag_effort: str | None = None, flag_workers: int | str | None = None, *,
    flag_provider: str | None = None, flag_api_key: str | None = None,
    flag_max_rps: float | str | None = None,
    fallback_prefixes: tuple[str, ...] = (), shared: bool = True,
    default_api: str = DEFAULT_API,
    env: Mapping[str, str] | None = None, root: Path | None = None,
    repo_root: Path | str | bool | None = None,
) -> Endpoint:
    environ = os.environ if env is None else env
    if repo_root is False:
        effective_repo = None
    elif repo_root is None:
        effective_repo = discover_repo_root()
    else:
        effective_repo = _normalize_repo_root(repo_root)
    configs = _ConfigCache(root, environ, repo_root=effective_repo)
    provider_res = _resolve(skill, "provider", flag=flag_provider, configs=configs,
                            fallback_prefixes=fallback_prefixes, shared=shared, default=None)
    provider = _provider(provider_res.value) if provider_res.value else None

    def get(key: str, flag: object = None, *, use_provider: bool = False) -> Resolved:
        if provider is None or not use_provider:
            return _resolve(skill, key, flag=flag, configs=configs, fallback_prefixes=fallback_prefixes,
                            shared=shared, default=None)
        resolved = _resolve(skill, key, flag=flag, configs=configs, fallback_prefixes=fallback_prefixes,
                            shared=shared, default=None,
                            max_rank=max(provider_res.rank, _RANK_FALLBACK_ENV))
        if resolved.source != "none":
            return resolved
        return Resolved(getattr(provider, key), "provider", provider.name, provider_res.rank)

    base_url_res = get("base_url", flag_base_url, use_provider=True)
    model_res = get("model", flag_model, use_provider=True)
    api_res = get("api", flag_api, use_provider=True)
    effort_res = get("effort", flag_effort)
    workers_res = get("workers", flag_workers)
    max_rps_res = get("max_rps", flag_max_rps)
    key_res = _resolve(skill, "api_key", flag=flag_api_key, configs=configs,
                       fallback_prefixes=fallback_prefixes, shared=shared, default=None,
                       max_rank=_RANK_FALLBACK_ENV if provider is not None else _RANK_SHARED_CONFIG)
    if provider is not None and key_res.source == "none":
        if provider_res.rank >= _RANK_SHARED_ENV:
            key_res = _resolve(skill, "api_key", flag=None, configs=configs,
                               fallback_prefixes=fallback_prefixes, shared=shared, default=None,
                               max_rank=provider_res.rank)
        if key_res.source == "none" and base_url_res.source == "provider":
            for name in provider.api_key_env:
                if value := environ.get(name):
                    key_res = Resolved(value, "env", name, provider_res.rank)
                    break

    base_url, model = base_url_res.value, model_res.value
    if not base_url or not model:
        raise EndpointNotConfigured(
            f"base_url and model are required: set --base-url/--model, {env_name(skill, 'base_url')}/"
            f"{env_name(skill, 'model')}, section [{skill}] in {config_path(skill, root=root, env=environ)}, "
            f"or a provider shortcut (--provider {'|'.join(PROVIDERS)})"
        )
    api = api_res.value or default_api
    if api not in SUPPORTED_APIS:
        raise ConfigError(f"api must be one of {SUPPORTED_APIS}, got {api!r}")
    parts = urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        raise ConfigError("base_url must be an HTTP(S) base URL without a query or fragment")
    if parts.username or parts.password:
        raise ConfigError("base_url must not embed credentials; supply api_key instead")
    try:
        workers = int(workers_res.value if workers_res.value is not None else DEFAULT_WORKERS)
    except ValueError as exc:
        raise ConfigError("workers must be a positive integer") from exc
    if workers < 1:
        raise ConfigError("workers must be a positive integer")
    raw_max_rps = max_rps_res.value if max_rps_res.value is not None else DEFAULT_MAX_RPS
    try:
        parsed_max_rps = float(raw_max_rps)
    except ValueError as exc:
        raise ConfigError("max_rps must be a finite non-negative number (0 disables pacing)") from exc
    if not math.isfinite(parsed_max_rps) or parsed_max_rps < 0:
        raise ConfigError("max_rps must be a finite non-negative number (0 disables pacing)")
    max_rps: float | None = None if parsed_max_rps == 0 else parsed_max_rps
    api_key = key_res.value
    if not api_key and not is_loopback(base_url):
        expected = [env_name(skill, "api_key")]
        if provider is not None and base_url_res.source == "provider":
            expected.extend(provider.api_key_env)
        raise ConfigError(
            f"api_key is required for non-loopback base_url {base_url}: set {' or '.join(expected)} "
            f"or add api_key under [{skill}] in {config_path(skill, root=root, env=environ)}"
        )
    effort = effort_res.value or DEFAULT_EFFORT
    sources: dict[str, Resolved] = {
        "provider": provider_res,
        "base_url": base_url_res,
        "model": model_res,
        "api": api_res if api_res.source != "none" else Resolved(api, "default", None, _RANK_DEFAULT),
        "effort": effort_res if effort_res.source != "none" else Resolved(effort, "default", None, _RANK_DEFAULT),
        "workers": workers_res if workers_res.source != "none" else Resolved(
            DEFAULT_WORKERS, "default", None, _RANK_DEFAULT),
        "max_rps": max_rps_res if max_rps_res.source != "none" else Resolved(
            DEFAULT_MAX_RPS, "default", None, _RANK_DEFAULT),
        "api_key": key_res,
    }
    return Endpoint(base_url, model, api, effort, api_key, workers, sources, max_rps=max_rps)
