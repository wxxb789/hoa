"""Cross-language parity and Hermes plugin contract tests for dsv41f-enhance."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

PKG_ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = PKG_ROOT / "spec"
HERMES_DIR = PKG_ROOT / "adapters" / "hermes"
TESTS_DIR = Path(__file__).resolve().parent
_BASE_VECTORS = json.loads((TESTS_DIR / "vectors.json").read_text(encoding="utf-8"))
_L27_VECTORS = json.loads((TESTS_DIR / "vectors-l27.json").read_text(encoding="utf-8"))
VECTORS = {
    "modelCases": _BASE_VECTORS["modelCases"],
    "guardCases": [*_BASE_VECTORS["guardCases"], *_L27_VECTORS["guardCases"]],
}


def _load_hermes_plugin() -> Any:
    """Load adapters/hermes as a proper package so relative imports work without mutating sys.path."""
    pkg_name = "hoa_dsv41f_hermes_plugin"
    if pkg_name in sys.modules:
        return sys.modules[pkg_name]
    spec = importlib.util.spec_from_file_location(
        pkg_name,
        HERMES_DIR / "__init__.py",
        submodule_search_locations=[str(HERMES_DIR)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = module
    spec.loader.exec_module(module)
    return module


HERMES_PLUGIN = _load_hermes_plugin()


class FakeHermesContext:
    def __init__(self, supported_hooks: set[str] | None = None) -> None:
        self.supported_hooks = supported_hooks
        self.hooks: dict[str, Any] = {}

    def register_hook(self, name: str, callback: Any) -> None:
        if self.supported_hooks is not None and name not in self.supported_hooks:
            raise ValueError(f"unsupported hook: {name}")
        self.hooks[name] = callback


def test_hermes_plugin_yaml_manifest_valid() -> None:
    manifest = yaml.safe_load((HERMES_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "dsv41f-enhance"
    assert manifest["kind"] == "standalone"
    assert "pre_tool_call" in manifest["provides_hooks"]
    assert "pre_llm_call" in manifest["provides_hooks"]


def test_spec_prompt_byte_budgets() -> None:
    rules = HERMES_PLUGIN.load_rules()
    core_bytes = len((SPEC_DIR / rules["prompt"]["coreFile"]).read_bytes())
    assert 0 < core_bytes <= rules["prompt"]["maxCoreBytes"]
    for stack in rules["prompt"]["stacks"]:
        stack_bytes = len((SPEC_DIR / stack["file"]).read_bytes())
        assert 0 < stack_bytes <= rules["prompt"]["maxStackBytes"]


@pytest.mark.parametrize(
    "case",
    VECTORS["modelCases"],
    ids=[case["name"] for case in VECTORS["modelCases"]],
)
def test_model_matcher_parity(case: dict[str, Any]) -> None:
    actual = HERMES_PLUGIN.is_dsv41f_model(
        case["modelId"],
        case.get("providerId"),
        env=case.get("env", {}),
    )
    assert actual is case["expected"]


@pytest.mark.parametrize(
    "case",
    VECTORS["guardCases"],
    ids=[case["name"] for case in VECTORS["guardCases"]],
)
def test_shell_guard_parity(case: dict[str, Any]) -> None:
    verdict = HERMES_PLUGIN.inspect_tool_call(
        case["tool"],
        case["args"],
        env={},
    )
    assert verdict["action"] == case["action"]
    if case["action"] == "block":
        assert verdict["ruleId"] == case["ruleId"]
        assert len(verdict["reason"]) > 10


def test_stack_overlay_detection(tmp_path: Path) -> None:
    rules = HERMES_PLUGIN.load_rules()
    core_text = (SPEC_DIR / rules["prompt"]["coreFile"]).read_text(encoding="utf-8").strip()
    stack_texts = {
        s["id"]: (SPEC_DIR / s["file"]).read_text(encoding="utf-8").strip()
        for s in rules["prompt"]["stacks"]
    }

    assert HERMES_PLUGIN.detect_workspace_stacks(tmp_path) == []
    base = HERMES_PLUGIN.build_prompt_addon(tmp_path)
    assert base == core_text

    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "Service.csproj").write_text("", encoding="utf-8")
    assert HERMES_PLUGIN.detect_workspace_stacks(tmp_path) == ["python", "dotnet"]
    addon = HERMES_PLUGIN.build_prompt_addon(tmp_path)
    assert addon == "\n\n".join([core_text, stack_texts["python"], stack_texts["dotnet"]])


def test_kill_switch_short_circuits_before_loading_broken_spec(tmp_path: Path) -> None:
    missing_spec = tmp_path / "does-not-exist"
    assert (
        HERMES_PLUGIN.is_dsv41f_model(
            "deepseek-v4.1-flash",
            "deepseek",
            env={"HOA_DSV41F_ENHANCE_DISABLE": "1"},
            spec_dir=missing_spec,
        )
        is False
    )
    assert HERMES_PLUGIN.inspect_tool_call(
        "bash",
        {"command": "echo hi > out.py"},
        env={"HOA_DSV41F_ENHANCE_DISABLE": "1"},
        spec_dir=missing_spec,
    ) == {"action": "allow"}


def test_hermes_register_gating_and_hooks(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("", encoding="utf-8")
    ctx = FakeHermesContext()
    HERMES_PLUGIN.register(ctx)
    assert "pre_llm_call" in ctx.hooks
    assert "pre_api_request" in ctx.hooks
    assert "pre_tool_call" in ctx.hooks

    # Non-DSv4.1F session: zero context injection, zero tool blocks.
    assert (
        ctx.hooks["pre_llm_call"](
            session_id="s-other",
            model="example-model-a",
            context="Existing context",
            cwd=str(tmp_path),
        )
        is None
    )
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-other",
            tool_name="bash",
            tool_args={"command": "echo hi > out.go"},
        )
        is None
    )

    # DSv4.1F session: pre_llm_call returns Hermes's `context` field (not `system_prompt`).
    expected_addon = HERMES_PLUGIN.build_prompt_addon(tmp_path)
    prompt_res = ctx.hooks["pre_llm_call"](
        session_id="s-ds",
        model="deepseek/deepseek-v4.1-flash-preview",
        cwd=str(tmp_path),
    )
    assert prompt_res is not None
    assert set(prompt_res.keys()) == {"context"}
    assert prompt_res["context"] == expected_addon

    # Idempotent when context already contains the addon.
    assert (
        ctx.hooks["pre_llm_call"](
            session_id="s-ds",
            model="deepseek/deepseek-v4.1-flash-preview",
            context=prompt_res["context"],
            cwd=str(tmp_path),
        )
        is None
    )

    block_res = ctx.hooks["pre_tool_call"](
        session_id="s-ds",
        tool_name="terminal",
        tool_args={"command": 'gh pr create --body "Fix `bug`"'},
    )
    assert block_res is not None
    assert block_res["block"] is True
    assert block_res["rule_id"] == "L34"

    # Safe single-quoted CLI argument is allowed.
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-ds",
            tool_name="terminal",
            tool_args={"command": "gh pr create --body 'Fix `bug`'"},
        )
        is None
    )

    # Unknown explicit session_id must not borrow another session's DSv4.1F state.
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-unknown",
            tool_name="terminal",
            tool_args={"command": "echo hi > out.go"},
        )
        is None
    )


def test_hermes_pre_api_request_tracks_model_only_without_unsupported_fields() -> None:
    ctx = FakeHermesContext(supported_hooks={"pre_api_request", "pre_tool_call"})
    HERMES_PLUGIN.register(ctx)
    assert set(ctx.hooks.keys()) == {"pre_api_request", "pre_tool_call"}

    # pre_api_request records model state and returns None (no unsupported prompt fields).
    res = ctx.hooks["pre_api_request"]({"session_id": "s1", "model": "dsv41f"})
    assert res is None

    # Tracked model from pre_api_request arms pre_tool_call for that session.
    block_res = ctx.hooks["pre_tool_call"](
        {"session_id": "s1", "tool_name": "bash", "tool_args": {"command": "echo x > a.py"}}
    )
    assert block_res is not None
    assert block_res["block"] is True
    assert block_res["rule_id"] == "L27"


def test_hermes_core_modules_split_under_loc_budget() -> None:
    for py_file in sorted(HERMES_DIR.glob("*.py")):
        loc = len(py_file.read_text(encoding="utf-8").splitlines())
        assert loc <= 600, f"{py_file.name} exceeds 600 LOC ({loc})"

    # PowerShell $((...)) is still a real subexpression (not POSIX arithmetic).
    tokens = HERMES_PLUGIN.parse_shell_quotes(
        'gh pr create --body "Val $((1 + 2))"',
        powershell=True,
    )
    body_word = [tok for tok in tokens if tok["kind"] == "word"][4]
    assert body_word["spans"][0]["hasUnescapedCommandSub"] is True
