"""Deterministic runtime guards (linked-worktree path guard, edit loop-breaker, debug telemetry).

Mirrors core/runtime-guards.mjs with zero regex — pure structured path/arg inspection.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .model import DEFAULT_DISABLE_VAR, DEFAULT_TRUTHY_VALUES
from .spec import load_rules

DEFAULT_DEBUG_VAR = "HOA_DSV41F_DEBUG"
_DEFAULT_FILE_TOOLS = frozenset(
    {
        "edit",
        "apply_patch",
        "patch",
        "write",
        "write_file",
        "edit_file",
        "multi_edit",
        "multiedit",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
_DEFAULT_EDIT_TOOLS = frozenset(
    {
        "edit",
        "apply_patch",
        "patch",
        "edit_file",
        "multi_edit",
        "multiedit",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
_DEFAULT_READ_TOOLS = frozenset({"read", "read_file", "view_file", "cat"})
_DEFAULT_PATH_ARG_KEYS = (
    "path",
    "file_path",
    "filePath",
    "target_path",
    "targetPath",
    "filename",
)
_DEFAULT_PATCH_ARG_KEYS = ("input", "patch", "patchText", "patch_text", "diff")
_PATCH_FILE_PREFIXES = (
    "*** Update File:",
    "*** Add File:",
    "*** Delete File:",
    "*** Move to:",
)
_GITDIR_PREFIX = "gitdir:"
_MAX_LOOP_TRACKED_SESSIONS = 256
_ASCII_WHITESPACE = " \t\r\n"


def _strip_ascii(value: str) -> str:
    return value.strip(_ASCII_WHITESPACE)


def _normalize_tool(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    trimmed = _strip_ascii(raw).lower()
    if not trimmed:
        return ""
    cut = max(trimmed.rfind(":"), trimmed.rfind("/"), trimmed.rfind("."))
    return trimmed[cut + 1 :] if cut >= 0 else trimmed


def is_debug_enabled(*, env: Mapping[str, str] | None = None) -> bool:
    """Return True iff HOA_DSV41F_DEBUG is truthy."""
    effective_env = os.environ if env is None else env
    raw = effective_env.get(DEFAULT_DEBUG_VAR, "")
    return isinstance(raw, str) and _strip_ascii(raw).lower() in DEFAULT_TRUTHY_VALUES


def emit_debug_log(
    adapter: str,
    event: str,
    fields: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    sink: Callable[[str], None] | None = None,
) -> None:
    """Emit a structured one-line diagnostic record when HOA_DSV41F_DEBUG=1."""
    if not is_debug_enabled(env=env):
        return
    payload: dict[str, Any] = {
        "source": "dsv41f-enhance",
        "adapter": adapter,
        "event": event,
    }
    if fields:
        payload.update(fields)
    line = f"[dsv41f-enhance:debug] {json.dumps(payload, separators=(',', ':'))}"
    if sink is not None:
        sink(line)
        return
    sys.stderr.write(f"{line}\n")


def _is_git_file_linked_worktree(dot_git_file: Path, worktree_root: Path) -> bool:
    """Verify `.git` file's `gitdir:` target contains a `commondir` file (real linked worktree)."""
    try:
        content = dot_git_file.read_text(encoding="utf-8")
    except OSError:
        return False

    raw_gitdir = ""
    for raw_line in content.split("\n"):
        line = _strip_ascii(raw_line)
        if not line:
            continue
        if line.lower().startswith(_GITDIR_PREFIX):
            raw_gitdir = _strip_ascii(line[len(_GITDIR_PREFIX) :])
        break
    if not raw_gitdir:
        return False

    gitdir_path = (
        Path(raw_gitdir)
        if _is_cross_platform_absolute(raw_gitdir)
        else (worktree_root / raw_gitdir).resolve()
    )
    try:
        return (gitdir_path / "commondir").is_file()
    except OSError:
        return False


def is_linked_git_worktree(cwd: str | Path | None) -> bool:
    """Return True iff cwd lives inside a real linked git worktree (not main repo or submodule)."""
    if cwd is None or not _strip_ascii(str(cwd)):
        return False
    current = Path(_strip_ascii(str(cwd))).resolve()
    for _ in range(64):
        dot_git = current / ".git"
        try:
            if dot_git.is_file():
                return _is_git_file_linked_worktree(dot_git, current)
            if dot_git.is_dir():
                return False
        except OSError:
            pass
        parent = current.parent
        if parent == current:
            return False
        current = parent
    return False


def _is_cross_platform_absolute(file_path: str) -> bool:
    if os.path.isabs(file_path):
        return True
    if file_path.startswith("/") or file_path.startswith("\\\\"):
        return True
    if (
        len(file_path) >= 3
        and file_path[1] == ":"
        and file_path[2] in ("\\", "/")
        and file_path[0].isascii()
        and file_path[0].isalpha()
    ):
        return True
    return False


