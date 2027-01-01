#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""One resolver for HOA's unified configuration chain.

Resolution order, everywhere:

    CLI flag -> environment variable -> <repo>/.hoa/skills.{toml,json,yaml,yml} (optional)
             -> $XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml} (fallback ~/.config/hoa/)
             -> documented default

All skill configuration lives in one consolidated file (`skills.toml` preferred, or
`skills.json` / `skills.yaml` / `skills.yml`) with one section per skill (e.g. `[gdd]`,
`[spin-breaker]`, `[rubric-judge]`). If multiple formats exist for the same config stem
in the same directory, fail fast with ConfigError naming the conflicting files.

Usage::

    from skill_config import resolve
    value = resolve("gdd", "GDD_STATE_FILE", default="~/.local/state/hoa/gdd/ledger.tsv")

    uv run scripts/skill_config.py --skill gdd --key GDD_STATE_FILE

CLI output is one provenance line: ``<KEY>=<value> (from flag|env VAR|config PATH|default)``.

Environment-variable name: a key already shaped like an environment variable
(``[A-Z][A-Z0-9_]*``) is used verbatim, so ``GDD_STATE_FILE`` and friends keep their
documented names. Any other key becomes ``<SKILL_BIG_SNAKE>_<KEY_BIG_SNAKE>``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# `typing` is for type checkers only and is never imported at run time; `type` aliases are lazy.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Literal, Protocol, overload

    class SectionReader(Protocol):
        """Reads one sectioned skills file, as `read_skills_config` does."""

        def __call__(
            self, path: Path, /, *, allow_structured_tables: bool
        ) -> Mapping[str, Mapping[str, str]]: ...

type Source = Literal["flag", "env", "config", "default"]
# A repository path; None discovers the enclosing one and False skips the repository layer.
type RepoRoot = Path | str | Literal[False] | None

HOA_DIR = "hoa"
REPO_CONFIG_DIR = ".hoa"
SKILLS_STEM = "skills"
SUPPORTED_EXTENSIONS = (".toml", ".json", ".yaml", ".yml")
DEFAULT_EXTENSION = ".toml"
FLAG_RANK, ENV_RANK, REPO_RANK, USER_RANK, DEFAULT_RANK = range(5)

# Security trust boundary (fail-closed allowlist): repository `.hoa/skills.*`
# is untrusted project metadata and may ONLY supply explicitly vetted,
# non-executable, repo-contained layout keys listed here per skill. Every other
# key (execution, gates, launchers, templates, skills, base_branch, GC budgets,
# agents/models/profiles/thinking, endpoints, credentials, state/path roots,
# or unknown keys) is operator-only and MUST live in user `hoa/skills.*` or env.
REPO_ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "gdd": frozenset({"goal_glob"}),
    "spin-breaker": frozenset({"parking_bundle"}),
}

# Operator-only structured nested tables allowed in user `hoa/skills.*`
# (never in repo `.hoa/skills.*`). Scalar extraction skips these tables so
# domain readers (e.g. `gdd_wave2.load_operator_tiers`) can parse them directly.
OPERATOR_STRUCTURED_TABLES: dict[str, frozenset[str]] = {
    "gdd": frozenset({"tiers"}),
}
# Nested tables only TOML and JSON carry; YAML writes them as a quoted JSON string, so the sectioned
# YAML parser refuses a nested block instead of dropping it.
OPERATOR_TOML_JSON_TABLES: dict[str, frozenset[str]] = {
    "gdd": frozenset({"stages"}),
}

_ENV_KEY = re.compile(r"[A-Z][A-Z0-9_]*\Z")
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
_SKILL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_ESCAPES = {"\\": "\\", '"': '"', "/": "/", "n": "\n", "t": "\t", "r": "\r"}


class ConfigError(ValueError):
    """A config file that cannot be read, conflicts on extension, or has invalid structure."""


@dataclass(frozen=True)
class Resolved:
    """A resolved value and the step that supplied it."""

    value: str | None
    source: Source
    detail: str | None
    rank: int = DEFAULT_RANK


def supplied(value: object) -> bool:
    """None and "" mean "not supplied"; this mirrors gdd.py's existing `if value:` checks."""
    return value is not None and value != ""


def validate_skill(skill: str) -> None:
    if not isinstance(skill, str) or not _SKILL.fullmatch(skill) or skill in (".", ".."):
        raise ConfigError(f"invalid skill name {skill!r}")


