"""codex CLI route for gdd's shared runner."""
from __future__ import annotations

import os
from pathlib import Path

from agent_run import Route, add_usage, flags, obj, tokens

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace
    from agent_run import Acc, Event


def fold_codex(acc: Acc, event: Event) -> None:
    """`--json` failures are message text only, so this route records no `provider_failure`."""
    kind, item = event.get("type"), obj(event, "item")
    if isinstance(event.get("model"), str) and event["model"].strip():
        acc["observed_model"] = event["model"].strip()
    if isinstance(event.get("provider"), str) and event["provider"].strip():
        acc["observed_provider"] = event["provider"].strip()
    if kind == "thread.started":
        acc["session_id"] = event.get("thread_id") or acc["session_id"]
    elif kind == "item.completed":
        if item.get("type") == "agent_message":  # under --output-schema the last one is the JSON
            acc["report"], acc["answer"] = acc["answer"] or acc["report"], str(item.get("text") or "")
        acc["tool_calls"] += item.get("type") in ("command_execution", "file_change", "mcp_tool_call", "web_search")
    elif kind == "turn.completed":
        acc["turns"], acc["success_marker"] = acc["turns"] + 1, kind
        usage = tokens(event.get("usage"), "input_tokens", "output_tokens", "cached_input_tokens")
        add_usage(acc, usage)
    elif kind in ("turn.failed", "error"):
        acc["success_marker"] = kind
        acc["error"] = str(event.get("message") or (event.get("error") or {}).get("message") or kind)


DISABLED_FEATURES = (
    "computer_use", "browser_use", "browser_use_external", "in_app_browser", "remote_plugin",
    "image_generation", "skill_search", "plugins", "apps", "memories",
)

_TRUTHY = {"1", "true", "yes", "on"}


def _disabled_host_skills() -> list[str]:
    """Build Codex skills.config entries disabling every installed host SKILL.md."""
    raw = os.environ.get("GDD_CODEX_NO_HOST_SKILLS", "").strip().lower()
    if raw not in _TRUTHY:
        return []
    root = Path(os.path.expanduser(os.environ.get("AGENTS_SKILLS_DIR") or "~/.agents/skills"))
    if not root.is_dir():
        return []
    entries = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        for candidate in sorted(child.iterdir()):
            if candidate.is_file() and candidate.name.lower() == "skill.md":
                resolved = str(candidate.resolve()).replace("\\", "/")
                # TOML single-quoted literal strings avoid `"` so Windows `.cmd` shims pass shim_hazard().
                if "'" in resolved:
                    escaped = resolved.replace("\\", "\\\\").replace('"', '\\"')
                    entries.append(f'{{path="{escaped}",enabled=false}}')
                else:
                    entries.append(f"{{path='{resolved}',enabled=false}}")
                break
    return ["-c", f"skills.config=[{','.join(entries)}]"] if entries else []


def codex_argv(args: Namespace, extra: list[str]) -> list[str]:
    """Unquoted -c values parse as literal strings, so a Windows `.cmd` shim can carry them too."""
    effort = args.thinking and f"model_reasoning_effort={args.thinking}"
    disabled = [token for feature in DISABLED_FEATURES for token in ("--disable", feature)]
    return ["exec", *(["resume"] if args.resume else []), "--json", "--dangerously-bypass-approvals-and-sandbox",
            *disabled, *_disabled_host_skills(),
            *flags(("-m", args.model), ("-c", effort), ("--output-schema", args.schema)), *extra,
            *([args.resume] if args.resume else []), "-"]

ROUTE = Route("codex", "stdin", codex_argv, fold_codex, "the last turn event",
              lambda marker: marker == "turn.completed", resume=True)