def _is_read_selector_segment(segment: str) -> bool:
    if not segment:
        return False
    lower = segment.lower()
    if lower == "raw":
        return True
    for part in lower.split(","):
        if not part:
            return False
        has_digit = False
        for ch in part:
            code = ord(ch)
            if 0x30 <= code <= 0x39:
                has_digit = True
            elif ch not in ("-", "+"):
                return False
        if not has_digit:
            return False
    return True


def strip_read_path_selector(raw_path: str) -> str:
    """Strip trailing OMP/Pi read selectors (:raw, :50-100, :-5) while preserving drive letters."""
    current = _strip_ascii(raw_path)
    if not current:
        return ""
    min_colon_idx = (
        2
        if len(current) >= 2
        and current[1] == ":"
        and current[0].isascii()
        and current[0].isalpha()
        else 0
    )
    while len(current) > min_colon_idx:
        colon_idx = current.rfind(":")
        if colon_idx < min_colon_idx:
            break
        if not _is_read_selector_segment(current[colon_idx + 1 :]):
            break
        current = current[:colon_idx]
    return current


def extract_file_tool_paths(
    args: Any,
    spec: Mapping[str, Any] | None = None,
) -> list[str]:
    """Extract target file paths from edit/apply_patch/write args without regex."""
    path_keys = (
        tuple(spec["pathArgKeys"])
        if isinstance(spec, Mapping) and isinstance(spec.get("pathArgKeys"), list)
        else _DEFAULT_PATH_ARG_KEYS
    )
    patch_keys = (
        tuple(spec["patchArgKeys"])
        if isinstance(spec, Mapping) and isinstance(spec.get("patchArgKeys"), list)
        else _DEFAULT_PATCH_ARG_KEYS
    )
    paths: list[str] = []

    def _push(raw: str) -> None:
        cleaned = _strip_ascii(raw)
        if cleaned and cleaned not in paths:
            paths.append(cleaned)

    def _scan_patch(text: str) -> None:
        for raw_line in text.split("\n"):
            line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
            for prefix in _PATCH_FILE_PREFIXES:
                if line.startswith(prefix):
                    _push(line[len(prefix) :])
                    break

    if isinstance(args, str):
        _scan_patch(args)
        return paths

    if not isinstance(args, Mapping):
        return paths

    for key in path_keys:
        val = args.get(key)
        if isinstance(val, str):
            _push(val)
    for key in patch_keys:
        val = args.get(key)
        if isinstance(val, str):
            _scan_patch(val)
    return paths


