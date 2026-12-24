"""Hermes request steering and guard behavior against the bundled spec."""

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
SPEC = PKG / "spec"
SUFFIX = (SPEC / "prompts" / "user-turn-suffix.md").read_text(encoding="utf-8").strip()
RULES = json.loads((SPEC / "rules.json").read_text(encoding="utf-8"))
VECTORS = json.loads(Path(__file__).with_name("vectors.json").read_text(encoding="utf-8"))
L27 = json.loads(Path(__file__).with_name("vectors-l27.json").read_text(encoding="utf-8"))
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
        self.hooks = {}
        self.middleware = {}

    def register_hook(self, name, callback):
        self.hooks[name] = callback

    def register_middleware(self, name, callback):
        self.middleware[name] = callback


def register(plugin=PLUGIN):
    ctx = HermesContext()
    plugin.register(ctx)
    return ctx


@pytest.mark.parametrize("case", VECTORS["modelCases"], ids=lambda case: case["name"])
def test_model_gate(case):
    run = register().middleware["llm_request"]
    request = {"model": case["modelId"], "messages": [{"role": "user", "content": "Build"}]}
    result = run(request=request, model=case["modelId"], session_id="sample")
    if case["expected"]:
        assert result["request"]["messages"][0]["content"] == f"Build\n\n{SUFFIX}"
    else:
        assert result is None


@pytest.mark.parametrize("case", VECTORS["guardCases"] + L27["guardCases"], ids=lambda case: case["name"])
def test_shell_guard_vectors(case):
    result = PLUGIN.inspect_tool_call(case["tool"], case["args"], RULES["guard"])
    assert result["action"] == case["action"]
    if case["action"] == "block":
        assert result["ruleId"] == case["ruleId"]


@pytest.mark.parametrize("text", ['{\n  "private": private-fragment', '{}', '{"models":[123]}', '{"large":' + '1' * (sys.int_info.default_max_str_digits + 1) + '}'])
def test_malformed_rules_fail_open(tmp_path, caplog, text):
    shutil.copytree(PKG / "adapters", tmp_path / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(SPEC, tmp_path / "spec")
    rules = tmp_path / "spec" / "rules.json"
    rules.write_text(text, encoding="utf-8")
    ctx = register(load_plugin(tmp_path, "hoa_flash_hermes_broken"))
    assert not ctx.hooks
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


def test_hermes_gates_the_actual_request_and_honors_opt_out(monkeypatch):
    ctx = register()
    middleware = ctx.middleware["llm_request"]
    before = ctx.hooks["pre_tool_call"]
    observer = ctx.hooks["pre_api_request"]
    call = {"session_id": "sample", "tool_name": "bash", "tool_args": {"command": "echo hi > out.txt"}}
    request = {"model": FLASH, "messages": [{"role": "user", "content": "Build"}]}
    observer(session_id="sample", model=FLASH)
    assert before(**call)["rule_id"] == "L27"
    assert middleware(request={**request, "model": OTHER}, model=FLASH, session_id="sample") is None
    assert before(**call) is None
    monkeypatch.setenv("HOA_DSV41F_STEER", "off")
    assert middleware(request=request, model=FLASH, session_id="sample") is None
    assert before(**call)["rule_id"] == "L27"
    monkeypatch.setenv("HOA_DSV41F_ENHANCE_DISABLE", "1")
    assert before(**call) is None
