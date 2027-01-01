"""Goal-file header grammar: `Status`, `Cycle Budget` and `Oracle`, and the archive rule.

Pure text parsing over the header block (the first 15 lines). `gdd_stage.py` reads the files and
`gdd_kernel.parse_goal` reads text already in hand; both use this grammar.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from itertools import islice

HEADER_LINES = 15
MAX_FULL_CYCLE_HOURS = 24.0
JUSTIFIED_CYCLE_HOURS = 8.0
_BUDGET_UNIT_MINUTES = {
    **dict.fromkeys(("d", "day", "days"), 1440),
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), 60),
    **dict.fromkeys(("m", "min", "mins", "minute", "minutes"), 1),
}
_BUDGET_HEADERS = {"cycle budget", "estimated cycle", "full cycle"}
_CEILING_PREFIXES = {"max", "maximum", "cap", "limit", "ceiling", "upper bound"}
_CEILING_SUFFIXES = {"cycle": None, "full": "cycle", "hard": "cap", "per": "goal"}
_RATIONALE_LABELS = {"justified", "justification", "reason"}
_RATIONALE_PLACEHOLDERS = {
    "none", "n/a", "na", "nil", "null", "tbd", "todo", "xxx", "not provided", "unknown",
    "placeholder", "reason", "justified", "justification", "unjustified", "not justified",
    "no justification", "no reason", "skip", "pass", "ok", "yes", "true", "same", "misc", "other",
}


@dataclass(frozen=True)
class CycleBudget:
    hours: float
    justification: str | None


def _budget_tokens(text: str) -> Iterator[tuple[str, str, bool]]:
    """Yield kind, value, and whether whitespace preceded each token."""
    pos = 0
    while pos < len(text):
        before_gap = pos
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos == len(text):
            break
        start = pos
        char = text[pos]
        pos += 1
        if "0" <= char <= "9":
            kind = "number"
            while pos < len(text) and "0" <= text[pos] <= "9":
                pos += 1
            if pos < len(text) and text[pos] == ".":
                pos += 1
                fraction = pos
                while pos < len(text) and "0" <= text[pos] <= "9":
                    pos += 1
                if pos == fraction:
                    raise ValueError("missing fractional digits")
        elif char.isascii() and char.isalpha():
            kind = "word"
            while pos < len(text) and text[pos].isascii() and text[pos].isalpha():
                pos += 1
        else:
            kind = "punctuation"
        yield kind, text[start:pos].lower(), start != before_gap
    yield "end", "", False


def _positive_finite(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError("nonpositive or nonfinite cycle duration")
    return value


class _BudgetParser:
    def __init__(self, text: str) -> None:
        self._tokens = _budget_tokens(text)
        self._token = next(self._tokens)

    def _advance(self) -> None:
        self._token = next(self._tokens)

    def _number(self) -> Fraction:
        kind, value, _ = self._token
        if kind != "number":
            raise ValueError("expected a duration number")
        self._advance()
        decimal = Decimal(value)
        _positive_finite(float(decimal))
        return Fraction(decimal)

    def _unit(self) -> int:
        scale = _BUDGET_UNIT_MINUTES.get(self._token[1])
        if scale is None:
            raise ValueError("expected a duration unit")
        self._advance()
        return scale

    def _duration(self, number: Fraction) -> Fraction:
        scale = self._unit()
        minutes = number * scale
        while self._token[0] == "number":
            number = self._number()
            previous, scale = scale, self._unit()
            if scale >= previous:
                raise ValueError("duration units must descend without repeats")
            minutes += number * scale
        return minutes

    def _range_separator(self) -> bool:
        _, value, spaced = self._token
        if value in ("-", "–", "—"):
            self._advance()
        elif value == "to" and spaced:
            self._advance()
            if not self._token[2]:
                raise ValueError("'to' requires whitespace on both sides")
        else:
            return False
        return True

    def _end(self) -> None:
        if self._token[0] != "end":
            raise ValueError("unexpected text after duration")

    def predicted_hours(self) -> float:
        first = self._number()
        if self._range_separator():
            # A bare lower bound is legal only when both numbers share a single unit.
            last = self._number()
            scale = self._unit()
            lower, upper = first * scale, last * scale
        else:
            lower = self._duration(first)
            upper = self._duration(self._number()) if self._range_separator() else lower
        self._end()
        if lower > upper:
            raise ValueError("cycle budget range is inverted")
        if lower != upper:
            _positive_finite(float(lower / 60))
        exact_hours = upper / 60
        hours = _positive_finite(float(exact_hours))
        # Do not round across either dispatch boundary when reporting decimal hours.
        if hours == MAX_FULL_CYCLE_HOURS and exact_hours > MAX_FULL_CYCLE_HOURS:
            return math.nextafter(hours, math.inf)
        if hours == JUSTIFIED_CYCLE_HOURS and exact_hours < JUSTIFIED_CYCLE_HOURS:
            return math.nextafter(hours, -math.inf)
        return hours

    def policy_ceiling(self) -> None:
        minutes = self._duration(self._number())
        if minutes > MAX_FULL_CYCLE_HOURS * 60:
            raise ValueError("policy ceiling exceeds 24h")
        _positive_finite(float(minutes / 60))
        _, first, spaced = self._token
        if spaced and first in _CEILING_SUFFIXES:
            self._advance()
            expected = _CEILING_SUFFIXES[first]
            if expected is not None:
                if self._token != ("word", expected, True):
                    raise ValueError("invalid policy ceiling suffix")
                self._advance()
        self._end()


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char == "_"


def _is_meaningful_rationale(text: str) -> bool:
    start, end = 0, len(text)
    while start < end and (text[start].isspace() or text[start] in ".,-–—:;!?"):
        start += 1
    while end > start and (text[end - 1].isspace() or text[end - 1] in ".,-–—:;!?"):
        end -= 1
    trimmed = text[start:end]
    normalized = " ".join(trimmed.casefold().split())
    if "<" in normalized or ">" in normalized or normalized in _RATIONALE_PLACEHOLDERS:
        return False
    words = "".join(char if char.isalnum() else " " for char in normalized).split()
    if "unjustified" in words or any(
        pair in (("not", "justified"), ("no", "justification"))
        for pair in zip(words, words[1:])
    ):
        return False
    return sum(char.isalnum() for char in trimmed) >= 2


def _note_prefix(text: str, start: int = 0) -> tuple[str, int]:
    """Find a known prefix even if its required delimiter or value is missing."""
    while start < len(text) and text[start].isspace():
        start += 1
    end = start
    while end < len(text) and _is_word_char(text[end]):
        end += 1
    word = text[start:end].lower()
    if word in _CEILING_PREFIXES or word in _RATIONALE_LABELS or word == "because":
        return word, end
    if word == "upper":
        while end < len(text) and text[end].isspace():
            end += 1
        bound_end = end + len("bound")
        if text[end:bound_end].lower() == "bound" and (
            bound_end == len(text) or not _is_word_char(text[bound_end])
        ):
            return "upper bound", bound_end
    return "", end


def _note_clauses(group: str) -> Iterator[str]:
    for section in group.split(";"):
        start = 0
        comma = section.find(",")
        while comma != -1:
            if _note_prefix(section, comma + 1)[0]:
                yield section[start:comma]
                start = comma + 1
            comma = section.find(",", comma + 1)
        yield section[start:]


def _budget_justification(text: str, start: int) -> str | None:
    justification = None
    while start < len(text):
        if text[start] != "(":
            raise ValueError("expected a parenthesized budget note")
        close = text.find(")", start + 1)
        if close == -1 or text.find("(", start + 1, close) != -1:
            raise ValueError("budget notes must be flat and closed")
        for clause in _note_clauses(text[start + 1:close]):
            prefix, end = _note_prefix(clause)
            tail = clause[end:]
            if prefix in _CEILING_PREFIXES:
                _BudgetParser(tail.lstrip().removeprefix(":")).policy_ceiling()
                continue
            if prefix == "because" and tail[:1].isspace():
                rationale = tail.strip()
            elif prefix in _RATIONALE_LABELS and tail.startswith(":"):
                rationale = tail[1:].strip()
            else:
                raise ValueError("invalid budget note clause")
            if not rationale:
                raise ValueError("empty budget rationale")
            if justification is None and _is_meaningful_rationale(rationale):
                justification = rationale
        start = close + 1
        while start < len(text) and text[start].isspace():
            start += 1
    return justification


def parse_cycle_budget(text: str) -> CycleBudget | None:
    """Parse a complete duration or range with optional structured policy notes."""
    if not isinstance(text, str):
        return None
    notes_at = text.find("(")
    try:
        if notes_at == -1:
            return CycleBudget(_BudgetParser(text).predicted_hours(), None)
        hours = _BudgetParser(text[:notes_at]).predicted_hours()
        return CycleBudget(hours, _budget_justification(text, notes_at))
    except (ValueError, OverflowError):
        return None


def head_lines(text: str) -> list[str]:
    """The header block of a goal file's text, split the way a text-mode file read splits it."""
    return list(islice(io.StringIO(text, newline=None), HEADER_LINES))


