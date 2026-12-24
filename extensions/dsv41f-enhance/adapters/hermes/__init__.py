"""Steer DeepSeek Flash only at Hermes's outbound request boundary."""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

_LOGGER = logging.getLogger(__name__)
_SPEC = Path(__file__).resolve().parents[2] / "spec"
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})
_EFFORT = frozenset({"low", "medium", "high", "max"})


def _matches(model, models):
    if not isinstance(model, str):
        return False
    if model in models:
        return True
    name = model.strip().lower().rsplit("/", 1)[-1]
    base, separator, effort = name.replace("#", ":", 1).partition(":")
    return base in models and (not separator or effort in _EFFORT)


def _append(text, suffix):
    sep = "" if text.endswith("\n\n") else "\n" if text.endswith("\n") else "\n\n"
    return text + sep + suffix


def _rewrite(content, suffix):
    if isinstance(content, str):
        return _append(content, suffix) if content.strip() and suffix not in content else content
    if not isinstance(content, list):
        return content
    last = None
    for i, part in enumerate(content):
        if not isinstance(part, dict) or part.get("type") not in (None, "text", "input_text"):
            continue
        text = part.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        if suffix in text:
            return content
        last = i
    if last is None:
        return content
    parts = content.copy()
    parts[last] = {**content[last], "text": _append(content[last]["text"], suffix)}
    return parts


def _steer(messages, suffix):
    result = None
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        if msg.get("synthetic") or msg.get("attribution") == "agent":
            continue
        source = msg.get("source")
        if isinstance(source, dict) and isinstance(source.get("kind"), str) and source["kind"] != "user":
            continue
        content = msg.get("content")
        next_content = _rewrite(content, suffix)
        if next_content is not content:
            if result is None:
                result = messages.copy()
            result[i] = {**msg, "content": next_content}
    return result


def _suffix_logger():
    if os.environ.get("HOA_DSV41F_DEBUG") != "1":
        return None
    state = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state.is_absolute():
        state = Path.home() / ".local" / "state"
    path = state / "hoa" / "dsv41f" / "steering.jsonl"
    failed = False

    def log(model):
        nonlocal failed
        if failed:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            event = {"timestamp": datetime.now(timezone.utc).isoformat(), "event": "suffix_injected", "adapter": "hermes", "model": model}
            with open(path, "a", encoding="utf-8", opener=lambda file, flags: os.open(file, flags, 0o600)) as stream:
                stream.write(json.dumps(event) + "\n")
        except OSError as error:
            failed = True
            _LOGGER.warning("dsv41f-enhance: %s: debug log write failed (errno %s)", path, error.errno)

    return log


def register(ctx):
    path = _SPEC / "rules.json"
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))
        models = rules.get("models") if isinstance(rules, dict) else None
        if not isinstance(models, list) or not all(isinstance(model, str) for model in models):
            _LOGGER.warning("dsv41f-enhance: %s: invalid models; plugin disabled", path)
            return
        models = frozenset(models)
        path = _SPEC / "prompts" / "user-turn-suffix.md"
        suffix = path.read_text(encoding="utf-8").strip()
    except json.JSONDecodeError as error:
        _LOGGER.warning("dsv41f-enhance: %s: invalid JSON at line %d, column %d; plugin disabled", path, error.lineno, error.colno)
        return
    except (ValueError, RecursionError, OSError) as error:
        _LOGGER.warning("dsv41f-enhance: %s: cannot load spec (%s); plugin disabled", path, type(error).__name__)
        return

    log_suffix = _suffix_logger()

    def llm_request(*, request, model=None, **_):
        model_id = request.get("model") or model
        if not suffix or not _matches(model_id, models):
            return None
        if os.environ.get("HOA_DSV41F_ENHANCE_DISABLE", "").strip().lower() in _TRUE:
            return None
        if os.environ.get("HOA_DSV41F_STEER", "").strip().lower() in _FALSE:
            return None
        for key in ("messages", "input"):
            messages = request.get(key)
            if isinstance(messages, list):
                next_messages = _steer(messages, suffix)
                if next_messages is not None:
                    if log_suffix is not None:
                        log_suffix(model_id)
                    return {"request": {**request, key: next_messages}, "source": "dsv41f-enhance"}
                break
        return None

    ctx.register_middleware("llm_request", llm_request)
