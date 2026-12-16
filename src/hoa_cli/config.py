import ipaddress
import json
import math
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

HOA_DIR = "hoa"
REPO_CONFIG_DIR = ".hoa"
SKILLS_STEM = "skills"
SHARED_STEM = "decision"
SUPPORTED_EXTENSIONS = (".toml", ".json", ".yaml", ".yml")
DEFAULT_EXTENSION = ".toml"
CONFIG_NAME = "skills.toml"
SHARED_CONFIG_NAME = "decision.toml"
SHARED_PREFIX = "HOA_DECISION"
SUPPORTED_APIS = ("decisions", "chat-completions", "gemini-decisions", "systemone")
DEFAULT_API = "decisions"
DEFAULT_EFFORT = "low"
DEFAULT_WORKERS = "6"
DEFAULT_MAX_RPS = "4"
# Security trust boundary (fail-closed allowlist): endpoint routing, credentials,
# model selection, effort, and rate/concurrency budgets are strictly operator-only
# and MUST NOT be supplied by untrusted repository `.hoa/skills.*` files.
REPO_ALLOWED_KEYS: dict[str, frozenset[str]] = {}
(
    _RANK_FLAG,
    _RANK_SKILL_ENV,
    _RANK_REPO_SKILL_CONFIG,
    _RANK_SKILL_CONFIG,
    _RANK_FALLBACK_ENV,
    _RANK_SHARED_ENV,
    _RANK_SHARED_CONFIG,
    _RANK_DEFAULT,
    _RANK_NONE,
) = range(9)
_ENV_KEY = re.compile(r"[A-Z][A-Z0-9_]*\Z")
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
    if not isinstance(skill, str) or not _SKILL.fullmatch(skill) or skill in (".", ".."):
        raise ConfigError(f"invalid skill name {skill!r}")


