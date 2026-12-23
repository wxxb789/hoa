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
    suffix_bytes = len((SPEC_DIR / rules["prompt"]["userTurnSuffixFile"]).read_bytes())
    assert 0 < suffix_bytes <= rules["prompt"]["maxUserTurnSuffixBytes"]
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


def test_hermes_register_gating_and_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HOA_DSV41F_STEER", raising=False)
    monkeypatch.delenv("HOA_DSV41F_SYSTEM_PROMPT", raising=False)
    (tmp_path / "go.mod").write_text("", encoding="utf-8")
    ctx = FakeHermesContext()
    HERMES_PLUGIN.register(ctx)
    assert "pre_llm_call" in ctx.hooks
    assert "pre_api_request" in ctx.hooks
    assert "pre_tool_call" in ctx.hooks
    assert "post_tool_call" in ctx.hooks
    # Do NOT register on_session_end (which fires per-turn in Hermes, not per-session end).
    assert "on_session_end" not in ctx.hooks

    # Non-DSv4.1F session: zero context injection, zero message mutation, zero tool blocks.
    other_msgs = [{"role": "user", "content": "Hello"}]
    assert (
        ctx.hooks["pre_llm_call"](
            session_id="s-other",
            model="example-model-a:high",
            context="Existing context",
            messages=other_msgs,
            cwd=str(tmp_path),
        )
        is None
    )
    assert other_msgs == [{"role": "user", "content": "Hello"}]
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-other",
            tool_name="bash",
            tool_args={"command": "echo hi > out.go"},
        )
        is None
    )

    # DSv4.1F session (default): pre_llm_call MUST NOT emit {"context": ...} steering by default
    # because native Hermes persists pre_llm_call context as a replay sidecar across later turns
    # and SOTA fallbacks. pre_api_request is observer-only (returns None).
    default_llm_res = ctx.hooks["pre_llm_call"](
        session_id="s-ds",
        model="opendesign/deepseek-v4.1-flash-1214:high",
        cwd=str(tmp_path),
    )
    assert default_llm_res is None

    # pre_api_request is observer-only (never returns dead messages/request dicts).
    assert (
        ctx.hooks["pre_api_request"](
            session_id="s-ds",
            model="opendesign/deepseek-v4.1-flash-1214:high",
            request={
                "model": "opendesign/deepseek-v4.1-flash-1214:high",
                "messages": [{"role": "user", "content": "Fix bug"}],
            },
        )
        is None
    )

    # Opt-in host-level context via HOA_DSV41F_SYSTEM_PROMPT=on returns only the system addon.
    monkeypatch.setenv("HOA_DSV41F_SYSTEM_PROMPT", "on")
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
    monkeypatch.delenv("HOA_DSV41F_SYSTEM_PROMPT", raising=False)

    # Bidirectional model switching: Flash -> SOTA disables guards, SOTA -> Flash re-arms guards.
    assert (
        ctx.hooks["pre_llm_call"](
            session_id="s-ds",
            model="example-provider/example-model-b:high",
            cwd=str(tmp_path),
        )
        is None
    )
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-ds",
            tool_name="terminal",
            tool_args={"command": 'gh pr create --body "Fix `bug`"'},
        )
        is None
    )
    assert (
        ctx.hooks["pre_llm_call"](
            session_id="s-ds",
            model="opendesign/deepseek-v4.1-flash:high",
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
    # Native Hermes plugins.py requires "message" for pre_tool_call blocks to take effect.
    assert isinstance(block_res["message"], str) and len(block_res["message"]) > 10
    assert block_res["message"] == block_res["reason"]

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

    # pre_api_request records model state and returns None when no messages payload is present.
    res = ctx.hooks["pre_api_request"]({"session_id": "s1", "model": "dsv41f:high"})
    assert res is None

    # Tracked model from pre_api_request arms pre_tool_call for that session.
    block_res = ctx.hooks["pre_tool_call"](
        {"session_id": "s1", "tool_name": "bash", "tool_args": {"command": "echo x > a.py"}}
    )
    assert block_res is not None
    assert block_res["block"] is True
    assert block_res["rule_id"] == "L27"
    assert block_res["message"] == block_res["reason"]


def test_hermes_worktree_guard_loop_breaker_and_debug_telemetry(tmp_path: Path) -> None:
    import subprocess

    main_dir = tmp_path / "main"
    wt_dir = tmp_path / "linked-wt"
    sub_dir = main_dir / "submod"
    main_dir.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=main_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=main_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=main_dir, check=True)
    (main_dir / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=main_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=main_dir, check=True)
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "feat-wt", str(wt_dir)],
        cwd=main_dir,
        check=True,
    )
    mod_gitdir = main_dir / ".git" / "modules" / "submod"
    mod_gitdir.mkdir(parents=True)
    (mod_gitdir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    sub_dir.mkdir()
    (sub_dir / ".git").write_text("gitdir: ../.git/modules/submod\n", encoding="utf-8")

    assert HERMES_PLUGIN.is_linked_git_worktree(wt_dir) is True
    assert HERMES_PLUGIN.is_linked_git_worktree(main_dir) is False
    assert HERMES_PLUGIN.is_linked_git_worktree(sub_dir) is False

    ctx = FakeHermesContext()
    HERMES_PLUGIN.register(ctx)
    # Unknown cwd: WT1 must NOT falsely block a relative path when session/tool cwd is absent.
    ctx.hooks["pre_api_request"](
        {"session_id": "s-no-cwd", "model": "opendesign/deepseek-v4.1-flash:high"}
    )
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-no-cwd",
            tool_name="edit",
            tool_args={"path": "src/main.py"},
        )
        is None
    )

    ctx.hooks["pre_api_request"](
        {"session_id": "s-wt", "model": "opendesign/deepseek-v4.1-flash:high", "cwd": str(wt_dir)}
    )

    # Two WT1 blocks followed by native Hermes post_tool_call(status="blocked") must count
    # as 2 strikes total (NOT 4 via double-counting), so an absolute edit on attempt 3 succeeds.
    for i in range(2):
        wt_block = ctx.hooks["pre_tool_call"](
            session_id="s-wt",
            call_id=f"wt-{i}",
            tool_name="edit",
            tool_args={"path": "src/main.py"},
        )
        assert wt_block is not None
        assert wt_block["block"] is True
        assert wt_block["rule_id"] == "WT1"
        assert wt_block["message"] == wt_block["reason"]
        assert str((wt_dir / "src/main.py").resolve()) in wt_block["message"]
        # Native Hermes emits post_tool_call with status="blocked" (both with and without call_id).
        ctx.hooks["post_tool_call"](
            session_id="s-wt",
            call_id=f"wt-{i}" if i == 0 else None,
            tool_name="edit",
            tool_args={"path": "src/main.py"},
            status="blocked",
        )
    abs_main = str((wt_dir / "src/main.py").resolve())
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-wt",
            tool_name="edit",
            tool_args={"path": abs_main},
        )
        is None
    )

    abs_target = str((wt_dir / "src/other.py").resolve())
    # Verify post_tool_call detects status="error", result={"success": False}, and is_error=True.
    failure_payloads = [
        {"status": "error"},
        {"result": {"success": False}},
        {"is_error": True},
    ]
    for payload in failure_payloads:
        assert (
            ctx.hooks["pre_tool_call"](
                session_id="s-wt",
                tool_name="edit",
                tool_args={"path": abs_target},
            )
            is None
        )
        ctx.hooks["post_tool_call"](
            session_id="s-wt",
            tool_name="edit",
            tool_args={"path": abs_target},
            **payload,
        )

    loop_block = ctx.hooks["pre_tool_call"](
        session_id="s-wt",
        tool_name="edit",
        tool_args={"path": abs_target},
    )
    assert loop_block is not None
    assert loop_block["block"] is True
    assert loop_block["rule_id"] == "LP1"
    assert loop_block["message"] == loop_block["reason"]

    # Reading the file with OMP :50-100:raw selector clears the streak.
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-wt",
            tool_name="read",
            tool_args={"path": f"{abs_target}:50-100:raw"},
        )
        is None
    )
    assert (
        ctx.hooks["pre_tool_call"](
            session_id="s-wt",
            tool_name="edit",
            tool_args={"path": abs_target},
        )
        is None
    )

    # Debug telemetry opt-in.
    captured: list[str] = []
    HERMES_PLUGIN.emit_debug_log("hermes", "loaded", env={}, sink=captured.append)
    assert captured == []
    HERMES_PLUGIN.emit_debug_log(
        "hermes",
        "user_suffix_injected",
        {"profile": "deepseek-v4.1-flash"},
        env={"HOA_DSV41F_DEBUG": "1"},
        sink=captured.append,
    )
    assert len(captured) == 1
    assert "[dsv41f-enhance:debug]" in captured[0]
    assert '"event":"user_suffix_injected"' in captured[0]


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
