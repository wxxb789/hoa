"""Exercise the Hermes middleware at its outbound request boundary."""

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
SPEC = PKG / "spec"
SUFFIX = (SPEC / "prompts" / "user-turn-suffix.md").read_text(encoding="utf-8").strip()
FLASH = "deepseek-v4.1-flash"
OTHER = "example-model-a"


def load_plugin(directory, name):
    spec = importlib.util.spec_from_file_location(name, directory / "adapters" / "hermes" / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        for key in list(sys.modules):
            if key == name or key.startswith(name + "."):
                del sys.modules[key]
    return module


PLUGIN = load_plugin(PKG, "hoa_flash_hermes")


class HermesContext:
    def __init__(self):
        self.middleware = {}

    def register_middleware(self, name, callback):
        self.middleware[name] = callback


def register(plugin=PLUGIN):
    ctx = HermesContext()
    plugin.register(ctx)
    return ctx


@pytest.mark.parametrize("text", ['{\n  "private": private-fragment', '{}', '{"models":[123]}', '{"large":' + '1' * (sys.int_info.default_max_str_digits + 1) + '}'])
def test_malformed_rules_fail_open(tmp_path, caplog, text):
    shutil.copytree(PKG / "adapters", tmp_path / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(SPEC, tmp_path / "spec")
    rules = tmp_path / "spec" / "rules.json"
    rules.write_text(text, encoding="utf-8")
    ctx = register(load_plugin(tmp_path, "hoa_flash_hermes_broken"))
    assert not ctx.middleware
    (record,) = caplog.records
    warning = record.getMessage()
    assert str(rules) in warning
    assert "private-fragment" not in warning
    if "private-fragment" in text:
        with pytest.raises(json.JSONDecodeError) as error:
            json.loads(text)
        assert f"line {error.value.lineno}, column {error.value.colno}" in warning


def test_hermes_steering_preserves_the_serialized_prefix():
    middleware = register().middleware["llm_request"]

    def steer(messages):
        return middleware(request={"model": FLASH, "messages": messages}, model=FLASH, session_id="sample")

    original_part = {"type": "text", "text": "Check this"}
    prior = [{"role": "user", "content": [original_part]}, {"role": "assistant", "content": "Checked"}]
    generated = [
        {"role": "user", "content": "Agent follow-up", "attribution": "agent"},
        {"role": "user", "content": "Host context", "synthetic": True},
        {"role": "user", "content": "Runtime context", "source": {"kind": "plugin"}},
    ]
    question = {"role": "user", "content": "Fix it"}
    current = [*prior, *generated, question]
    previous = steer(prior)["request"]["messages"]
    steered = steer(current)["request"]["messages"]
    assert json.dumps(steered[:len(prior)]).encode() == json.dumps(previous).encode()
    assert steered[len(prior):-1] == generated
    assert steered[-1]["content"] == f"Fix it\n\n{SUFFIX}"
    assert question["content"] == "Fix it"
    assert original_part["text"] == "Check this"
    assert steer(steered) is None


@pytest.mark.parametrize("request_model", [FLASH, "example-provider/deepseek-v4.1-flash-fast#high", OTHER, "deepseek-v4.1-flash-free", None])
def test_hermes_prefers_the_request_model(request_model):
    middleware = register().middleware["llm_request"]
    messages = [{"role": "user", "content": [{"type": "input_text", "text": "Build"}]}]
    request = {"input": messages, "model": request_model}
    result = middleware(request=request, model=FLASH)
    if request_model in (OTHER, "deepseek-v4.1-flash-free"):
        assert result is None
    else:
        assert result["request"]["input"][0]["content"] == [
            {"type": "input_text", "text": f"Build\n\n{SUFFIX}"}
        ]
        assert messages[0]["content"][0]["text"] == "Build"


@pytest.mark.parametrize("key, value", [("HOA_DSV41F_STEER", "off"), ("HOA_DSV41F_ENHANCE_DISABLE", "1")])
def test_hermes_honors_opt_out(monkeypatch, key, value):
    middleware = register().middleware["llm_request"]
    prompt = {"model": FLASH, "messages": [{"role": "user", "content": "Build"}]}
    with monkeypatch.context() as env:
        env.setenv(key, value)
        assert middleware(request=prompt) is None
    assert middleware(request=prompt)["request"]["messages"][0]["content"] == f"Build\n\n{SUFFIX}"


def test_hermes_debug_log_is_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    path = tmp_path / "hoa" / "dsv41f" / "steering.jsonl"
    request = {"model": FLASH, "messages": [{"role": "user", "content": "Check primary"}]}
    monkeypatch.delenv("HOA_DSV41F_DEBUG", raising=False)
    assert register().middleware["llm_request"](request=request) is not None
    assert not path.exists()

    monkeypatch.setenv("HOA_DSV41F_DEBUG", "1")
    run = register().middleware["llm_request"]
    result = run(request=request)
    assert run(request=result["request"]) is None
    (event,) = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
    assert event.pop("timestamp")
    assert event == {"event": "suffix_injected", "adapter": "hermes", "model": FLASH}
