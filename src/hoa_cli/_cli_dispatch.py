"""Shared parsing and command-failure handling for CLI entrypoints."""

import argparse
import re
import sqlite3
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import NoReturn

from .io import emit_json


@dataclass(frozen=True, slots=True)
class FailureDetail:
    message: str
    fields: dict[str, object] = field(default_factory=dict)
    exit_code: int = 2


@dataclass(frozen=True, slots=True)
class GroupPolicy:
    json_errors: bool = False
    format_failure: (
        Callable[[argparse.Namespace, BaseException, bool], FailureDetail | None] | None
    ) = None


class _UsageError(Exception):
    def __init__(self, parser: argparse.ArgumentParser, message: str) -> None:
        super().__init__(message)
        self.parser = parser


class DispatchParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(self, message)


def emit_json_error(error: str, **fields: object) -> None:
    emit_json({"ok": False, "error": error, **fields}, ascii_only=True)


def _wants_json(argv: list[str]) -> bool:
    # Parsing may have failed before reaching --json. Probe for the flag,
    # respecting argparse abbreviations and the -- delimiter independently.
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument("--json", action="store_true")
    args, _ = probe.parse_known_args(arg for arg in argv if "=" not in arg)
    return args.json


def dispatch(
    parser: argparse.ArgumentParser,
    argv: list[str] | None,
    *,
    groups: Mapping[str, argparse.ArgumentParser] | None = None,
) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        group = groups.get(argv[0]) if groups is not None and argv else None
        policy = group.get_default("_group_policy") if group is not None else None
        if policy is not None and policy.json_errors and _wants_json(argv):
            emit_json_error(str(exc))
            return 2
        argparse.ArgumentParser.error(exc.parser, str(exc))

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
        policy = getattr(args, "_group_policy", None)
        as_json = bool(
            policy is not None and policy.json_errors and getattr(args, "json", False)
        )
        detail = (
            policy.format_failure(args, exc, as_json)
            if policy is not None and policy.format_failure is not None
            else None
        )
        if detail is None:
            interrupted = isinstance(exc, KeyboardInterrupt)
            if interrupted and not as_json:
                raise
            detail = FailureDetail(str(exc), exit_code=130 if interrupted else 2)
        if as_json:
            emit_json_error(detail.message, **detail.fields)
        else:
            label = " ".join(
                part for part in (args.group, getattr(args, "command", None)) if part
            )
            print(f"hoa {label}: {detail.message}", file=sys.stderr)
        return detail.exit_code