def _big_snake(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").upper()


def _scope(skill: str) -> str:
    return re.sub(r"^hoa[-_]", "", skill, flags=re.IGNORECASE)


def _canonical_short_key(skill: str, key: str) -> str:
    upper_key = _big_snake(key)
    for prefix in (
        f"HOA_{_big_snake(_scope(skill))}_",
        f"{_big_snake(skill)}_",
        f"{_big_snake(_scope(skill))}_",
    ):
        if upper_key.startswith(prefix) and len(upper_key) > len(prefix):
            return upper_key[len(prefix):].lower()
    return upper_key.lower()


def is_repo_allowed_key(skill: str, key: str) -> bool:
    """Return True ONLY when ``(skill, key)`` is explicitly allowlisted for repo `.hoa/skills.*`."""
    allowed = REPO_ALLOWED_KEYS.get(skill)
    if not allowed:
        return False
    return _canonical_short_key(skill, key) in allowed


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


def hoa_config_dir(*, root: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    base = Path(root) if root is not None else _config_root(environ)
    return base / HOA_DIR


def find_stem_file(directory: Path, stem: str) -> Path | None:
    """Return the single existing ``<directory>/<stem>.{toml,json,yaml,yml}`` file, or None.

    Raises ConfigError when more than one supported extension exists for the same stem.
    """
    matches = [
        directory / f"{stem}{ext}"
        for ext in SUPPORTED_EXTENSIONS
        if os.path.lexists(directory / f"{stem}{ext}")
    ]
    if len(matches) > 1:
        names = ", ".join(str(p) for p in matches)
        raise ConfigError(
            f"conflicting config files for {stem!r} in {directory}: {names} "
            f"(keep only one format)"
        )
    return matches[0] if matches else None


def stem_path(directory: Path, stem: str) -> Path:
    found = find_stem_file(directory, stem)
    return found if found is not None else directory / f"{stem}{DEFAULT_EXTENSION}"


def config_path(skill: str, *, root: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Return the consolidated user ``hoa/skills.{toml,json,yaml,yml}`` path (validating ``skill``)."""
    _validate_skill(skill)
    return stem_path(hoa_config_dir(root=root, env=env), SKILLS_STEM)


def repo_config_path(repo_root: Path | str) -> Path | None:
    """Return ``<repo_root>/.hoa/skills.{toml,json,yaml,yml}`` if present, else None."""
    root = _normalize_repo_root(repo_root)
    if root is None:
        return None
    return find_stem_file(root / REPO_CONFIG_DIR, SKILLS_STEM)


def _home_path() -> Path | None:
    try:
        return Path.home().resolve()
    except (OSError, RuntimeError):
        return None


def _normalize_repo_root(repo_root: Path | str) -> Path | None:
    """Normalize an explicit ``repo_root`` (mapping a subdir inside a git repo to its toplevel)."""
    try:
        target = Path(os.fspath(repo_root)).resolve()
    except OSError:
        return None
    if target.is_file():
        target = target.parent
    if os.path.lexists(target / ".git") or os.path.lexists(target / REPO_CONFIG_DIR):
        return target
    discovered = discover_repo_root(target)
    return discovered if discovered is not None else target


def discover_repo_root(start: Path | str | None = None) -> Path | None:
    """Walk upward from ``start`` (default cwd) to locate the enclosing git repo toplevel.

    Stops at the nearest enclosing directory containing ``.git`` (file or dir) and
    refuses to treat ``$HOME`` as a repo root. Returns None outside a git repo.
    """
    try:
        current = Path(os.fspath(start)).resolve() if start is not None else Path.cwd().resolve()
    except OSError:
        return None
    if current.is_file():
        current = current.parent
    home = _home_path()
    for candidate in (current, *current.parents):
        if home is not None and candidate == home:
            return None
        if os.path.lexists(candidate / ".git"):
            return candidate
    return None


def shared_config_path(*, root: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Return ``hoa/decision.{toml,json,yaml,yml}`` (defaulting to ``decision.toml``)."""
    return stem_path(hoa_config_dir(root=root, env=env), SHARED_STEM)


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


def _comment_stripped(raw: str) -> str:
    for index, char in enumerate(raw):
        if char == "#" and (index == 0 or raw[index - 1] in " \t"):
            return raw[:index]
    return raw


def _scalar(raw: str, path: Path, number: int) -> str:
    first = raw[0]
    kind = {"*": "&", "{": "[", ">": "|"}.get(first, first)
    if kind in _UNSUPPORTED:
        raise _line_error(path, number, _UNSUPPORTED[kind])
    if first in "!%@`":
        raise _line_error(path, number, f"{first!r} is not supported in a flat value")
    if first in "'\"":
        return _quoted(raw, path, number)
    value = _comment_stripped(raw).strip()
    if any(ord(char) < 0x20 for char in value):
        raise _line_error(path, number, "control characters are not supported in a value")
    return value


def _stringify_value(value: object, path: Path, label: str) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        if any(isinstance(item, (dict, list)) or item is None for item in value):
            raise ConfigError(f"{path}: nested structures inside list are not supported for {label!r}")
        return json.dumps(value)
    if isinstance(value, dict):
        raise ConfigError(f"{path}: nested mapping is not supported for {label!r}")
    raise ConfigError(f"{path}: unsupported value type {type(value).__name__} for {label!r}")


def _read_text(path: Path) -> str:
    if not path.is_file():
        raise ConfigError(f"{path}: not a regular file")
    try:
        return path.read_text(encoding="utf-8-sig")
    except (UnicodeError, OSError) as exc:
        raise ConfigError(f"{path}: cannot read UTF-8 config file: {exc}") from exc


def _parse_flat_yaml(text: str, path: Path) -> dict[str, str]:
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


def _parse_sectioned_yaml(text: str, path: Path) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    current_skill: str | None = None
    section_indent: int | None = None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped in ("---", "..."):
            raise _line_error(path, number, "document markers are not supported; write one document")
        if "\t" in line[: len(line) - len(line.lstrip(" \t"))]:
            raise _line_error(path, number, "tabs are not supported for indentation; use spaces")
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            skill_raw, sep, remainder = line.partition(":")
            if not sep:
                raise _line_error(path, number, "expected '<skill>:' section header")
            skill = skill_raw.strip()
            if not _SKILL.fullmatch(skill) or skill in (".", ".."):
                raise _line_error(path, number, f"invalid skill section {skill!r}")
            rest = _comment_stripped(remainder).strip()
            if rest:
                raise _line_error(
                    path, number,
                    f"top-level entry {skill!r} must be a section header ('{skill}:'), not a scalar",
                )
            if skill in sections:
                raise _line_error(path, number, f"duplicate skill section {skill!r}")
            sections[skill] = {}
            current_skill = skill
            section_indent = None
            continue

        if current_skill is None:
            raise _line_error(path, number, "indented key before any '<skill>:' section header")
        if section_indent is None:
            section_indent = indent
        elif indent != section_indent:
            raise _line_error(
                path, number,
                f"inconsistent indentation (expected {section_indent} spaces inside {current_skill!r})",
            )
        key, sep, raw_value = stripped.partition(":")
        if not sep:
            raise _line_error(path, number, "expected 'key: value'")
        key, raw_value = key.strip(), raw_value.strip()
        if not _KEY.fullmatch(key):
            raise _line_error(path, number, f"invalid key {key!r}")
        if key in sections[current_skill]:
            raise _line_error(path, number, f"duplicate key {key!r} in section {current_skill!r}")
        if not raw_value:
            raise _line_error(path, number, f"missing value for {key!r} in section {current_skill!r}")
        sections[current_skill][key] = _scalar(raw_value, path, number)
    return sections


def _json_no_duplicate_keys(pairs: list[tuple[str, object]], path: Path) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ConfigError(f"{path}: duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _parse_json_object(text: str, path: Path) -> dict[str, object]:
    try:
        data = json.loads(text, object_pairs_hook=lambda pairs: _json_no_duplicate_keys(pairs, path))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}:{exc.lineno}: invalid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a JSON object at top level")
    return data


def _parse_toml_table(text: str, path: Path) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc


def read_config(path: Path) -> dict[str, str]:
    """Read a flat config file (`.toml`, `.json`, `.yaml`, `.yml`). Missing file -> `{}`."""
    if not os.path.lexists(path):
        return {}
    text = _read_text(path)
    ext = path.suffix.lower()
    if ext == ".toml":
        raw = _parse_toml_table(text, path)
    elif ext == ".json":
        raw = _parse_json_object(text, path)
    elif ext in (".yaml", ".yml"):
        return _parse_flat_yaml(text, path)
    else:
        raise ConfigError(
            f"{path}: unsupported config extension {ext!r} "
            f"(expected one of {', '.join(SUPPORTED_EXTENSIONS)})"
        )
    values: dict[str, str] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ConfigError(f"{path}: invalid key {key!r}")
        if val is None:
            raise ConfigError(f"{path}: null value is not supported for key {key!r}")
        if isinstance(val, dict):
            raise ConfigError(f"{path}: nested mapping is not supported for key {key!r}")
        values[key] = _stringify_value(val, path, key)
    return values


def read_skills_config(path: Path) -> dict[str, dict[str, str]]:
    """Read a sectioned `skills.{toml,json,yaml,yml}` file. Missing file -> `{}`."""
    if not os.path.lexists(path):
        return {}
    text = _read_text(path)
    ext = path.suffix.lower()
    if ext == ".toml":
        raw = _parse_toml_table(text, path)
    elif ext == ".json":
        raw = _parse_json_object(text, path)
    elif ext in (".yaml", ".yml"):
        return _parse_sectioned_yaml(text, path)
    else:
        raise ConfigError(
            f"{path}: unsupported config extension {ext!r} "
            f"(expected one of {', '.join(SUPPORTED_EXTENSIONS)})"
        )
    sections: dict[str, dict[str, str]] = {}
    for skill, section in raw.items():
        if not isinstance(skill, str) or not _SKILL.fullmatch(skill) or skill in (".", ".."):
            raise ConfigError(f"{path}: invalid skill section {skill!r}")
        if not isinstance(section, dict):
            raise ConfigError(
                f"{path}: section {skill!r} must be a table/object mapping keys to values"
            )
        entries: dict[str, str] = {}
        for key, val in section.items():
            if not isinstance(key, str) or not _KEY.fullmatch(key):
                raise ConfigError(f"{path}: invalid key {key!r} in section {skill!r}")
            if val is None:
                raise ConfigError(f"{path}: null value is not supported for {skill}.{key}")
            if isinstance(val, dict):
                raise ConfigError(f"{path}: nested mapping is not supported for {skill}.{key}")
            entries[key] = _stringify_value(val, path, f"{skill}.{key}")
        sections[skill] = entries
    return sections


def _validate_repo_section(section: Mapping[str, str], skill: str, path: Path) -> None:
    """Fail closed: reject any key in repo `.hoa/skills.*` not on REPO_ALLOWED_KEYS."""
    allowed = REPO_ALLOWED_KEYS.get(skill, frozenset())
    for key in section:
        if not is_repo_allowed_key(skill, key):
            allowed_hint = (
                f" (allowed repo keys for [{skill}]: {', '.join(sorted(allowed))})"
                if allowed
                else f" (no endpoint/budget keys are repo-overridable for [{skill}])"
            )
            raise ConfigError(
                f"{path}: key {key!r} in section [{skill}] is operator-only and not allowed in "
                f"repository {REPO_CONFIG_DIR}/skills.*{allowed_hint}; configure endpoint, "
                f"credential, model, effort, and rate/worker settings in user hoa/skills.*, "
                f"hoa/decision.*, or env"
            )


def _key_aliases(skill: str, key: str) -> tuple[str, ...]:
    candidates: list[str] = [key]
    env_alias = env_name(skill, key)
    if env_alias not in candidates:
        candidates.append(env_alias)
    prefix = f"{_big_snake(skill)}_"
    upper_key = _big_snake(key)
    if upper_key.startswith(prefix) and len(upper_key) > len(prefix):
        short = upper_key[len(prefix):].lower()
        if short not in candidates:
            candidates.append(short)
    elif not _ENV_KEY.fullmatch(key):
        prefixed = f"{prefix}{upper_key}"
        if prefixed not in candidates:
            candidates.append(prefixed)
        if upper_key not in candidates:
            candidates.append(upper_key)
    else:
        lower = key.lower()
        if lower not in candidates:
            candidates.append(lower)
    return tuple(candidates)


def _lookup_section_key(
    section: Mapping[str, str],
    skill: str,
    key: str,
    path: Path,
) -> tuple[bool, str | None]:
    found = [alias for alias in _key_aliases(skill, key) if alias in section]
    if len(found) > 1:
        names = ", ".join(repr(k) for k in found)
        raise ConfigError(
            f"{path}: conflicting aliases for {key!r} in section [{skill}]: {names} "
            f"(keep only one)"
        )
    if found:
        return True, section[found[0]]
    return False, None


def _supplied(value: object) -> bool:
    return value is not None and value != ""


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
        self._skills: dict[Path, dict[str, dict[str, str]]] = {}

    def read_flat(self, path: Path) -> dict[str, str]:
        if path not in self._flat:
            self._flat[path] = read_config(path)
        return self._flat[path]

    def read_skills(self, path: Path) -> dict[str, dict[str, str]]:
        if path not in self._skills:
            self._skills[path] = read_skills_config(path)
        return self._skills[path]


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
    if _supplied(flag):
        return Resolved(str(flag), "flag", None, _RANK_FLAG)
    if max_rank >= _RANK_SKILL_ENV:
        name = env_name(skill, key)
        if value := configs.env.get(name):
            return Resolved(value, "env", name, _RANK_SKILL_ENV)
    if max_rank >= _RANK_REPO_SKILL_CONFIG and configs.repo_root is not None:
        repo_cfg = repo_config_path(configs.repo_root)
        if repo_cfg is not None:
            section = configs.read_skills(repo_cfg).get(skill)
            if section is not None:
                _validate_repo_section(section, skill, repo_cfg)
                if is_repo_allowed_key(skill, key):
                    hit, value = _lookup_section_key(section, skill, key, repo_cfg)
                    if hit and _supplied(value):
                        return Resolved(value, "config", str(repo_cfg), _RANK_REPO_SKILL_CONFIG)
    if max_rank >= _RANK_SKILL_CONFIG:
        user_cfg = find_stem_file(hoa_config_dir(root=configs.root, env=configs.env), SKILLS_STEM)
        if user_cfg is not None:
            section = configs.read_skills(user_cfg).get(skill)
            if section is not None:
                hit, value = _lookup_section_key(section, skill, key, user_cfg)
                if hit and _supplied(value):
                    return Resolved(value, "config", str(user_cfg), _RANK_SKILL_CONFIG)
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
