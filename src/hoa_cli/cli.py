import argparse
import re
import sqlite3
import sys
from typing import NoReturn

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


class _PersonalUsageError(Exception):
    def __init__(self, parser: argparse.ArgumentParser, message: str) -> None:
        super().__init__(message)
        self.parser = parser


class _PersonalParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _PersonalUsageError(self, message)


def _wants_personal_json(argv: list[str]) -> bool:
    # The command parser may stop before it reaches --json. Let argparse resolve
    # abbreviations and the -- delimiter independently of the failed arguments.
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument("--json", action="store_true")
    # An attached value is not a request for this valueless option.
    args, _ = probe.parse_known_args(arg for arg in argv if "=" not in arg)
    return args.json


def build_parser(
    *, parser_class: type[argparse.ArgumentParser] = argparse.ArgumentParser
) -> argparse.ArgumentParser:
    parser = parser_class(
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
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser(
        parser_class=(
            _PersonalParser
            if argv and argv[0] == "personal"
            else argparse.ArgumentParser
        )
    )
    try:
        args = parser.parse_args(argv)
    except _PersonalUsageError as exc:
        if not _wants_personal_json(argv):
            argparse.ArgumentParser.error(exc.parser, str(exc))
        personal.emit_json_error(str(exc))
        return 2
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
            rc = personal.emit_failure(args, label, exc)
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