def state_header(head: str) -> str:
    """The first word of the `Status:` (or `State:`) header, lowercased, or ''."""
    found = re.search(r"(?im)^[\s*#]*(?:state|status)[\s*]*:[*\s]*([a-z]+)", head)
    return found.group(1).lower() if found else ""


def oracle_required(head: str) -> bool:
    """True for an `Oracle: required` header."""
    return bool(re.search(r"(?im)^\s*\**oracle\**\s*:\s*\**required\**\s*$", head))


def is_archived(path: str) -> bool:
    """True for a contract under an `archive/` directory, where completed goals rest."""
    return "/archive/" in path.replace("\\", "/")


def cycle_budget_header(lines: Iterable[str]) -> tuple[str | None, CycleBudget | None]:
    """The first cycle-budget header in `lines` and its parse, distinguishing empty from absent."""
    for line in lines:
        key, colon, value = line.partition(":")
        if not colon:
            continue
        start = 0
        while start < len(key) and (key[start].isspace() or key[start] in "#-*"):
            start += 1
        prefix = key[:start]
        opening = start - len(prefix.rstrip("*"))
        if not 1 <= opening <= 3:
            opening = 0
        key = key[start:].rstrip()
        if opening and len(key) - len(key.rstrip("*")) == opening:
            key = key[:-opening]
            opening = 0
        key = key.replace("_", " ").replace("-", " ")
        if " ".join(key.lower().split()) not in _BUDGET_HEADERS:
            continue
        raw = value.strip()
        leading = len(raw) - len(raw.lstrip("*"))
        trailing = len(raw) - len(raw.rstrip("*"))
        if opening and leading == opening:
            # Adjacent matching runs can wrap the value; a separated run closes the key.
            after = raw[leading:]
            if not after or after[0].isspace() or trailing != opening:
                raw = after.lstrip()
                leading = len(raw) - len(raw.lstrip("*"))
        elif opening and not leading and trailing == opening:
            raw = raw[:-opening].rstrip()
            trailing = 0
        if 1 <= leading <= 3 and leading == trailing and len(raw) >= 2 * leading:
            raw = raw[leading:-trailing].strip()
        return raw, parse_cycle_budget(raw)
    return None, None