def inspect_worktree_relative_path(
    tool_name: str,
    args: Any,
    cwd: str | Path | None,
    *,
    env: Mapping[str, str] | None = None,
    spec_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Block relative paths on edit/apply_patch/write inside linked git worktrees."""
    effective_env = os.environ if env is None else env
    disable_raw = effective_env.get(DEFAULT_DISABLE_VAR, "")
    if (
        isinstance(disable_raw, str)
        and _strip_ascii(disable_raw).lower() in DEFAULT_TRUTHY_VALUES
    ):
        return {"action": "allow"}

    normalized = _normalize_tool(tool_name)
    if not normalized or cwd is None or not _strip_ascii(str(cwd)):
        return {"action": "allow"}

    rules = load_rules(spec_dir, effective_env)
    wt_spec = rules.get("guard", {}).get("rules", {}).get("worktreePath", {})
    raw_tools = wt_spec.get("fileTools")
    file_tools = (
        {str(t).lower() for t in raw_tools}
        if isinstance(raw_tools, list)
        else set(_DEFAULT_FILE_TOOLS)
    )
    if normalized not in file_tools:
        return {"action": "allow"}

    targets = extract_file_tool_paths(args, wt_spec)
    if not targets:
        return {"action": "allow"}

    relative_target = next((p for p in targets if not _is_cross_platform_absolute(p)), None)
    if relative_target is None:
        return {"action": "allow"}

    if not is_linked_git_worktree(cwd):
        return {"action": "allow"}

    rule_id = wt_spec.get("ruleId") or "WT1"
    resolved_abs = str((Path(_strip_ascii(str(cwd))) / relative_target).resolve())
    return {
        "action": "block",
        "ruleId": str(rule_id),
        "reason": (
            f'Linked git worktree detected: pass the absolute path "{resolved_abs}" '
            f'instead of relative "{relative_target}" to {normalized}.'
        ),
    }


class EditLoopBreaker:
    """Per-session consecutive failed edit/apply_patch loop-breaker."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        spec_dir: str | Path | None = None,
    ) -> None:
        self._env = env
        self._spec_dir = spec_dir
        self._sessions: dict[str, dict[str, Any]] = {}

    def _load_cfg(self) -> dict[str, Any]:
        effective_env = os.environ if self._env is None else self._env
        rules = load_rules(self._spec_dir, effective_env)
        guard_rules = rules.get("guard", {}).get("rules", {})
        spec = guard_rules.get("editLoop", {})
        wt_spec = guard_rules.get("worktreePath", {})
        raw_edits = spec.get("editTools")
        raw_reads = spec.get("readTools")
        raw_max = spec.get("maxConsecutiveAttempts")
        raw_msg = spec.get("message")
        return {
            "ruleId": str(spec.get("ruleId") or "LP1"),
            "editTools": (
                {str(t).lower() for t in raw_edits}
                if isinstance(raw_edits, list)
                else set(_DEFAULT_EDIT_TOOLS)
            ),
            "readTools": (
                {str(t).lower() for t in raw_reads}
                if isinstance(raw_reads, list)
                else set(_DEFAULT_READ_TOOLS)
            ),
            "maxConsecutiveAttempts": (
                int(raw_max) if isinstance(raw_max, int) and raw_max > 0 else 3
            ),
            "message": (
                raw_msg.strip()
                if isinstance(raw_msg, str) and raw_msg.strip()
                else (
                    "Stop retrying failed edits on the same file; re-read the exact current "
                    "lines or report the concrete blocker with evidence."
                )
            ),
            "pathArgKeys": wt_spec.get("pathArgKeys"),
            "patchArgKeys": wt_spec.get("patchArgKeys"),
        }

    def _canonicalize(
        self,
        raw_path: str,
        cwd: str | Path | None,
        *,
        strip_selector: bool = False,
    ) -> str:
        cleaned = strip_read_path_selector(raw_path) if strip_selector else _strip_ascii(raw_path)
        if (
            cwd is not None
            and _strip_ascii(str(cwd))
            and not _is_cross_platform_absolute(cleaned)
        ):
            resolved = str((Path(_strip_ascii(str(cwd))) / cleaned).resolve())
        elif os.path.isabs(cleaned):
            resolved = str(Path(cleaned).resolve())
        else:
            resolved = cleaned
        normalized = resolved.replace("\\", "/")
        return normalized.lower() if sys.platform == "win32" else normalized

    def _session_state(self, session_key: str) -> dict[str, Any]:
        existing = self._sessions.get(session_key)
        if existing is None:
            if len(self._sessions) >= _MAX_LOOP_TRACKED_SESSIONS:
                oldest = next(iter(self._sessions))
                self._sessions.pop(oldest, None)
            existing = {"last_path": None, "count": 0}
            self._sessions[session_key] = existing
        return existing

    def before_tool_call(
        self,
        session_key: str,
        tool_name: str,
        args: Any,
        cwd: str | Path | None = None,
    ) -> dict[str, Any]:
        cfg = self._load_cfg()
        normalized = _normalize_tool(tool_name)
        if not normalized:
            return {"action": "allow"}

        targets = extract_file_tool_paths(args, cfg)
        state = self._sessions.get(session_key)

        if normalized in cfg["readTools"]:
            if state and state["last_path"] is not None and targets:
                for target in targets:
                    if self._canonicalize(target, cwd, strip_selector=True) == state["last_path"]:
                        state["last_path"] = None
                        state["count"] = 0
                        break
            return {"action": "allow"}

        if (
            normalized not in cfg["editTools"]
            or not targets
            or not state
            or state["last_path"] is None
        ):
            return {"action": "allow"}

        for target in targets:
            key = self._canonicalize(target, cwd)
            if key == state["last_path"] and state["count"] >= cfg["maxConsecutiveAttempts"]:
                return {
                    "action": "block",
                    "ruleId": cfg["ruleId"],
                    "reason": (
                        f'[{state["count"]} consecutive failed/blocked {normalized} attempts on '
                        f'"{target}"] {cfg["message"]}'
                    ),
                }
        return {"action": "allow"}

    def record_outcome(
        self,
        session_key: str,
        tool_name: str,
        args: Any,
        *,
        failed: bool,
        cwd: str | Path | None = None,
    ) -> None:
        cfg = self._load_cfg()
        normalized = _normalize_tool(tool_name)
        if normalized not in cfg["editTools"]:
            return
        targets = extract_file_tool_paths(args, cfg)
        if not targets:
            return

        state = self._session_state(session_key)
        canonical_targets = [self._canonicalize(t, cwd) for t in targets]
        if not failed:
            state["last_path"] = None
            state["count"] = 0
            return
        primary = canonical_targets[0]
        if state["last_path"] is not None and state["last_path"] in canonical_targets:
            state["count"] += 1
        else:
            state["last_path"] = primary
            state["count"] = 1

    def clear_session(self, session_key: str) -> None:
        self._sessions.pop(session_key, None)
