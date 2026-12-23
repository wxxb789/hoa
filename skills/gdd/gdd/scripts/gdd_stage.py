"""Stage prompt rendering, goal-contract resolution, and dispatch preflight guards."""

from __future__ import annotations

import glob
import json
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction

import agent_run
import skill_config
from gdd_launch import print_answer_head, still_running
from gdd_plan import SKILL, config, ledger_append, reported_field, run_usage

DEFAULT_GOAL_GLOB = "docs/goals/*<goal>*.md"
NOT_READY_STATES = ("provisional", "superseded", "completed", "draft")
MAX_FULL_CYCLE_HOURS = 24.0
_JUSTIFIED_CYCLE_HOURS = 8.0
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
DIFF_STAGES = ("simplify", "apply", "review", "fix")
AUTHORING_STAGES = ("implement", "apply", "fix")
READ_FIRST_HEADING = "## Read first (in this order)"


def _guidance_origin(resolved):
    if resolved.source == "flag":
        return "--guidance-file"
    if resolved.source == "env":
        return f"env {resolved.detail}"
    if resolved.source == "config":
        return f"GDD_WORKER_GUIDANCE_FILE (from {resolved.detail})"
    return "GDD_WORKER_GUIDANCE_FILE"


def _is_ambiguous_windows_path(path):
    """True for Windows drive-relative (``C:foo``) or root-relative (``\\foo`` / ``/foo``) paths."""
    drive, rest = os.path.splitdrive(path)
    if drive and not rest.startswith(("\\", "/")):
        return True
    if os.name == "nt" and not drive and rest.startswith(("\\", "/")):
        return True
    return False


def _markdown_code_span(text):
    runs = re.findall(r"`+", text)
    fence = "`" * (max((len(run) for run in runs), default=0) + 1)
    if text.startswith("`") or text.endswith("`") or (
        len(text) > 1 and text.startswith(" ") and text.endswith(" ") and text.strip()
    ):
        return f"{fence} {text} {fence}"
    return f"{fence}{text}{fence}"


def _next_fence_state(line, open_fence):
    match = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
    if not match:
        return open_fence
    marker = match.group(1)
    if open_fence is None:
        if marker[0] == "`" and "`" in line[match.end() :]:
            return None
        return (marker[0], len(marker))
    char, length = open_fence
    if marker[0] == char and len(marker) >= length and not line[match.end() :].strip():
        return None
    return open_fence


def _is_atx_h2(line, exact=None):
    """True when line is an unindented top-level ATX level-2 heading."""
    if not line.startswith("## "):
        return False
    return line.strip() == exact if exact is not None else True


def _iter_top_level_lines(lines):
    """Yield ``(index, line)`` for lines outside fenced code blocks and HTML comments."""
    open_fence = None
    in_html_comment = False
    for index, line in enumerate(lines):
        if in_html_comment:
            if "-->" in line:
                in_html_comment = False
            continue
        next_fence = _next_fence_state(line, open_fence)
        if open_fence is None and next_fence is None:
            if line.startswith("<!--"):
                if "-->" not in line[4:]:
                    in_html_comment = True
                continue
            yield index, line
        open_fence = next_fence