def validate_key(key: str) -> None:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ConfigError(f"invalid config key {key!r}")


def big_snake(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").upper()


def is_repo_allowed_key(skill: str, key: str) -> bool:
    """Return True ONLY if ``key`` is an exact lookup alias of a repo-allowlisted key for ``skill``."""
    allowed = REPO_ALLOWED_KEYS.get(skill)
    if not allowed:
        return False
    return any(key in key_aliases(skill, canonical) for canonical in allowed)


def env_name(skill: str, key: str) -> str:
    """The documented environment variable for one skill/key pair."""
    validate_skill(skill)
    validate_key(key)
    if _ENV_KEY.fullmatch(key):
        return key
    prefix = big_snake(skill)
    return f"{prefix}_{big_snake(key)}" if prefix else big_snake(key)


def home_dir(env: Mapping[str, str]) -> Path:
    """HOME, else USERPROFILE, else the account's home; blank values count as unset."""
    for var in ("HOME", "USERPROFILE"):
        value = env.get(var, "").strip()
        if value:
            return Path(value)
    return Path.home()


def expand_user(raw: str, env: Mapping[str, str]) -> Path:
    """Expand a leading ``~`` against `home_dir`, so an injected environment is honoured."""
    if raw == "~":
        return home_dir(env)
    if raw.startswith(("~/", "~\\")):
        return home_dir(env) / raw[2:]
    return Path(raw).expanduser()


def _xdg(env: Mapping[str, str], var: str) -> Path | None:
    value = env.get(var, "").strip()
    return expand_user(value, env) if value else None


def xdg_config_home(env: Mapping[str, str]) -> Path:
    """$XDG_CONFIG_HOME, else ``~/.config``."""
    return _xdg(env, "XDG_CONFIG_HOME") or home_dir(env) / ".config"


def xdg_cache_home(env: Mapping[str, str]) -> Path:
    """$XDG_CACHE_HOME, else ``%LOCALAPPDATA%/cache`` on Windows, else ``~/.cache``."""
    found = _xdg(env, "XDG_CACHE_HOME")
    if found is not None:
        return found
    local = env.get("LOCALAPPDATA", "").strip() if os.name == "nt" else ""
    return Path(local) / "cache" if local else home_dir(env) / ".cache"


def xdg_state_home(env: Mapping[str, str]) -> Path:
    """$XDG_STATE_HOME, else ``~/.local/state``."""
    return _xdg(env, "XDG_STATE_HOME") or home_dir(env) / ".local" / "state"


def os_temp(env: Mapping[str, str]) -> Path:
    """TMPDIR, TEMP, or TMP, else the platform temp directory."""
    for var in ("TMPDIR", "TEMP", "TMP"):
        value = env.get(var, "").strip()
        if value:
            return Path(value)
    return Path(tempfile.gettempdir())


def hoa_config_dir(*, root: Path | str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """``<root>/hoa``; root defaults to XDG_CONFIG_HOME then ``~/.config``."""
    if root is not None:
        return Path(os.fspath(root)) / HOA_DIR
    return xdg_config_home(os.environ if env is None else env) / HOA_DIR


def find_stem_file(directory: Path, stem: str) -> Path | None:
    """Return the single existing ``<directory>/<stem>.{toml,json,yaml,yml}`` file, or None.

    Raises ConfigError when more than one supported extension exists for the same stem
    in ``directory``.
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
    """Return the existing config file for ``stem`` in ``directory``, or default ``<stem>.toml``."""
    found = find_stem_file(directory, stem)
    return found if found is not None else directory / f"{stem}{DEFAULT_EXTENSION}"


def skills_config_path(*, root: Path | str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Return the user-level ``hoa/skills.{toml,json,yaml,yml}`` path (defaulting to ``skills.toml``)."""
    return stem_path(hoa_config_dir(root=root, env=env), SKILLS_STEM)


def repo_skills_config_path(repo_root: Path | str) -> Path | None:
    """Return ``<repo_root>/.hoa/skills.{toml,json,yaml,yml}`` if present, else None."""
    root = normalize_repo_root(repo_root)
    if root is None:
        return None
    directory = root / REPO_CONFIG_DIR
    if not directory.resolve().is_relative_to(root):
        raise ConfigError(f"{directory}: repository config directory resolves outside {root}")
    path = find_stem_file(directory, SKILLS_STEM)
    if path is not None and not path.resolve().is_relative_to(root):
        raise ConfigError(f"{path}: repository config resolves outside {root}")
    return path


def _home_path() -> Path | None:
    try:
        return Path.home().resolve()
    except (OSError, RuntimeError):
        return None


def normalize_repo_root(repo_root: Path | str) -> Path | None:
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
    refuses to walk up to or treat the user's home directory (``$HOME``) as a repo root.
    Returns None when outside a git repository or when ``start`` cannot be inspected.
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


def config_path(
    skill: str, *, root: Path | str | None = None, env: Mapping[str, str] | None = None,
) -> Path:
    """Return the consolidated ``<root>/hoa/skills.{toml,json,yaml,yml}`` path (validating ``skill``)."""
    validate_skill(skill)
    return skills_config_path(root=root, env=env)


def _line_error(path: Path, number: int, reason: str) -> ConfigError:
    return ConfigError(f"{path}:{number}: {reason}")


def _quoted(raw: str, path: Path, number: int) -> tuple[str, str]:
    """Parse one quoted scalar at the start of raw; return (value, remainder)."""
    quote = raw[0]
    out: list[str] = []
    index = 1
    while index < len(raw):
        char = raw[index]
        if quote == "'":
            if char == "'":
                if index + 1 < len(raw) and raw[index + 1] == "'":
                    out.append("'")
                    index += 2
                    continue
                return "".join(out), raw[index + 1:]
            out.append(char)
            index += 1
            continue
        if char == '"':
            return "".join(out), raw[index + 1:]
        if char == "\\":
            if index + 1 >= len(raw):
                raise _line_error(path, number, "unterminated escape in a double-quoted value")
            escaped = raw[index + 1]
            if escaped not in _ESCAPES:
                raise _line_error(path, number,
                                  f"unsupported escape \\{escaped} in a double-quoted value")
            out.append(_ESCAPES[escaped])
            index += 2
            continue
        out.append(char)
        index += 1
    raise _line_error(path, number, "unterminated quoted value")


def _comment_stripped(raw: str) -> str:
    """Drop an unquoted `` # comment`` from a plain scalar."""
    for index, char in enumerate(raw):
        if char == "#" and (index == 0 or raw[index - 1] in " \t"):
            return raw[:index]
    return raw


def _scalar(raw: str, path: Path, number: int) -> str:
    first = raw[0]
    if first in "&*":
        raise _line_error(path, number,
                          "anchors and aliases are not supported; write the value out")
    if first in "[{":
        raise _line_error(path, number,
                          "flow collections and nested mappings are not supported; use flat key: value")
    if first in "|>":
        raise _line_error(path, number, "block scalars are not supported; use one line")
    if first in "!%@`":
        raise _line_error(path, number,
                          f"{first!r} is not supported in a flat value")
    if first == "#":
        raise _line_error(path, number, "missing value (a comment alone is not a value)")
    if first in "'\"":
        value, remainder = _quoted(raw, path, number)
        remainder = remainder.strip()
        if remainder and not remainder.startswith("#"):
            raise _line_error(path, number, "trailing characters after a quoted value")
        return value
    value = _comment_stripped(raw).strip()
    if not value:
        raise _line_error(path, number, "missing value")
    if any(ord(char) < 0x20 for char in value):
        raise _line_error(path, number, "control characters are not supported in a value")
    return value


def _stringify_value(value: object, path: Path, label: str) -> str:
    """Convert a TOML/JSON scalar (or simple scalar list) into the string representation callers expect."""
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
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path}: not valid UTF-8: {error}") from error
    except OSError as error:
        raise ConfigError(f"{path}: cannot read config file: {error}") from error


def _parse_flat_yaml(text: str, path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped in ("---", "..."):
            raise _line_error(path, number,
                              "document markers are not supported; write one flat document")
        if line[0] in " \t":
            raise _line_error(path, number,
                              "indentation is not supported; use flat key: value lines")
        if ":" not in line:
            raise _line_error(path, number, "expected 'key: value'")
        key, raw_value = line.split(":", 1)
        key = key.strip()
        if not _KEY.fullmatch(key):
            raise _line_error(path, number, f"invalid key {key!r}")
        if key in values:
            raise _line_error(path, number, f"duplicate key {key!r}")
        raw_value = raw_value.strip()
        if not raw_value:
            raise _line_error(path, number,
                              f"missing value for {key!r}; nested mappings and empty values "
                              f"are not supported")
        values[key] = _scalar(raw_value, path, number)
    return values


def _parse_sectioned_yaml(
    text: str, path: Path, *, allow_structured_tables: bool = False
) -> dict[str, dict[str, str]]:
    """Parse 2-level YAML (`<skill>:\\n  <key>: <value>`) for `skills.yaml` / `skills.yml`."""
    sections: dict[str, dict[str, str]] = {}
    structured_seen: dict[str, set[str]] = {}
    current_skill: str | None = None
    section_indent: int | None = None
    skip_block_indent: int | None = None
    skip_block_saw_child = False
    skip_block_header: tuple[int, str, str] | None = None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped in ("---", "..."):
            raise _line_error(path, number,
                              "document markers are not supported; write one document")
        if "\t" in line[: len(line) - len(line.lstrip(" \t"))]:
            raise _line_error(path, number, "tabs are not supported for indentation; use spaces")
        indent = len(line) - len(line.lstrip(" "))
        if skip_block_indent is not None:
            if indent > skip_block_indent:
                skip_block_saw_child = True
                continue
            if not skip_block_saw_child and skip_block_header is not None:
                hdr_num, hdr_skill, hdr_key = skip_block_header
                raise _line_error(
                    path, hdr_num,
                    f"missing value for {hdr_key!r} in section {hdr_skill!r}; "
                    "nested mappings and empty values are not supported",
                )
            skip_block_indent = None
            skip_block_saw_child = False
            skip_block_header = None
        if indent == 0:
            if ":" not in line:
                raise _line_error(path, number, "expected '<skill>:' section header")
            skill_raw, remainder = line.split(":", 1)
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
            structured_seen[skill] = set()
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
        if ":" not in stripped:
            raise _line_error(path, number, "expected 'key: value'")
        key, raw_value = stripped.split(":", 1)
        key = key.strip()
        if not _KEY.fullmatch(key):
            raise _line_error(path, number, f"invalid key {key!r}")
        if key in sections[current_skill] or key in structured_seen[current_skill]:
            raise _line_error(path, number, f"duplicate key {key!r} in section {current_skill!r}")
        raw_value = raw_value.strip()
        structured_keys = (
            OPERATOR_STRUCTURED_TABLES.get(current_skill, frozenset())
            if allow_structured_tables
            else frozenset()
        )
        if not raw_value or not _comment_stripped(raw_value).strip():
            if key in structured_keys:
                structured_seen[current_skill].add(key)
                skip_block_indent = indent
                skip_block_saw_child = False
                skip_block_header = (number, current_skill, key)
                continue
            raise _line_error(
                path, number,
                f"missing value for {key!r} in section {current_skill!r}; nested mappings and empty values are not supported",
            )
        if key in structured_keys and raw_value.startswith("{"):
            # Allow JSON/flow inline mapping for operator-structured tables (e.g. `tiers: {...}`).
            structured_seen[current_skill].add(key)
            continue
        sections[current_skill][key] = _scalar(raw_value, path, number)
    if skip_block_indent is not None and not skip_block_saw_child and skip_block_header is not None:
        hdr_num, hdr_skill, hdr_key = skip_block_header
        raise _line_error(
            path, hdr_num,
            f"missing value for {hdr_key!r} in section {hdr_skill!r}; "
            "nested mappings and empty values are not supported",
        )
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
    except json.JSONDecodeError as error:
        raise ConfigError(f"{path}:{error.lineno}: invalid JSON: {error.msg}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a JSON object at top level")
    return data


def _parse_toml_table(text: str, path: Path) -> dict[str, object]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: invalid TOML: {error}") from error
    return data


def read_config(path: Path) -> dict[str, str]:
    """Parse a flat config file (`.toml`, `.json`, `.yaml`, or `.yml`). Missing file -> `{}`."""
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


def read_skills_config(
    path: Path, *, allow_structured_tables: bool = False
) -> dict[str, dict[str, str]]:
    """Parse a sectioned `skills.{toml,json,yaml,yml}` file. Missing file -> `{}`."""
    if not os.path.lexists(path):
        return {}
    text = _read_text(path)
    ext = path.suffix.lower()
    if ext == ".toml":
        raw = _parse_toml_table(text, path)
    elif ext == ".json":
        raw = _parse_json_object(text, path)
    elif ext in (".yaml", ".yml"):
        return _parse_sectioned_yaml(text, path, allow_structured_tables=allow_structured_tables)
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
        structured_keys = (
            OPERATOR_STRUCTURED_TABLES.get(skill, frozenset())
            | OPERATOR_TOML_JSON_TABLES.get(skill, frozenset())
            if allow_structured_tables
            else frozenset()
        )
        entries: dict[str, str] = {}
        for key, val in section.items():
            if not isinstance(key, str) or not _KEY.fullmatch(key):
                raise ConfigError(f"{path}: invalid key {key!r} in section {skill!r}")
            if val is None:
                raise ConfigError(f"{path}: null value is not supported for {skill}.{key}")
            if isinstance(val, dict):
                if key in structured_keys:
                    continue
                raise ConfigError(f"{path}: nested mapping is not supported for {skill}.{key}")
            entries[key] = _stringify_value(val, path, f"{skill}.{key}")
        sections[skill] = entries
    return sections


def _validate_repo_section(
    section: Mapping[str, str], skill: str, path: Path, policy: ConfigPolicy,
) -> None:
    """Fail closed: reject any key in repo `.hoa/skills.*` not on REPO_ALLOWED_KEYS."""
    allowed = policy.repo_keys.get(skill, frozenset())
    for key in section:
        if not any(key in policy.aliases(skill, canonical) for canonical in allowed):
            allowed_hint = (
                f" (allowed repo keys for [{skill}]: {', '.join(sorted(allowed))})"
                if allowed
                else f" (no keys are repo-overridable for [{skill}])"
            )
            raise ConfigError(
                f"{path}: key {key!r} in section [{skill}] is operator-only and not allowed in "
                f"repository {REPO_CONFIG_DIR}/skills.*{allowed_hint}; configure operator, "
                f"execution, gate, credential, state, and budget settings in user "
                f"hoa/skills.* or env"
            )


def key_aliases(
    skill: str, key: str, *, env_alias: str | None = None,
) -> tuple[str, ...]:
    """Candidate keys accepted inside `[<skill>]` for `(skill, key)`.

    Supports both exact key (e.g. `GDD_MODEL` or `model`) and its stripped-prefix /
    prefixed counterpart (`model` <-> `GDD_MODEL`, `some_key` <-> `DEMO_SOME_KEY`).
    """
    prefix = f"{big_snake(skill)}_"
    candidates: list[str] = [key]
    if env_alias is not None and env_alias != key:
        candidates.append(env_alias)
    upper_key = big_snake(key)
    if upper_key.startswith(prefix) and len(upper_key) > len(prefix):
        short = upper_key[len(prefix):].lower()
        if short not in candidates:
            candidates.append(short)
        if short.upper() not in candidates:
            candidates.append(short.upper())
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


def lookup_section_key(
    section: Mapping[str, str],
    skill: str,
    key: str,
    *,
    path: Path | None = None,
    aliases: tuple[str, ...] | None = None,
) -> tuple[bool, str | None]:
    """Look up ``key`` (or its normalized alias) inside one skill section.

    Raises ConfigError if two aliases for the same logical key both appear in the
    same section with conflicting entries.
    """
    if aliases is None:
        aliases = key_aliases(skill, key)
    found = [alias for alias in aliases if alias in section]
    if len(found) > 1:
        where = f"{path}: " if path is not None else ""
        names = ", ".join(repr(k) for k in found)
        raise ConfigError(
            f"{where}conflicting aliases for {key!r} in section [{skill}]: {names} "
            f"(keep only one)"
        )
    if found:
        return True, section[found[0]]
    return False, None


@dataclass(frozen=True)
class ConfigPolicy:
    """Delivery-specific names and trust policy for the common config layers."""

    env_name: Callable[[str, str], str]
    aliases: Callable[[str, str], tuple[str, ...]]
    repo_keys: Mapping[str, frozenset[str]]


_SKILL_POLICY = ConfigPolicy(env_name, key_aliases, REPO_ALLOWED_KEYS)


def explain(
    skill: str,
    key: str,
    *,
    flag: object = None,
    env: Mapping[str, str] | None = None,
    default: str | None = None,
    root: Path | str | None = None,
    repo_root: RepoRoot = None,
    allow_repo: bool = False,
    policy: ConfigPolicy = _SKILL_POLICY,
    max_rank: int = USER_RANK,
    read_sections: SectionReader = read_skills_config,
) -> Resolved:
    """Resolve the flag, env, repository and operator layers in priority order."""
    validate_skill(skill)
    validate_key(key)
    if supplied(flag):
        return Resolved(str(flag), "flag", None, FLAG_RANK)

    environ = os.environ if env is None else env
    if max_rank >= ENV_RANK:
        name = policy.env_name(skill, key)
        value = environ.get(name)
        if supplied(value):
            return Resolved(str(value), "env", name, ENV_RANK)

    if max_rank >= REPO_RANK:
        effective_repo = discover_repo_root() if repo_root is None else repo_root
        if effective_repo:
            repo_cfg = repo_skills_config_path(effective_repo)
            if repo_cfg is not None:
                section = read_sections(repo_cfg, allow_structured_tables=False).get(skill)
                if section is not None:
                    _validate_repo_section(section, skill, repo_cfg, policy)
                    allowed = policy.repo_keys.get(skill, frozenset())
                    if allow_repo and any(key in policy.aliases(skill, canonical) for canonical in allowed):
                        hit, val = lookup_section_key(section, skill, key, path=repo_cfg, aliases=policy.aliases(skill, key))
                        if hit and supplied(val):
                            return Resolved(val, "config", str(repo_cfg), REPO_RANK)

    if max_rank >= USER_RANK:
        user_cfg = find_stem_file(hoa_config_dir(root=root, env=environ), SKILLS_STEM)
        if user_cfg is not None:
            section = read_sections(user_cfg, allow_structured_tables=True).get(skill)
            if section is not None:
                hit, val = lookup_section_key(section, skill, key, path=user_cfg, aliases=policy.aliases(skill, key))
                if hit and supplied(val):
                    return Resolved(val, "config", str(user_cfg), USER_RANK)

    return Resolved(default, "default", None)


if TYPE_CHECKING:  # a `str` default rules out None
    @overload
    def resolve(
        skill: str, key: str, *, default: str, flag: object = None,
        env: Mapping[str, str] | None = None, root: Path | str | None = None,
        repo_root: RepoRoot = None, allow_repo: bool = False,
    ) -> str: ...
    @overload
    def resolve(
        skill: str, key: str, *, default: str | None = None, flag: object = None,
        env: Mapping[str, str] | None = None, root: Path | str | None = None,
        repo_root: RepoRoot = None, allow_repo: bool = False,
    ) -> str | None: ...


def resolve(
    skill: str,
    key: str,
    *,
    flag: object = None,
    env: Mapping[str, str] | None = None,
    default: str | None = None,
    root: Path | str | None = None,
    repo_root: RepoRoot = None,
    allow_repo: bool = False,
) -> str | None:
    """The value for one key: flag -> env -> repo .hoa/skills.* -> user hoa/skills.* -> default."""
    return explain(
        skill,
        key,
        flag=flag,
        env=env,
        default=default,
        root=root,
        repo_root=repo_root,
        allow_repo=allow_repo,
    ).value


def _origin(resolved: Resolved) -> str:
    if resolved.source == "env":
        return f"env {resolved.detail}"
    if resolved.source == "config":
        return f"config {resolved.detail}"
    return resolved.source


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Resolve one skill configuration key and print its provenance.",
        epilog="Order: CLI flag -> environment variable -> <repo>/.hoa/skills.{toml,json,yaml,yml} "
               "-> $XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml} (fallback ~/.config/hoa/) -> default.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--skill", required=True, help="skill section name in skills.toml")
    parser.add_argument("--key", required=True, help="config key")
    parser.add_argument("--flag", default=None, help="simulate a CLI flag value")
    parser.add_argument("--default", default=None, help="documented default")
    parser.add_argument("--root", default=None,
                        help="config base directory (default: XDG_CONFIG_HOME or ~/.config)")
    parser.add_argument("--repo-root", default=None,
                        help="optional repository root for <repo>/.hoa/skills.* overrides")
    args = parser.parse_args(argv)
    try:
        resolved = explain(
            args.skill,
            args.key,
            flag=args.flag,
            default=args.default,
            root=args.root,
            repo_root=args.repo_root,
            allow_repo=True,
        )
    except ConfigError as error:
        print(f"skill_config: {error}", file=sys.stderr)
        return 1
    value = "(unset)" if resolved.value is None else resolved.value
    print(f"{args.key}={value} (from {_origin(resolved)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
