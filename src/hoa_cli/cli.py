import argparse
import re
import sqlite3
import sys

from . import __version__
from .decisions import commands as decisions
from .deps import commands as deps
from .harness import commands as harness
from .history import commands as history
from .mirror import commands as mirror
from .personal import commands as personal
from .reflex import commands as reflex
from .rubrics import hillclimb_commands as hillclimb
from .rubrics import mining_commands as mining
from .spec import commands as spec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hoa",
        description="Decision rubrics, history mining, and rubric evaluation",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    groups = parser.add_subparsers(dest="group", required=True)
    for module in (
        decisions,
        deps,
        harness,
        history,
        mirror,
        mining,
        hillclimb,
        personal,
        reflex,
        spec,
    ):
        module.register(groups)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (
        KeyboardInterrupt,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        sqlite3.Error,
        re.PatternError,
    ) as exc:
        label = " ".join(
            part for part in (args.group, getattr(args, "command", None)) if part
        )
        if args.group == "personal":
            rc = personal.emit_write_failure(args, label, exc)
            if rc is not None:
                return rc
        if isinstance(exc, KeyboardInterrupt):
            raise
        detail = (
            "invalid input or endpoint failure; no holdout diagnostics disclosed"
            if getattr(args, "mode", None) == "holdout"
            else str(exc)
        )
        print(f"hoa {label}: {detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