def resolve_guidance_file(flag=None, *, repo=None, plan_value=None):
    """Resolve and validate the optional worker guidance file for authoring stages.

    Returns the canonical absolute path when configured, or None when unset.
    Raises ValueError (fail closed) when configured to a blank, missing,
    non-regular, or unreadable path.

    Relative paths resolve against the current working directory for --guidance-file,
    or against ``repo`` (when provided) for plan/env/config values.
    """
    if flag is not None and not flag.strip():
        raise ValueError(
            "--guidance-file must not be blank (supply a file path or omit the flag)"
        )
    resolved_cfg = skill_config.explain(
        SKILL, "GDD_WORKER_GUIDANCE_FILE", flag=flag, repo_root=None, allow_repo=False
    )
    if resolved_cfg.source == "flag":
        raw_value = resolved_cfg.value
        origin = _guidance_origin(resolved_cfg)
        from_flag = True
    elif plan_value is not None:
        raw_value = str(plan_value)
        origin = "run plan worker_guidance_file"
        from_flag = False
    elif resolved_cfg.value is not None:
        raw_value = resolved_cfg.value
        origin = _guidance_origin(resolved_cfg)
        from_flag = False
    else:
        return None
    if not raw_value.strip():
        raise ValueError(
            f"{origin} must not be whitespace-only (supply a file path or unset it)"
        )
    if "\n" in raw_value or "\r" in raw_value:
        raise ValueError(
            f"{origin} must not contain newline characters (supply a single-line file path)"
        )
    if _is_ambiguous_windows_path(raw_value):
        raise ValueError(
            f"{origin} must not be a drive-relative or root-relative Windows path: {raw_value!r} "
            "(use a full absolute path with drive/UNC prefix or a relative path)"
        )
    expanded = os.path.expanduser(raw_value)
    if not os.path.isabs(expanded) and not from_flag and repo:
        expanded = os.path.join(repo, expanded)
    resolved_path = os.path.realpath(expanded)
    if "\n" in resolved_path or "\r" in resolved_path:
        raise ValueError(
            f"{origin} resolves to a path containing newline characters: {resolved_path!r}"
        )
    if not os.path.isfile(resolved_path):
        if os.path.isdir(resolved_path):
            raise ValueError(
                f"{origin} points to a directory, not a file: {resolved_path} "
                "(supply a regular file path or unset it)"
            )
        raise ValueError(
            f"{origin} does not exist or is not a regular file: {resolved_path} "
            "(fix the path or unset it)"
        )
    try:
        with open(resolved_path, "rb"):
            pass
    except OSError as exc:
        raise ValueError(
            f"{origin} is not readable: {resolved_path}: {exc} "
            "(fix permissions or unset it)"
        ) from exc
    return resolved_path


def inject_worker_guidance(stage, rendered, guidance_file, *, stack_guidance_file=None):
    """Inject Read-first worker guidance / portable stack overlay pointers for authoring stages.

    When both guidance_file and stack_guidance_file are None, or stage is not an authoring stage,
    returns rendered byte-for-byte unchanged. When both are provided, emits a single Read-first
    section listing operator guidance first and the portable stack overlay second.
    """
    if (not guidance_file and not stack_guidance_file) or stage not in AUTHORING_STAGES:
        return rendered
    nl = "\r\n" if "\r\n" in rendered else "\n"
    pointers = []
    if guidance_file:
        code_path = _markdown_code_span(guidance_file)
        pointers.append(
            f"Read first: operator worker guidance at {code_path} "
            "(apply it alongside the goal contract and repo rules)."
        )
    if stack_guidance_file:
        stack_code_path = _markdown_code_span(stack_guidance_file)
        pointers.append(
            f"Read first: portable stack overlay at {stack_code_path} "
            "(apply it alongside the goal contract and repo rules)."
        )
    pointer_block = f"{nl}{nl}".join(pointers)
    lines = rendered.splitlines(keepends=True)
    for index, line in _iter_top_level_lines(lines):
        if _is_atx_h2(line, READ_FIRST_HEADING) or _is_atx_h2(line, "## Read first"):
            # Insert a standalone paragraph directly below the Read-first heading,
            # ahead of any list or nested blocks so custom markdown cannot be split.
            insert_at = index + 1
            while insert_at < len(lines) and not lines[insert_at].strip():
                insert_at += 1
            prefix = "".join(lines[: index + 1])
            if prefix and not prefix.endswith(("\n", "\r")):
                prefix += nl
            suffix = "".join(lines[insert_at:])
            note = f"{nl}{pointer_block}{nl}"
            if suffix:
                note += nl
            return prefix + note + suffix
    # Templates without a "Read first" section (e.g. apply, fix): insert right before
    # the first "## " heading (typically "## Instruction"), or prepend if none exists.
    for index, line in _iter_top_level_lines(lines):
        if _is_atx_h2(line):
            block = f"## Read first{nl}{nl}{pointer_block}{nl}{nl}"
            return "".join(lines[:index]) + block + "".join(lines[index:])
    return f"## Read first{nl}{nl}{pointer_block}{nl}{nl}" + rendered


