import argparse

from . import __version__
from ._cli_dispatch import DispatchParser, dispatch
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


def build_parser(
    *, parser_class: type[argparse.ArgumentParser] = argparse.ArgumentParser
) -> argparse.ArgumentParser:
    parser, _ = _build_parser(parser_class)
    return parser


def _build_parser(
    parser_class: type[argparse.ArgumentParser],
) -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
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
    return parser, groups.choices


def main(argv: list[str] | None = None) -> int:
    parser, groups = _build_parser(DispatchParser)
    return dispatch(parser, argv, groups=groups)


if __name__ == "__main__":
    raise SystemExit(main())
