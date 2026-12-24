"""Read the bundled rules once per Hermes registration."""

import json
import logging
from pathlib import Path

_SPEC = Path(__file__).resolve().parents[2] / "spec"


class _InvalidShape(ValueError):
    pass


def load_spec_for_registration(logger: logging.Logger):
    path = _SPEC / "rules.json"
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))
        models = rules.get("models") if isinstance(rules, dict) else None
        guard = rules.get("guard") if isinstance(rules, dict) else None
        if not isinstance(models, list) or not all(isinstance(model, str) for model in models):
            raise _InvalidShape("invalid models")
        if not isinstance(guard, dict) or not isinstance(guard.get("rules"), dict):
            raise _InvalidShape("invalid guard.rules")
        for rule_id in ("L27", "L28", "L34"):
            if not isinstance(guard["rules"].get(rule_id), dict):
                raise _InvalidShape(f"invalid guard.rules.{rule_id}")
        for key in ("shellTools", "commandArgKeys", "nullTargets"):
            values = guard.get(key)
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                raise _InvalidShape(f"invalid guard.{key}")
        path = _SPEC / "prompts" / "user-turn-suffix.md"
        return models, guard, path.read_text(encoding="utf-8").strip()
    except json.JSONDecodeError as error:
        detail = f"invalid JSON at line {error.lineno}, column {error.colno} (position {error.pos})"
    except UnicodeDecodeError as error:
        detail = f"invalid UTF-8 at byte {error.start}"
    except _InvalidShape as error:
        detail = str(error)
    except (ValueError, RecursionError):
        detail = "invalid spec (parser did not expose a source position)"
    except OSError as error:
        detail = f"cannot read file (errno {error.errno})"
    logger.warning("dsv41f-enhance: %s: %s; plugin disabled", path, detail)
    return None
