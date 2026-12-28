"""User-owned personal skill base, composer, and evidence-backed proposal loop."""

from importlib import import_module
from typing import Any

HOSTS = ("claude", "omp", "pi", "codex", "opencode")

_EXPORTS = {
    "DEFAULT_CAPABILITIES": ".skillfile",
    "HIDDEN_KEY": ".routing",
    "MANIFEST_NAME": ".skillfile",
    "MANIFEST_SCHEMA": ".skillfile",
    "PROPOSAL_SCHEMA_VERSION": "..proposal_record",
    "PersonalError": "..skill_rules",
    "apply_proposal": ".proposal",
    "check_skills_root": ".graph",
    "discover_skills": ".compose",
    "host_model_visible": ".routing",
    "host_visible_names": ".routing",
    "init_skill": ".compose",
    "inspect_root": ".graph",
    "load_proposal": "..proposal_record",
    "plan_proposal": ".proposal",
    "rollback_skill": ".snapshots",
    "route_skills": ".compose",
    "update_skill": ".compose",
    "validate_proposal_record": "..proposal_record",
    "validate_proposal_triggers": ".proposal",
    "visible_footprint": ".routing",
}
__all__ = sorted(["HOSTS", *_EXPORTS])


def __getattr__(name: str) -> Any:  # noqa: ANN401  lazy re-export: the type is the target's
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(globals().keys() | _EXPORTS.keys())
