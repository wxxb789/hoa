"""Exact base-model gating for a registered Hermes adapter."""

import os

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})
_EFFORT = frozenset({"low", "medium", "high", "max"})


def create_model_lookup(models):
    allowlist = frozenset(models)

    def lookup(model_id: str | None) -> bool:
        if not isinstance(model_id, str) or os.environ.get("HOA_DSV41F_ENHANCE_DISABLE", "").strip().lower() in _TRUE:
            return False
        if model_id in allowlist:
            return True
        name = model_id.strip().lower().rsplit("/", 1)[-1]
        base, separator, effort = name.replace("#", ":", 1).partition(":")
        return base in allowlist and (not separator or effort in _EFFORT)

    return lookup


def steering_enabled() -> bool:
    return os.environ.get("HOA_DSV41F_STEER", "").strip().lower() not in _FALSE
