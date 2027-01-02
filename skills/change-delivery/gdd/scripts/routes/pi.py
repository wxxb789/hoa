"""pi CLI route for gdd's shared runner."""
from __future__ import annotations

import re

from agent_run import Route, flags, fold_message_events, message_succeeded

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace



def pi_argv(args: Namespace, extra: list[str]) -> list[str]:
    """pi has no tool approvals; --no-approve ignores project-local files (repo extensions never run)."""
    return ["--mode", "json", "--no-approve",
            *flags(("--model", args.model), ("--thinking", args.thinking), ("--session", args.resume)), *extra]


def sanitize_pi_env(env: dict[str, str]) -> None:
    """Drop PI_CODING_AGENT_DIR when inherited from an OMP session (`.omp` path segment).

    OMP exports PI_CODING_AGENT_DIR pointing at `~/.omp/agent` or `~/.omp/profiles/<name>/agent`
    (which uses models.yml, not Pi's models.json). Preserve explicit non-OMP directories.
    """
    raw = env.get("PI_CODING_AGENT_DIR")
    if not raw:
        return
    segments = [seg.lower() for seg in re.split(r"[\\/]+", raw) if seg]
    if ".omp" in segments:
        env.pop("PI_CODING_AGENT_DIR", None)


ROUTE = Route("pi", "stdin", pi_argv, fold_message_events, "the last assistant message_end stopReason",
              message_succeeded, sanitize_env=sanitize_pi_env, resume=True)
