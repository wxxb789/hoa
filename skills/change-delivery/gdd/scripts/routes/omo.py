"""omo CLI route for gdd's shared runner."""
from __future__ import annotations

from agent_run import Route, flags, fold_message_events, message_succeeded

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace



def omo_argv(args: Namespace, extra: list[str]) -> list[str]:
    return ["--print", "--mode", "json", "--no-extensions", "--no-ask-user",
            *flags(("--model", args.model), ("--thinking", args.thinking), ("--session", args.resume)), *extra]


ROUTE = Route("omo", "stdin", omo_argv, fold_message_events, "the last assistant message_end stopReason",
              message_succeeded, windows_native=True, resume=True)