def inject_probe_report(stage, rendered, probe_report_path, *, expected_head=None):
    """Inject a compact diff-triggered probe mandate summary into read-only review prompts.

    When `probe_report_path` is None or `stage != "review"`, returns `rendered` unchanged.
    Zero overhead when the report has `triggered: False`.
    When `expected_head` is provided, rejects stale probe reports whose `head_sha` does not
    match `expected_head`.
    """
    if not probe_report_path or stage != "review":
        return rendered
    resolved = os.path.realpath(os.path.expanduser(str(probe_report_path)))
    if not os.path.isfile(resolved):
        raise ValueError(f"--probe-report does not exist or is not a file: {resolved}")
    try:
        with open(resolved, encoding="utf-8-sig") as handle:
            data = json.loads(handle.read())
    except (OSError, ValueError) as exc:
        raise ValueError(f"--probe-report is not valid JSON ({resolved}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"--probe-report must contain a JSON object: {resolved}")
    if expected_head:
        report_head = data.get("head_sha")
        if not report_head or str(report_head).strip() != str(expected_head).strip():
            raise ValueError(
                f"--probe-report head_sha {report_head!r} does not match review head {expected_head!r} "
                "(re-run probe_mandate.py on the current head)"
            )
    if not data.get("triggered"):
        return rendered
    import probe_mandate

    block = probe_mandate.format_review_probe_block(data)
    if not block:
        return rendered
    nl = "\r\n" if "\r\n" in rendered else "\n"
    block_norm = block.replace("\n", nl)
    pointer = f"Probe receipt: {_markdown_code_span(resolved)}{nl}{nl}"
    return rendered + ("" if rendered.endswith(nl) else nl) + nl + block_norm + pointer


def render_template(template_text, variables):
    text = template_text
    for key, value in variables.items():
        text = text.replace("${" + key + "}", str(value))
    unresolved = sorted(set(re.findall(r"\$\{([^}]+)\}", text)))
    if unresolved:
        raise ValueError("unresolved placeholders: " + ", ".join(unresolved))
    return text


def _validate_repo_relative_pattern(pattern: str, *, label: str) -> None:
    """Fail closed when a repo-relative glob/path attempts traversal or absolute escape."""
    if not pattern or not pattern.strip():
        raise ValueError(f"{label} must not be empty")
    if "\n" in pattern or "\r" in pattern or "\x00" in pattern:
        raise ValueError(f"{label} must not contain control characters: {pattern!r}")
    if pattern.startswith("~"):
        raise ValueError(f"{label} must be a repo-relative path without '~': {pattern!r}")
    drive, rest = os.path.splitdrive(pattern)
    if drive or os.path.isabs(pattern) or rest.startswith(("/", "\\")):
        raise ValueError(f"{label} must be a repo-relative path (not absolute): {pattern!r}")
    parts = re.split(r"[/\\]+", pattern)
    if any(part == ".." for part in parts):
        raise ValueError(f"{label} must not contain '..' traversal components: {pattern!r}")


def _path_within_repo(candidate: str, repo_real: str) -> bool:
    resolved = os.path.realpath(candidate)
    try:
        return os.path.commonpath([repo_real, resolved]) == repo_real
    except ValueError:
        return False


def resolve_goal_file(repo, goal):
    """Contract file for a goal from GDD_GOAL_GLOB; '-' when nothing matches."""
    pattern = config("GDD_GOAL_GLOB", default=DEFAULT_GOAL_GLOB, repo=repo, allow_repo=True)
    _validate_repo_relative_pattern(pattern, label="GDD_GOAL_GLOB")
    expanded = pattern.replace("<goal>", goal)
    _validate_repo_relative_pattern(expanded, label="GDD_GOAL_GLOB")
    repo_real = os.path.realpath(repo)
    raw_matches = sorted(glob.glob(os.path.join(repo_real, expanded)))
    matches = [m for m in raw_matches if _path_within_repo(m, repo_real)]
    if raw_matches and not matches:
        raise ValueError(
            f"GDD_GOAL_GLOB resolved outside repository root {repo_real}: {raw_matches[0]!r}"
        )
    if not matches and pattern == DEFAULT_GOAL_GLOB:
        archive = os.path.join("docs", "goals", "archive", os.path.basename(expanded))
        matches = [
            m for m in sorted(glob.glob(os.path.join(repo_real, archive)))
            if _path_within_repo(m, repo_real)
        ]
    return matches[0] if matches else "-"


def goal_state_header(goal_file):
    """(state, status) words from the first 15 lines of a contract file."""
    try:
        with open(goal_file, encoding="utf-8", errors="replace") as handle:
            head_text = "".join(handle.readline() for _ in range(15))
    except OSError:
        return ""
    found = re.search(r"(?im)^[\s*#]*(?:state|status)[\s*]*:[*\s]*([a-z]+)", head_text)
    return found.group(1).lower() if found else ""


def goal_sizing_header(goal_file):
    """Optional `Sizing:` tier token from the first 15 lines of a goal file, or ''."""
    if not goal_file or goal_file == "-":
        return ""
    try:
        with open(goal_file, encoding="utf-8", errors="replace") as handle:
            head_text = "".join(handle.readline() for _ in range(15))
    except OSError:
        return ""
    found = re.search(r"(?im)^[\s*#]*sizing[\s*]*:[*\s]*([a-z0-9_-]+)", head_text)
    return found.group(1).lower() if found else ""


@dataclass(frozen=True)
class CycleBudget:
    hours: float
    justification: str | None


def _budget_tokens(text):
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


def _positive_finite(value):
    if not math.isfinite(value) or value <= 0:
        raise ValueError("nonpositive or nonfinite cycle duration")
    return value


class _BudgetParser:
    def __init__(self, text):
        self._tokens = _budget_tokens(text)
        self._token = next(self._tokens)

    def _advance(self):
        self._token = next(self._tokens)

    def _number(self):
        kind, value, _ = self._token
        if kind != "number":
            raise ValueError("expected a duration number")
        self._advance()
        decimal = Decimal(value)
        _positive_finite(float(decimal))
        return Fraction(decimal)

    def _unit(self):
        scale = _BUDGET_UNIT_MINUTES.get(self._token[1])
        if scale is None:
            raise ValueError("expected a duration unit")
        self._advance()
        return scale

    def _duration(self, number):
        scale = self._unit()
        minutes = number * scale
        while self._token[0] == "number":
            number = self._number()
            previous, scale = scale, self._unit()
            if scale >= previous:
                raise ValueError("duration units must descend without repeats")
            minutes += number * scale
        return minutes

    def _range_separator(self):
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

    def _end(self):
        if self._token[0] != "end":
            raise ValueError("unexpected text after duration")

    def predicted_hours(self):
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
        if hours == _JUSTIFIED_CYCLE_HOURS and exact_hours < _JUSTIFIED_CYCLE_HOURS:
            return math.nextafter(hours, -math.inf)
        return hours

    def policy_ceiling(self):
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


def _is_word_char(char):
    return char.isalnum() or char == "_"


def _is_meaningful_rationale(text):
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


def _note_prefix(text, start=0):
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


def _note_clauses(group):
    for section in group.split(";"):
        start = 0
        comma = section.find(",")
        while comma != -1:
            if _note_prefix(section, comma + 1)[0]:
                yield section[start:comma]
                start = comma + 1
            comma = section.find(",", comma + 1)
        yield section[start:]


def _budget_justification(text, start):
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


def goal_cycle_budget_spec(goal_file) -> tuple[str | None, CycleBudget | None]:
    """Return the first cycle-budget header and its parse, distinguishing empty from absent."""
    if not goal_file or goal_file == "-":
        return None, None
    try:
        with open(goal_file, encoding="utf-8", errors="replace") as handle:
            for _ in range(15):
                line = handle.readline()
                if not line:
                    break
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
    except OSError:
        pass
    return None, None


def parse_cycle_budget_hours(text):
    """Return the predicted maximum hours for a valid cycle-budget value."""
    budget = parse_cycle_budget(text)
    return budget.hours if budget is not None else None


def goal_cycle_budget_hours(goal_file):
    """Return the predicted maximum hours from a valid goal cycle-budget header."""
    _, budget = goal_cycle_budget_spec(goal_file)
    return budget.hours if budget is not None else None


def goal_requires_oracle(goal_file):
    if goal_file == "-":
        return False
    with open(goal_file, encoding="utf-8") as handle:
        header = "".join(handle.readline() for _ in range(15))
    return bool(re.search(r"(?im)^\s*\**oracle\**\s*:\s*\**required\**\s*$", header))


class HardDispatchProblem(str):
    """A dispatch blocker that cannot be overridden."""


def dispatch_problems(
    stage,
    goal_file,
    goal_state,
    dirty_paths,
    base,
    head,
    has_baseline,
    force=False,
    cycle_budget_hours=None,
    *,
    cycle_budget_raw=None,
    cycle_budget=None,
    active_cycle_seconds=None,
):
    """Why this dispatch must not start. Pure: the caller supplies the facts."""
    problems = []
    hours = cycle_budget.hours if cycle_budget is not None else cycle_budget_hours
    if stage == "implement":
        if cycle_budget_raw is not None and hours is None:
            problems.append(HardDispatchProblem(
                f"contract {goal_file} has an unparseable Cycle Budget: {cycle_budget_raw!r}"
            ))
        if hours is not None and hours > MAX_FULL_CYCLE_HOURS:
            problems.append(HardDispatchProblem(
                f"contract {goal_file} predicts {hours:g}h full cycle "
                f"(exceeds {MAX_FULL_CYCLE_HOURS:g}h max) — reslice into <=1-day verifiable goals"
            ))
    if active_cycle_seconds is not None and active_cycle_seconds >= MAX_FULL_CYCLE_HOURS * 3600:
        problems.append(HardDispatchProblem(
            "OVER_24H_REPLAN: active cycle time is at least 24h — replan before dispatching"
        ))
    if force:
        return problems
    if stage == "implement":
        if goal_file in ("", "-"):
            problems.append(
                "no goal contract found — pass --goal that matches GDD_GOAL_GLOB, "
                "or write the contract first (phase 0)"
            )
        elif "/archive/" in goal_file.replace("\\", "/"):
            problems.append(
                f"contract {goal_file} is archived — an increment starts from an active goal"
            )
        elif goal_state in NOT_READY_STATES:
            problems.append(
                f"contract {goal_file} declares state {goal_state!r}; refine and activate it "
                "in its own commit before implementing"
            )
        if (
            cycle_budget is not None
            and _JUSTIFIED_CYCLE_HOURS <= cycle_budget.hours <= MAX_FULL_CYCLE_HOURS
            and not cycle_budget.justification
        ):
            problems.append(
                f"contract {goal_file} predicts {hours:g}h full cycle without a meaningful "
                "justification — add (justified: ...) before implementing"
            )
    if stage in ("implement", *DIFF_STAGES) and dirty_paths:
        hint = "commit stage output first with gdd.py commit --no-push"
        if not has_baseline:
            hint = (
                "review the dirt and run worktree-scope.py snapshot --label <goal> explicitly"
                if stage == "implement"
                else "resolve the dirt before dispatching without a baseline"
            )
        problems.append(
            f"worktree is dirty before {stage}: {', '.join(dirty_paths)} — {hint}"
        )
    if stage in DIFF_STAGES and base and head and base == head:
        problems.append(
            f"base == head ({head[:7]}): there is no committed range to read — commit the "
            "stage output first (phase 4) or pass --base/--head explicitly"
        )
    return problems


def final_head_for(stage, head_supplied, head, post_head):
    """The SHA a finished-stage row should record.

    An authoring stage changed the tree, so the post-run HEAD is the increment. A report-only
    stage (review, simplify) reviewed the head it was given: when the operator supplied one, the
    checkout may have moved on and the supplied SHA is the fact worth keeping.
    """
    if head_supplied:
        return head
    if stage in AUTHORING_STAGES:
        return post_head
    return head


@dataclass(frozen=True)
class StageRun:
    repo: str
    goal: str
    stage: str
    base: str
    head: str
    head_supplied: bool
    gates: str
    has_plan: bool
    agent: str | None
    model: str | None
    thinking: str | None
    rounds_seen: int
    run_name: str
    run_dir: str


def wait_for_stage(run: StageRun, *, fail, git, complete):
    deadline, delay = time.time() + 6 * 3600, 1
    while True:
        state = agent_run.read_state(run.run_dir)
        if state and not still_running(run.run_dir, state):
            break
        if time.time() > deadline:
            fail(f"wait: run still not finished after 6h: {run.run_name}", 1)
        time.sleep(delay)
        delay = min(delay * 2, 30)

    final_state = agent_run.observed_state(run.run_dir, state)
    exit_code = state.get("exit")
    duration = state.get("duration_s")
    completion = complete()
    if final_state != "done":
        if completion:
            return completion
        ended = (
            f"wait: run ended in {final_state} "
            f"(exit={exit_code if exit_code is not None else '-'}) instead of done"
        )
        remedy = (
            "the attempt is recorded; the operator reconciles the run's partial work "
            "first (phase 7); a further attempt is a new gdd.py stage dispatch that "
            "spends a round (or --over-budget with the owner's approval)"
        )
        fail(f"{ended} — {remedy}", 1)

    post_head = git(run.repo, "rev-parse", "HEAD")
    final_head = final_head_for(run.stage, run.head_supplied, run.head, post_head)
    result = agent_run.read_json(os.path.join(run.run_dir, "result.json"), {})
    verdict = result.get("verdict") if state.get("result") == "valid" else None
    tokens = run_usage(state)
    wall = f"{duration}s" if duration is not None else "unknown"
    note = (
        f"exit={exit_code if exit_code is not None else '-'} "
        f"dur={duration if duration is not None else '-'} "
        f"head={post_head[:7]}"
    )
    if run.has_plan:
        note += (
            f" role={run.stage} route={reported_field(state, 'agent', run.agent)}"
            f" model={reported_field(state, 'model', run.model, observed=True)}"
            f" thinking={reported_field(state, 'thinking', run.thinking, observed=True)}"
            f" wall={wall} tokens={tokens if tokens is not None else 'unknown'}"
        )
    if verdict:
        note += f" verdict={verdict}"
    if completion:
        note += " oracle_blocked=true"
    ledger_append(
        run.repo,
        run.goal,
        run.stage,
        run.base,
        final_head,
        run.gates,
        note=note,
        rounds=run.rounds_seen + 1 if run.stage in ("simplify", "review") else None,
    )
    print(f"finished: state={final_state} {note}")
    print_answer_head(run.run_dir)
    if verdict:
        print(f"result: {verdict}")
        for criterion in result.get("unmet_criteria") or []:
            print(f"  unmet: {criterion}")
    elif state.get("result"):
        print(f"result: {state['result']} {state.get('result_error') or ''}".rstrip())
    return completion


def write_stage_prompt(root_dir, repo_name, goal, stage, rendered, notes):
    stamp = datetime.now().strftime("%H%M%S")
    prompt_dir = os.path.join(
        root_dir,
        datetime.now().strftime("%Y-%m-%d"),
        f"{repo_name}-{goal}",
        "prompts",
    )
    prompt_path = os.path.join(prompt_dir, f"{stage}-{stamp}.md")
    counter = 2
    while os.path.exists(prompt_path):
        prompt_path = os.path.join(prompt_dir, f"{stage}-{stamp}-{counter}.md")
        counter += 1
    os.makedirs(prompt_dir, exist_ok=True)
    with open(prompt_path, "w", encoding="utf-8") as handle:
        handle.write(rendered.rstrip("\n") if notes else rendered)
    if notes:
        # The notes suffix is written without newline translation, so a CRLF inside one
        # note reaches the prompt byte for byte.
        with open(prompt_path, "a", encoding="utf-8", newline="") as handle:
            handle.write(
                "\n\n## Owner notes (run plan)\n\n"
                + "\n".join(f"- {note}" for note in notes)
                + "\n"
            )
    return prompt_path
