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
    def __init__(
        self,
        supported_hooks: set[str] | None = None,
        *,
        cwd: str | None = None,
        task_cwds: dict[str, str] | None = None,
        support_middleware: bool = True,
    ) -> None:
        self.supported_hooks = supported_hooks
        self.hooks: dict[str, Any] = {}
        self.middleware: dict[str, Any] = {}
        self._cwd = cwd
        self._task_cwds = dict(task_cwds or {})
        self._support_middleware = support_middleware

    def register_hook(self, name: str, callback: Any) -> None:
        if self.supported_hooks is not None and name not in self.supported_hooks:
            raise ValueError(f"unsupported hook: {name}")
        self.hooks[name] = callback

    def register_middleware(self, kind: str, callback: Any) -> None:
        if not self._support_middleware:
            raise ValueError(f"unsupported middleware: {kind}")
        self.middleware[kind] = callback

    def session_cwd(self) -> str:
        return self._cwd or ""

    def task_cwd(self, task_id: str) -> str | None:
        return self._task_cwds.get(task_id)


def test_hermes_plugin_yaml_manifest_valid() -> None:
    manifest = yaml.safe_load((HERMES_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "dsv41f-enhance"
    assert manifest["kind"] == "standalone"
    assert "pre_tool_call" in manifest["provides_hooks"]
    assert "pre_llm_call" in manifest["provides_hooks"]
    assert "on_session_finalize" in manifest["provides_hooks"]
    assert "on_session_delete" in manifest["provides_hooks"]
    assert "llm_request" in manifest["provides_middleware"]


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


@pytest.mark.parametrize("model_id", ["example-model-b", "deepseek-v4.1-flash"])
def test_hermes_malformed_rules_fail_open(
    model_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    source = '{\n  "private": private-fragment'
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(source, encoding="utf-8")
    monkeypatch.setenv("HOA_DSV41F_ENHANCE_SPEC_DIR", str(tmp_path))
    ctx = FakeHermesContext()
    HERMES_PLUGIN.register(ctx)

    pre_tool_call = ctx.hooks.get("pre_tool_call")
    if pre_tool_call is not None:
        assert pre_tool_call(
            model=model_id, tool_name="bash", tool_args={"command": "echo hi > out.py"}
        ) is None
    assert ctx.hooks == {}
    assert ctx.middleware == {}
    assert len(caplog.records) == 1
    warning = caplog.records[0].getMessage()
    assert str(rules_path) in warning
    assert "private-fragment" not in warning
    with pytest.raises(json.JSONDecodeError) as error:
        json.loads(source)
    assert f"line {error.value.lineno}, column {error.value.colno}" in warning


def test_hermes_rejects_invalid_model_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rules = json.loads((SPEC_DIR / "rules.json").read_text(encoding="utf-8"))
    rules["model"]["profiles"]["deepseek-v4.1-flash"]["exactAliases"].append(7)
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    monkeypatch.setenv("HOA_DSV41F_ENHANCE_SPEC_DIR", str(tmp_path))
    ctx = FakeHermesContext()
    HERMES_PLUGIN.register(ctx)
    assert ctx.hooks == {}
    assert ctx.middleware == {}
    assert len(caplog.records) == 1
    assert str(rules_path) in caplog.records[0].getMessage()


def test_hermes_rejects_rules_exceeding_the_json_integer_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    limit = sys.int_info.str_digits_check_threshold
    rules_path = tmp_path / "rules.json"
    rules_path.write_text('{"oversized": ' + "1" * (limit + 1) + "}", encoding="utf-8")
    monkeypatch.setenv("HOA_DSV41F_ENHANCE_SPEC_DIR", str(tmp_path))
    ctx = FakeHermesContext()
    previous_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(limit)
        HERMES_PLUGIN.register(ctx)
    finally:
        sys.set_int_max_str_digits(previous_limit)
    assert ctx.hooks == {}
    assert ctx.middleware == {}
    assert len(caplog.records) == 1
    assert str(rules_path) in caplog.records[0].getMessage()


def test_hermes_registered_guard_ignores_later_broken_spec_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = FakeHermesContext()
    HERMES_PLUGIN.register(ctx)
    (tmp_path / "rules.json").write_text("{", encoding="utf-8")
    monkeypatch.setenv("HOA_DSV41F_ENHANCE_SPEC_DIR", str(tmp_path))
    pre_tool_call = ctx.hooks["pre_tool_call"]
    call = {"tool_name": "bash", "tool_args": {"command": "echo hi > out.py"}}
    assert pre_tool_call(model="example-model-b", **call) is None
    assert pre_tool_call(model="deepseek-v4.1-flash", **call)["rule_id"] == "L27"


def test_hermes_register_gating_and_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HOA_DSV41F_STEER", raising=False)
    monkeypatch.delenv("HOA_DSV41F_SYSTEM_PROMPT", raising=False)
    (tmp_path / "go.mod").write_text("", encoding="utf-8")
    ctx = FakeHermesContext(cwd=str(tmp_path))
    HERMES_PLUGIN.register(ctx)
    assert "llm_request" in ctx.middleware
    assert "pre_llm_call" in ctx.hooks
    assert "pre_api_request" in ctx.hooks
    assert "pre_tool_call" in ctx.hooks
    assert "post_tool_call" in ctx.hooks
    assert "on_session_finalize" in ctx.hooks
    assert "on_session_delete" in ctx.hooks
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

    # Ephemeral steering via native Hermes `llm_request` middleware:
    # 1. Flash request gets bilingual suffix on a cloned messages list (caller history untouched).
    suffix = HERMES_PLUGIN.get_user_turn_suffix()
    orig_part = {"type": "text", "text": "Fix the test"}
    orig_msg = {"role": "user", "content": [orig_part]}
    orig_messages = [{"role": "system", "content": "Base system"}, orig_msg]
    orig_req = {
        "model": "opendesign/deepseek-v4.1-flash-1214:high",
        "messages": orig_messages,
    }
    mw_res = ctx.middleware["llm_request"](
        request=orig_req,
        original_request=orig_req,
        session_id="s-ds",
        model="opendesign/deepseek-v4.1-flash-1214:high",
        provider="opendesign",
    )
    assert mw_res is not None
    assert mw_res["source"] == "dsv41f-enhance"
    out_req = mw_res["request"]
    assert out_req is not orig_req
    assert out_req["messages"] is not orig_messages
    assert out_req["messages"][1]["content"][0]["text"] == f"Fix the test\n\n{suffix}"
    # Default system message stays untouched (prefix-cache safe).
    assert out_req["messages"][0]["content"] == "Base system"
    # Original caller history list, message dict, and part dict are strictly unmutated.
    assert orig_part["text"] == "Fix the test"
    assert orig_msg["content"] == [orig_part]
    assert orig_req["messages"] is orig_messages

    prior_messages = [*orig_messages, {"role": "assistant", "content": "Checked the build"}]
    generated = [
        {"role": "user", "content": "Agent follow-up", "attribution": "agent"},
        {"role": "user", "content": "Host context", "synthetic": True},
        {"role": "user", "content": "Runtime context", "source": {"kind": "plugin"}},
    ]
    next_messages = [*prior_messages, *generated, {"role": "user", "content": "Fix it"}]
    def steer(messages):
        request = {**orig_req, "messages": messages}
        return ctx.middleware["llm_request"](
            request=request, original_request=request, session_id="s-ds", model=request["model"]
        )["request"]["messages"]

    steered = steer(next_messages)
    assert json.dumps(steered[:len(prior_messages)]).encode() == json.dumps(steer(prior_messages)).encode()
    assert steered[len(prior_messages):-1] == generated
    assert steered[-1]["content"] == f"Fix it\n\n{suffix}"
    assert next_messages[-1]["content"] == "Fix it"

    # Idempotent when applied again to the steered request.
    assert (
        ctx.middleware["llm_request"](
            request={**out_req, "messages": steered},
            original_request=out_req,
            session_id="s-ds",
            model="opendesign/deepseek-v4.1-flash-1214:high",
        )
        is None
    )

    # 2. SOTA fallback attempt receives untouched request (0 tokens, 0 mutations).
    sota_msgs = [{"role": "user", "content": "Continue"}]
    sota_req = {"model": "example-provider/example-model-b:high", "messages": sota_msgs}
    assert (
        ctx.middleware["llm_request"](
            request=sota_req,
            original_request=sota_req,
            session_id="s-ds",
            model="example-provider/example-model-b:high",
        )
        is None
    )
    assert sota_msgs == [{"role": "user", "content": "Continue"}]

    # 3. HOA_DSV41F_STEER=off disables llm_request user-turn suffix immediately.
    monkeypatch.setenv("HOA_DSV41F_STEER", "off")
    assert (
        ctx.middleware["llm_request"](
            request=orig_req,
            original_request=orig_req,
            session_id="s-ds",
            model="opendesign/deepseek-v4.1-flash-1214:high",
        )
        is None
    )
    monkeypatch.delenv("HOA_DSV41F_STEER", raising=False)

    # 4. Opt-in HOA_DSV41F_SYSTEM_PROMPT=on is also applied ephemerally inside llm_request
    # (pre_llm_call NEVER returns persisted {"context": ...} replay sidecars).
    monkeypatch.setenv("HOA_DSV41F_SYSTEM_PROMPT", "on")
    expected_addon = HERMES_PLUGIN.build_prompt_addon(tmp_path)
    assert (
        ctx.hooks["pre_llm_call"](
            session_id="s-ds",
            model="deepseek/deepseek-v4.1-flash-preview",
            cwd=str(tmp_path),
        )
        is None
    )
    sys_mw_res = ctx.middleware["llm_request"](
        request=orig_req,
        original_request=orig_req,
        session_id="s-ds",
        model="deepseek/deepseek-v4.1-flash-preview",
    )
    assert sys_mw_res is not None
    assert sys_mw_res["request"]["messages"][0]["content"] == f"Base system\n\n{expected_addon}"
    assert orig_messages[0]["content"] == "Base system"
    # Direct provider-kwargs invocation style (handler(api_kwargs)) also returns cloned kwargs.
    direct_res = ctx.middleware["llm_request"](
        {"model": "deepseek/deepseek-v4.1-flash-preview", "system": "Anthropic sys", "messages": [{"role": "user", "content": "Hi"}]}
    )
    assert direct_res is not None
    assert direct_res["system"] == f"Anthropic sys\n\n{expected_addon}"
    assert direct_res["messages"][0]["content"] == f"Hi\n\n{suffix}"
    # Responses payload with `instructions=None` attaches opt-in addon cleanly without error or duplication.
    none_inst_req = {
        "model": "deepseek/deepseek-v4.1-flash-preview",
        "instructions": None,
        "input": [{"role": "user", "content": "Hi"}],
    }
    none_inst_res = ctx.middleware["llm_request"](
        request=none_inst_req,
        original_request=none_inst_req,
        session_id="s-ds",
        model="deepseek/deepseek-v4.1-flash-preview",
    )
    assert none_inst_res is not None
    assert none_inst_res["request"]["instructions"] == expected_addon
    assert none_inst_req["instructions"] is None
    # Idempotent when applied again to the already-populated instructions payload.
    assert (
        ctx.middleware["llm_request"](
            request=none_inst_res["request"],
            original_request=none_inst_res["request"],
            session_id="s-ds",
            model="deepseek/deepseek-v4.1-flash-preview",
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

    # Native Hermes CWD-less pre_tool_call resolves linked-worktree CWD via ctx.session_cwd(),
    # vetoes relative edit with native {"message": ...}, and on_session_finalize / on_session_delete
    # clean up per-session LP1/model state.
    native_ctx = FakeHermesContext(cwd=str(wt_dir))
    HERMES_PLUGIN.register(native_ctx)
    native_ctx.hooks["pre_llm_call"](
        session_id="s-native-cwd",
        model="opendesign/deepseek-v4.1-flash:high",
    )
    native_wt_block = native_ctx.hooks["pre_tool_call"](
        session_id="s-native-cwd",
        tool_name="edit",
        args={"path": "src/native.py"},
    )
    assert native_wt_block is not None
    assert native_wt_block["action"] == "block"
    assert native_wt_block["rule_id"] == "WT1"
    assert str((wt_dir / "src/native.py").resolve()) in native_wt_block["message"]

    # Trip LP1 on s-native-cwd, then verify on_session_finalize clears LP1 & model state.
    native_abs = str((wt_dir / "src/native_lp1.py").resolve())
    for _ in range(3):
        assert (
            native_ctx.hooks["pre_tool_call"](
                session_id="s-native-cwd",
                tool_name="edit",
                args={"path": native_abs},
            )
            is None
        )
        native_ctx.hooks["post_tool_call"](
            session_id="s-native-cwd",
            tool_name="edit",
            args={"path": native_abs},
            status="error",
        )
    lp1_res = native_ctx.hooks["pre_tool_call"](
        session_id="s-native-cwd",
        tool_name="edit",
        args={"path": native_abs},
    )
    assert lp1_res is not None and lp1_res["rule_id"] == "LP1"

    native_ctx.hooks["on_session_finalize"](session_id="s-native-cwd")
    # Model state cleared too -> re-arm session and verify LP1 streak starts fresh.
    native_ctx.hooks["pre_llm_call"](
        session_id="s-native-cwd",
        model="opendesign/deepseek-v4.1-flash:high",
    )
    assert (
        native_ctx.hooks["pre_tool_call"](
            session_id="s-native-cwd",
            tool_name="edit",
            args={"path": native_abs},
        )
        is None
    )
    # Verify on_session_delete clears tracked session state as well.
    native_ctx.hooks["on_session_delete"](session_id="s-native-cwd")
    assert (
        native_ctx.hooks["pre_tool_call"](
            session_id="s-native-cwd",
            tool_name="bash",
            args={"command": "echo hi > out.py"},
        )
        is None
    )

    # Bulk on_session_delete(deleted_ids=[...]) clears every listed session.
    for sid in ("s-bulk-1", "s-bulk-2"):
        native_ctx.hooks["pre_llm_call"](
            session_id=sid,
            model="opendesign/deepseek-v4.1-flash:high",
        )
        assert (
            native_ctx.hooks["pre_tool_call"](
                session_id=sid,
                tool_name="bash",
                args={"command": "echo hi > out.py"},
            )
            is not None
        )
    native_ctx.hooks["on_session_delete"](deleted_ids=["s-bulk-1", "s-bulk-2"])
    for sid in ("s-bulk-1", "s-bulk-2"):
        assert (
            native_ctx.hooks["pre_tool_call"](
                session_id=sid,
                tool_name="bash",
                args={"command": "echo hi > out.py"},
            )
            is None
        )

    # Task-scoped file-tool CWD after terminal `cd` into a linked worktree:
    # logical `ctx.session_cwd()` is still main_dir (NOT a linked worktree), while task-scoped cwd
    # is wt_dir (linked worktree) -> WT1 MUST block relative `patch` anchored to wt_dir.
    cd_ctx = FakeHermesContext(
        cwd=str(main_dir),
        task_cwds={"task-cd-wt": str(wt_dir)},
    )
    HERMES_PLUGIN.register(cd_ctx)
    cd_ctx.hooks["pre_llm_call"](
        session_id="s-cd-wt",
        task_id="task-cd-wt",
        model="opendesign/deepseek-v4.1-flash:high",
    )
    cd_patch_block = cd_ctx.hooks["pre_tool_call"](
        session_id="s-cd-wt",
        task_id="task-cd-wt",
        tool_name="patch",
        args={"path": "src/cd_target.py"},
    )
    assert cd_patch_block is not None
    assert cd_patch_block["action"] == "block"
    assert cd_patch_block["rule_id"] == "WT1"
    assert str((wt_dir / "src/cd_target.py").resolve()) in cd_patch_block["message"]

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
