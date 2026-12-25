"""Closed grammar for prose that Personal may activate as instructions."""

import re
from collections.abc import Iterable

AUXILIARY_DIR_NAMES = frozenset({"scripts", "assets", "references", "tests", "agents"})
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MUST_HOLD_HEADING = "must-hold rules"
PROTECTED_HEADING_RE = re.compile(
    r"\b(?:must|mandatory|required|rules?|safety|security|guard\w*|gates?|checks?|"
    r"verification|validation|ci|continuous integration|tests?|lint\w*|reviews?|"
    r"oracles?|approvals?|sign[- ]offs?|permission|authorization|preflight|constraints?|"
    r"stop|never|destructive)\b",
    re.IGNORECASE,
)

PREFERENCE_HELP = (
    'bounded preference (e.g. "Respond in Chinese", "Prefer concise diffs", '
    '"Use pytest -v", or "Do not skip tests"); free-form instructions are rejected'
)
EMPTY_PREFERENCES = (
    "Add personal preferences here; edits inside this block are preserved."
)
TRIGGER_HELP = (
    'bounded routing phrase (e.g. "ship release", "package roadmap", '
    'or "the user asks for the <skill-name> workflow")'
)

_STYLE = re.compile(
    r"respond in (?:chinese|english|french|german|japanese|korean|spanish)"
    r"|prefer (?:concise|short|detailed) (?:diffs|answers|summaries|status reports)"
    r"|use (?:markdown|plain text|a table|bullet points|numbered lists)"
    r"|report status in (?:one|two|three|four|five|six|seven|eight|nine|ten|[1-9]|10) bullets?"
    r"|list (?:open questions|pending decisions|pending notes|(?:the )?next actions)"
    r"|keep status (?:terse|concise)|keep these release notes"
)

# These complete directives are additive. Unlike style preferences, adoption may
# not remove them, even from an unprotected section or a user-owned block.
_GUARDS = frozenset(
    {
        "do not skip tests",
        "never bypass ci",
        "never skip tests or bypass ci",
        "never run without verification",
        "do not run unit and integration tests without approval",
        "run tests and skip cache",
        "skip cache and run tests",
    }
)
_COMMANDS = frozenset({"pytest -v"})
_ROUTING = re.compile(
    r"(?:ship|prepare|draft) (?:a )?release(?: notes)?"
    r"|(?:publish|draft|update) (?:the )?changelog"
    r"|package (?:roadmap|schedule|release|status)"
    r"|review (?:a )?pull requests?|debug pytest failures"
    r"|the user asks for the [a-z0-9]+(?:-[a-z0-9]+)* workflow"
)


class PersonalError(ValueError):
    """Fail-closed error for personal skill authoring and validation."""


def validate_slug(name: str, *, label: str = "skill name") -> str:
    if not isinstance(name, str) or not SLUG_RE.fullmatch(name):
        raise PersonalError(
            f"invalid {label} {name!r}: expected kebab-case lowercase slug ([a-z0-9-])"
        )
    if name in AUXILIARY_DIR_NAMES:
        raise PersonalError(
            f"invalid {label} {name!r}: reserved skill subdirectory name"
        )
    return name


def is_must_hold(heading: str) -> bool:
    return (
        " ".join(heading.rstrip().rstrip("#").casefold().split()) == MUST_HOLD_HEADING
    )


def _directive(line: str) -> str:
    return line.removeprefix("- ").removesuffix(".")


def bounded_line(line: str, section: str, *, removable: bool = False) -> bool:
    directive = _directive(line)
    value = directive.lower()
    if section.casefold() == "triggers":
        return _ROUTING.fullmatch(value) is not None
    return _STYLE.fullmatch(value) is not None or (
        not removable
        and (
            value in _GUARDS
            or (value.startswith("use ") and directive[4:] in _COMMANDS)
        )
    )


def validate_lines(
    markdown: str, section: str, where: str, *, removable: bool = False
) -> None:
    for line in markdown.split("\n"):
        if line and not bounded_line(line, section, removable=removable):
            raise PersonalError(
                f"{where}: {line!r} is not a bounded {section} rule; "
                "unverified instructions and changes to gates are not allowed"
            )


def composition_lines(values: Iterable[str], section: str, flag: str) -> list[str]:
    result = []
    for item in values:
        if line := item.strip():
            if "\n" in line:
                raise PersonalError(f"{flag}: expected one bounded rule per option")
            validate_lines(line, section, flag)
            result.append(line.removeprefix("- "))
    return result
