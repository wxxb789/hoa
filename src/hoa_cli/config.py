import ipaddress
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

CONFIG_NAME = "config.yaml"
SHARED_CONFIG_NAME = "decision.yaml"
SHARED_PREFIX = "HOA_DECISION"
SUPPORTED_APIS = ("decisions", "chat-completions", "gemini-decisions", "systemone")
DEFAULT_API = "decisions"
DEFAULT_EFFORT = "low"
DEFAULT_WORKERS = "6"
DEFAULT_MAX_RPS = "4"
_RANK_FLAG, _RANK_SKILL_ENV, _RANK_SKILL_CONFIG, _RANK_FALLBACK_ENV, _RANK_SHARED_ENV, \
    _RANK_SHARED_CONFIG, _RANK_DEFAULT, _RANK_NONE = range(8)
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
_SKILL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_ESCAPES = {"\\": "\\", '"': '"', "/": "/", "n": "\n", "t": "\t", "r": "\r"}
_UNSUPPORTED = {
    "&": "anchors and aliases are not supported; write the value out",
    "[": "flow collections and nested mappings are not supported; use flat key: value",
    "|": "block scalars are not supported; use one line",
    "#": "missing value (a comment alone is not a value)",
}


class ConfigError(ValueError):
    pass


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


def _validate_skill(skill: str) -> None:
    if not isinstance(skill, str) or not _SKILL.fullmatch(skill):
        raise ConfigError(f"invalid skill name {skill!r}")


def _big_snake(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").upper()


def _scope(skill: str) -> str:
    return re.sub(r"^hoa[-_]", "", skill, flags=re.IGNORECASE)


def env_name(skill: str, key: str) -> str:
    """The HOA-owned environment variable for one config key: HOA_<SCOPE>_<KEY>."""
    _validate_skill(skill)
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ConfigError(f"invalid config key {key!r}")
    return f"HOA_{_big_snake(_scope(skill))}_{_big_snake(key)}"


def _config_root(env: Mapping[str, str]) -> Path:
    xdg = env.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg)
    home = env.get("HOME") or env.get("USERPROFILE")
    return (Path(home) if home else Path.home()) / ".config"


def config_path(skill: str, *, root: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    _validate_skill(skill)
    environ = os.environ if env is None else env
    return Path(root) / skill / CONFIG_NAME if root is not None else _config_root(environ) / skill / CONFIG_NAME


def shared_config_path(*, root: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    base = Path(root) if root is not None else _config_root(environ)
    return base / "hoa" / SHARED_CONFIG_NAME


def _line_error(path: Path, number: int, reason: str) -> ConfigError:
    return ConfigError(f"{path}:{number}: {reason}")


def _quoted(raw: str, path: Path, number: int) -> str:
    quote = raw[0]
    result = []
    index = 1
    while index < len(raw):
        char = raw[index]
        index += 1
        if char == quote:
            if quote == "'" and raw[index:index + 1] == "'":
                index += 1
            else:
                remainder = raw[index:].strip()
                if remainder and not remainder.startswith("#"):
                    raise _line_error(path, number, "trailing characters after a quoted value")
                return "".join(result)
        elif quote == '"' and char == "\\":
            if index >= len(raw):
                raise _line_error(path, number, "unterminated escape in a double-quoted value")
            escaped = raw[index]
            index += 1
            if escaped not in _ESCAPES:
                raise _line_error(path, number, f"unsupported escape \\{escaped} in a double-quoted value")
            char = _ESCAPES[escaped]
        result.append(char)
    raise _line_error(path, number, "unterminated quoted value")


def _scalar(raw: str, path: Path, number: int) -> str:
    first = raw[0]
    kind = {"*": "&", "{": "[", ">": "|"}.get(first, first)
    if kind in _UNSUPPORTED:
        raise _line_error(path, number, _UNSUPPORTED[kind])
    if first in "!%@`":
        raise _line_error(path, number, f"{first!r} is not supported in a flat value")
    if first in "'\"":
        return _quoted(raw, path, number)
    value = re.split(r"[ \t]+#", raw, maxsplit=1)[0].strip()
    if any(ord(char) < 0x20 for char in value):
        raise _line_error(path, number, "control characters are not supported in a value")
    return value


def read_config(path: Path) -> dict[str, str]:
    if not os.path.lexists(path):
        return {}
    if not path.is_file():
        raise ConfigError(f"{path}: not a regular file")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (UnicodeError, OSError) as exc:
        raise ConfigError(f"{path}: cannot read UTF-8 config file: {exc}") from exc
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped in ("---", "..."):
            raise _line_error(path, number, "document markers are not supported; write one flat document")
        if line[0] in " \t":
            raise _line_error(path, number, "indentation is not supported; use flat key: value lines")
        key, sep, raw_value = line.partition(":")
        if not sep:
            raise _line_error(path, number, "expected 'key: value'")
        key, raw_value = key.strip(), raw_value.strip()
        if not _KEY.fullmatch(key):
            raise _line_error(path, number, f"invalid key {key!r}")
        if key in values:
            raise _line_error(path, number, f"duplicate key {key!r}")
        if not raw_value:
            raise _line_error(path, number, f"missing value for {key!r}")
        values[key] = _scalar(raw_value, path, number)
    return values


def _supplied(value: object) -> bool:
    return value is not None and value != ""


class _ConfigCache:
    def __init__(self, root: Path | None, env: Mapping[str, str]) -> None:
        self.root: Path | None = root
        self.env: Mapping[str, str] = env
        self._values: dict[Path, dict[str, str]] = {}

    def read(self, path: Path) -> dict[str, str]:
        if path not in self._values:
            self._values[path] = read_config(path)
        return self._values[path]


def _resolve(skill: str, key: str, *, flag: object, configs: _ConfigCache,
             fallback_prefixes: tuple[str, ...], shared: bool, default: str | None,
             max_rank: int = _RANK_SHARED_CONFIG) -> Resolved:
    if _supplied(flag):
        return Resolved(str(flag), "flag", None, _RANK_FLAG)
    if max_rank >= _RANK_SKILL_ENV:
        name = env_name(skill, key)
        if value := configs.env.get(name):
            return Resolved(value, "env", name, _RANK_SKILL_ENV)
    if max_rank >= _RANK_SKILL_CONFIG:
        path = config_path(skill, root=configs.root, env=configs.env)
        values = configs.read(path)
        if key in values:
            return Resolved(values[key], "config", str(path), _RANK_SKILL_CONFIG)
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
        path = shared_config_path(root=configs.root, env=configs.env)
        values = configs.read(path)
        if key in values:
            return Resolved(values[key], "config", str(path), _RANK_SHARED_CONFIG)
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
) -> Endpoint:
    environ = os.environ if env is None else env
    configs = _ConfigCache(root, environ)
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
            f"{env_name(skill, 'model')}, a skill config file, or a provider shortcut (--provider "
            f"{'|'.join(PROVIDERS)})"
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
            f"or add api_key to {config_path(skill, root=root, env=environ)}"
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
