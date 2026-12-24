"""Spec loader and caching for the Hermes dsv41f-enhance adapter."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_SPEC_CACHE: dict[Path, dict[str, Any]] = {}
_TEXT_CACHE: dict[Path, str] = {}


class _RulesShapeError(ValueError):
    pass


def _validate_rules(rules: Any) -> None:
    def require(valid: bool, field: str) -> None:
        if not valid:
            raise _RulesShapeError(f"invalid {field}")

    def strings(value: Any) -> bool:
        return isinstance(value, list) and all(isinstance(item, str) for item in value)

    require(isinstance(rules, dict), "rules object")
    env = rules.get("env")
    require(
        isinstance(env, dict) and isinstance(env.get("disableVar"), str) and bool(env["disableVar"]),
        "env.disableVar",
    )
    require(strings(env.get("truthyValues")), "env.truthyValues")
    require("falsyValues" not in env or strings(env["falsyValues"]), "env.falsyValues")
    for key in ("extraModelsVar", "steerVar", "systemPromptVar"):
        require(key not in env or isinstance(env[key], str), f"env.{key}")

    model = rules.get("model")
    require(isinstance(model, dict) and strings(model.get("allowlist")), "model.allowlist")
    require(isinstance(model.get("profiles"), dict), "model.profiles")
    for key in ("tagSuffixes", "effortSuffixes", "effortDelimiters"):
        require(key not in model or strings(model[key]), f"model.{key}")
    for model_id in model["allowlist"]:
        profile = model["profiles"].get(model_id)
        require(isinstance(profile, dict), "model.profiles entry for allowlisted model")
        for key in (
            "canonicalPrefixes", "exactAliases", "providerScopedPrefixes",
            "providerScopedExactAliases", "allowedVariantTokens",
        ):
            require(key not in profile or strings(profile[key]), f"model.profiles.{key}")

    require(isinstance(rules.get("prompt"), dict), "prompt")
    guard = rules.get("guard")
    require(isinstance(guard, dict) and isinstance(guard.get("rules"), dict), "guard.rules")
    for key in ("L27", "L28", "L34"):
        require(isinstance(guard["rules"].get(key), dict), f"guard.rules.{key}")


def resolve_spec_dir(
    spec_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve canonical spec directory (explicit -> env var -> local -> repo)."""
    effective_env = os.environ if env is None else env
    if spec_dir is not None and str(spec_dir).strip():
        return Path(spec_dir).expanduser().resolve()

    from_env = effective_env.get("HOA_DSV41F_ENHANCE_SPEC_DIR", "").strip()
    if from_env:
        return Path(from_env).expanduser().resolve()

    here = Path(__file__).resolve().parent
    local_spec = here / "spec"
    if (local_spec / "rules.json").is_file():
        return local_spec

    return here.parent.parent / "spec"


def load_rules(
    spec_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load and cache canonical spec/rules.json."""
    resolved = resolve_spec_dir(spec_dir, env)
    cached = _SPEC_CACHE.get(resolved)
    if cached is not None:
        return cached
    rules_path = resolved / "rules.json"
    parsed: dict[str, Any] = json.loads(rules_path.read_text(encoding="utf-8"))
    _validate_rules(parsed)
    _SPEC_CACHE[resolved] = parsed
    return parsed


def load_rules_for_registration(logger: logging.Logger) -> tuple[Path, dict[str, Any]] | None:
    """Load the spec before registering any callbacks; never log source text."""
    spec_dir = resolve_spec_dir()
    try:
        return spec_dir, load_rules(spec_dir)
    except json.JSONDecodeError as error:
        detail = f"invalid JSON at line {error.lineno}, column {error.colno} (position {error.pos})"
    except UnicodeDecodeError as error:
        detail = f"invalid UTF-8 at byte {error.start}"
    except _RulesShapeError as error:
        detail = str(error)
    except (ValueError, RecursionError):
        # The decoder can reject oversized numbers or excessive nesting without a location.
        detail = "invalid JSON (parser did not expose a source position)"
    except OSError as error:
        detail = f"cannot read rules (errno {error.errno})"
    logger.warning("dsv41f-enhance: %s: %s; plugin disabled", spec_dir / "rules.json", detail)
    return None


def load_spec_text(
    rel_path: str,
    spec_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Load and cache a UTF-8 prompt fragment relative to the spec directory."""
    resolved = resolve_spec_dir(spec_dir, env)
    full_path = (resolved / rel_path).resolve()
    cached = _TEXT_CACHE.get(full_path)
    if cached is not None:
        return cached
    text = full_path.read_text(encoding="utf-8").strip()
    _TEXT_CACHE[full_path] = text
    return text
