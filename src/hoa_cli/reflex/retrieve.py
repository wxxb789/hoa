"""Offline Reflex ranking over explicit local sources; this module never invokes a skill.

The JSON store has ``preferences`` and/or ``incidents`` arrays. Each row has an
``id`` and ``text``, optional ``terms`` and ``hard_negatives`` string arrays,
and optional ``scope`` with exact ``repo``/``stack``/``workflow`` and component-prefix
``path``. POSIX and Windows paths use either slash and reject parent traversal.
Missing request scope cannot match a scoped row. Provided terms replace text as
lexical cues.
Rows default to eligible; a supplied ``status`` must be ``active`` or
``adopted`` to select, and ``active: false`` or ``adopted: false`` excludes a row.
``expires_at`` accepts ISO dates (midnight UTC) or datetimes (naive means UTC).
``conflicted: true`` withholds a row. ``conflicts_with`` referencing another
eligible row of the same kind in scope withholds both rows. Incidents also
require ``verified: true`` and a non-blank ``evidence_ref``; the ref is reported
for selected incidents but never loaded.

A Learn store directory or its ``decisions.jsonl`` supplies only the effective
preferences for the request context. Their values supply the hints.

Automatic ranking requires an exact whole package name or authored cue, two
distinct shared domain words, or a single domain word when neither side has any
other domain words. Generic action verbs are not domain words.
Authored hard negatives are excluded, even when other words match.
At most one unambiguous winner of each kind is rendered. Explicit selection is
manual: it selects by exact package name regardless of implicit invocation
policy and needs no positive evidence. ``exclude_skills`` vetoes exact package
names even in manual selection. Skill hints contain names, never bodies or
descriptions. Matching hidden skills are reported by name but not selected.
The budget counts UTF-8 bytes of the exact snippet (an upper bound for
byte-based tokenizers), capped at 300, and never truncates an item.

Free text without a negation marker uses ordinary lexical ranking. Otherwise
every clause must match the following grammar (case-insensitive):

* ``without|skip|avoid|exclude|no|not|never TARGET`` or
  ``do not|don't|never`` + ``use|run|invoke|apply|call|enable|select TARGET``.
* One or more TARGETs joined by ``and`` or ``or``, optionally preceded by
  ``use of``, then ``is|are|was|were|must|should|shall|will|can|could|would|might|may|does|did|do``
  + ``not|never|no longer``, or a contraction in ``_NEGATED_MODALS``. The
  suffix may be empty or a verb in ``_INVOCATION_VERBS`` or
  ``_PASSIVE_PREDICATES`` (the latter may follow ``be`` or ``to be``),
  optionally ending in ``here``.
* A positive clause is a known name/cue or a listed command followed by a
  flat phrase without coordination, conditionals, or additional modals
  (see ``_DIRECTIVE_HEADS`` and ``_SCOPE_WORDS``).

TARGET is an exact package name or whole authored cue, optionally preceded by
``the``; it is never inferred from keyword overlap. Commas, colons, semicolons,
sentence punctuation, newlines, and ``but``/``however`` separate clauses.
Across a comma, a bare positive name or cue adjacent to a prohibition is
ambiguous; use an explicit command head for the positive clause.
``and`` may introduce a new command, but not if it could be another operand
of a preceding exclusion. ``or`` only coordinates modal subjects. Directives
may start with ``please``. Prohibitions veto their targets and supply no
positive evidence. A contradictory positive clause cannot supply evidence;
other independently parsed clauses can still rank.
Unrecognized scope, including unknown targets, nested negation, or conditional
exceptions, returns ``ambiguous_negation_scope`` even for manual selection. The
marker vocabulary is fixed (see ``_NEGATION_MARKER``). Only known hyphenated
package names shield the words within them from marker recognition.
Use ``--exclude-skill`` with a positive query for exclusions outside this grammar.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml

from ..personal.graph import (
    ENTRY_DESCRIPTION_RE,
    HIDDEN_KEY,
    HTML_COMMENT_RE,
    STOP_WORDS,
    host_skill_dirs,
)
from ..personal.learn import Context, Preference, effective_preferences
from ..personal.skillfile import (
    read_openai_policy,
    read_text_file,
    section_body,
    split_frontmatter,
)
from . import DEFAULT_MAX_TOKENS
from .prefs_store import read_store

_WORDS = re.compile(r"[^\W_]+")
_NEGATED_MODALS = {
    "aren't": "are not",
    "can't": "can not",
    "cannot": "can not",
    "couldn't": "could not",
    "didn't": "did not",
    "doesn't": "does not",
    "don't": "do not",
    "isn't": "is not",
    "mightn't": "might not",
    "mustn't": "must not",
    "shan't": "shall not",
    "shouldn't": "should not",
    "wasn't": "was not",
    "weren't": "were not",
    "won't": "will not",
    "wouldn't": "would not",
}
_LEXICAL_SEPARATOR = re.compile(r"[,.!?;:\n]+|\b(?:but|however|instead)\b")
_DIRECTIVE_SEPARATOR = re.compile(
    r"([,;:.!?\n][\s,;:.!?]*|(?<![\w-])(?:but|however)(?![\w-]))"
)
_ATOM = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*")
_HYPHENATED = re.compile(r"[^\W_]+(?:-[^\W_]+)+")
_NEGATION_MARKER = re.compile(
    r"(?<![^\W_])(?:not|never|no|without|cannot|[^\W_]+n['’]t|"
    r"skip(?:s|ped|ping)?|avoid(?:s|ed|ing|ance)?|exclud(?:e[sd]?|ing)|"
    r"omit(?:s|ted|ting)?|prohibit(?:s|ed|ing|ions?)?|forbi(?:d[sd]?|dden|dding)|forbade|"
    r"ban(?:s|ned|ning)?|disallow(?:s|ed|ing)?|unless|lest|except(?:ing)?|neither|nor|"
    r"instead\s+of|rather\s+than)(?![^\W_])",
    re.IGNORECASE,
)
_MODALS = frozenset(
    "is are was were must should shall will can could would might may does did do".split()
)
_DIRECT_PREFIXES = frozenset("without skip avoid exclude no not never".split())
_INVOCATION_VERBS = frozenset("use run invoke apply call enable select".split())
_PASSIVE_PREDICATES = frozenset(
    "used run invoked applied called enabled selected allowed approved permitted".split()
)
_PREDICATES = _PASSIVE_PREDICATES | _INVOCATION_VERBS
_COORDINATORS = frozenset({"and", "or"})
_SCOPE_WORDS = (
    _COORDINATORS
    | _MODALS
    | frozenset(
        "although as because else even if instead lest only provided so than that then "
        "though till until when whenever where whereas whether while who which yet".split()
    )
)
_SKILL_NEGATION = re.compile(
    r"\b(?:not for|(?:do not|never) use(?: for| when)?)\b", re.IGNORECASE
)
_SENTENCE = re.compile(r"[.!?;\n]+")
_QUOTED_CUE = re.compile(r'(["`])([^"`\n]+)\1')
_SCOPE_FIELDS = ("repo", "path", "stack", "workflow")
_KINDS = ("skill", "preference", "incident")
_ABSTENTION_ORDER = (
    "ambiguous",
    "conflict",
    "hard_negative",
    "negated",
    "low_evidence",
)


@dataclass(frozen=True)
class _Candidate:
    kind: str
    id: str
    hint: str
    words: frozenset[str]
    cues: tuple[str, ...]
    specificity: int = 0
    hard_negatives: tuple[str, ...] = ()
    conflicts_with: tuple[str, ...] = ()
    conflicted: bool = False
    evidence_ref: str | None = None


@dataclass(frozen=True)
class _Lexical:
    text: str
    words: frozenset[str]
    atoms: set[str]

    def contains(self, cue: str) -> bool:
        return f" {cue} " in self.text


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


_NON_CUE_WORDS = frozenset(map(_singular, STOP_WORDS)) | frozenset(
    """
    about above across after again along already around before below between both
    during even first here last next once previous stage still through until
    under unless where while without within beyond been being did had have
    could may might just some there these those yet
    """.split()
)
_COMMAND_VERBS = frozenset(
    """
    add apply audit build change check clean close compare create describe
    design explain find fix generate get implement inspect list make open plan
    read remove review run set show start test update use validate verify write
    """.split()
)
_DIRECTIVE_HEADS = (
    _COMMAND_VERBS | _INVOCATION_VERBS | frozenset({"prefer", "keep", "follow"})
)
_DIRECTIVE_STARTS = _DIRECTIVE_HEADS | _DIRECT_PREFIXES | {"do", "don't"}
_NON_DOMAIN_WORDS = (
    _NON_CUE_WORDS
    | _COMMAND_VERBS
    | frozenset(
        """
    shall
    adding applying auditing building changing checking cleaning closing comparing
    creating describing designing explaining finding fixing generating getting
    implementing inspecting listing making opening planning reading removing
    reviewing running setting showing starting testing updating validating
    verifying writing
    """.split()
    )
)


def _words(text: str) -> str:
    return " ".join(_singular(word) for word in _WORDS.findall(text.casefold()))


def _keywords(
    words: str, *, stop_words: frozenset[str] = _NON_DOMAIN_WORDS
) -> frozenset[str]:
    return frozenset(
        word for word in words.split() if len(word) > 1 and word not in stop_words
    )


def _lexical(parts: list[str], atoms: set[str]) -> _Lexical:
    return _Lexical(" " + " \n ".join(parts) + " ", _keywords(" ".join(parts)), atoms)


def _has_negation(text: str, known: set[str]) -> bool:
    if known and "-" in text:
        text = _HYPHENATED.sub(
            lambda match: " " if match[0].casefold() in known else match[0], text
        )
    return _NEGATION_MARKER.search(text) is not None


@dataclass(frozen=True)
class _Targets:
    names: set[str]
    cues: set[str]
    extra_cue: Callable[[str], bool] | None = None
    tentative: bool = False

    def match(self, phrase: str) -> str | None:
        if phrase in self.names:
            return phrase
        cue = _words(phrase)
        if cue in self.cues or (self.extra_cue is not None and self.extra_cue(cue)):
            return cue
        return None


def _target(tokens: list[str], known: _Targets, *, required: bool = True) -> str | None:
    if not _SCOPE_WORDS.isdisjoint(tokens):
        return None
    phrase = " ".join(tokens)
    if _has_negation(phrase, known.names):
        return None
    cue = known.match(phrase)
    if tokens[:1] == ["the"] and (operand := known.match(phrase[4:])) is not None:
        return None if cue is not None else operand
    if cue is None and known.tentative and required and phrase:
        return phrase
    return cue


def _modal_prohibition(tokens: list[str], known: _Targets) -> set[str]:
    start = 2 if tokens[:2] == ["use", "of"] else 0
    for index in range(start + 1, len(tokens)):
        modal = tokens[index]
        end = index + 1
        if modal not in _NEGATED_MODALS:
            if modal not in _MODALS or end == len(tokens):
                continue
            if tokens[end] in {"not", "never"}:
                end += 1
            elif tokens[end : end + 2] == ["no", "longer"]:
                end += 2
            else:
                continue
        tail = tokens[end:]
        if tail[-1:] == ["here"]:
            tail.pop()
        passive = 2 if tail[:2] == ["to", "be"] else int(tail[:1] == ["be"])
        if passive and (
            len(tail) != passive + 1 or tail[-1] not in _PASSIVE_PREDICATES
        ):
            return set()
        if not passive and tail and (len(tail) != 1 or tail[0] not in _PREDICATES):
            return set()
        denied = set()
        for stop in range(start, index + 1):
            if stop == index or tokens[stop] in _COORDINATORS:
                cue = _target(tokens[start:stop], known)
                if cue is None:
                    return set()
                denied.add(cue)
                start = stop + 1
        return denied
    return set()


def _directive(
    tokens: list[str], known: _Targets, *, previous_denial: bool | None
) -> tuple[Literal["denial", "command", "bare"], str] | None:
    if tokens[:1] == ["please"]:
        tokens = tokens[1:]
    if not tokens:
        return None
    head = tokens[0]
    if tokens[:2] == ["do", "not"]:
        start = 2
    elif head == "don't":
        start = 1
    elif head in _DIRECT_PREFIXES:
        invocation = (
            head == "never" and len(tokens) > 2 and tokens[1] in _INVOCATION_VERBS
        )
        cue = _target(tokens[1:], known, required=not invocation)
        if invocation:
            operand = _target(tokens[2:], known, required=cue is None)
            if cue and operand and cue != operand:
                return None
            cue = cue or operand
        return ("denial", cue) if cue is not None else None
    else:
        phrase = " ".join(tokens)
        if _has_negation(phrase, known.names) or not _SCOPE_WORDS.isdisjoint(tokens):
            return None
        command = head in _DIRECTIVE_HEADS and len(tokens) > 1 and tokens[1] != "of"
        if previous_denial is not None:
            # After "and", require a command that cannot also be an exclusion operand.
            if not command or (
                previous_denial and _target(tokens, known, required=False) is not None
            ):
                return None
        elif not command and not known.tentative and known.match(phrase) is None:
            return None
        return ("command" if command else "bare"), phrase
    if len(tokens) <= start or tokens[start] not in _INVOCATION_VERBS:
        return None
    cue = _target(tokens[start + 1 :], known)
    return ("denial", cue) if cue is not None else None


def _and_directives(tokens: list[str]) -> Iterator[list[str]]:
    start = 0
    for index, word in enumerate(tokens):
        if word != "and":
            continue
        right = index + 1
        if right < len(tokens) and tokens[right] == "please":
            right += 1
        if right < len(tokens) and tokens[right] in _DIRECTIVE_STARTS:
            yield tokens[start:index]
            start = index + 1
    yield tokens[start:]


def _parse_negated_query(
    query: str, known: _Targets
) -> tuple[list[str], set[str]] | None:
    positive = []
    denied = set()
    previous = None
    clauses = _DIRECTIVE_SEPARATOR.split(query.casefold().replace("’", "'"))
    for index in range(0, len(clauses), 2):
        tokens = clauses[index].split()
        if not tokens:
            continue
        if not all(map(_ATOM.fullmatch, tokens)):
            return None
        comma = index > 0 and "," in clauses[index - 1]
        if modal := _modal_prohibition(tokens, known):
            if comma and previous == "bare":
                return None
            denied.update(modal)
            previous = "denial"
            continue
        previous_denial = None
        for part in _and_directives(tokens):
            parsed = _directive(part, known, previous_denial=previous_denial)
            if parsed is None:
                return None
            kind, cue = parsed
            if comma and (
                (previous == "bare" and kind == "denial")
                or (previous == "denial" and kind == "bare")
            ):
                return None
            comma = False
            previous = kind
            previous_denial = kind == "denial"
            if previous_denial:
                denied.add(cue)
            else:
                positive.append(cue)
    return (positive, denied) if denied else None


def _string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: expected a non-blank string")
    return value


def _string_list(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{label}: expected an array of strings")
    return tuple(_string(item, label).strip() for item in value)


def _scope(value: object, label: str) -> Context:
    if not isinstance(value, dict) or value.keys() - set(_SCOPE_FIELDS):
        raise ValueError(
            f"{label}: expected an object with only {', '.join(_SCOPE_FIELDS)} fields"
        )
    fields: dict[str, str | None] = dict.fromkeys(_SCOPE_FIELDS)
    for field, raw in value.items():
        fields[field] = _string(raw, f"{label}.{field}").strip()
    return _parse_scope(fields, label)


def _parse_scope(fields: dict[str, str | None], label: str) -> Context:
    try:
        return Context.parse(**fields)
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from exc


def _specificity(scope: Context) -> int:
    return sum(
        value is not None
        for value in (scope.repo, scope.path, scope.stack, scope.workflow)
    ) + (len(scope.path.parts) if scope.path is not None else 0)


def _flag(row: dict, key: str, label: str) -> bool | None:
    if key not in row:
        return None
    value = row[key]
    if not isinstance(value, bool):
        raise ValueError(f"{label}.{key}: expected a boolean")
    return value


def _expired(value: object, now: datetime, label: str) -> bool:
    try:
        expiry = datetime.fromisoformat(_string(value, label).strip())
    except ValueError:
        raise ValueError(f"{label}: expected an ISO date or datetime") from None
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return expiry <= now


def _learn_candidates(preferences: Iterable[Preference]) -> Iterator[_Candidate]:
    for preference in preferences:
        yield _Candidate(
            "preference",
            preference.id,
            preference.value,
            _keywords(_words(preference.value)),
            (),
            _specificity(preference.context),
        )


def _legacy_candidates(store: dict, request_scope: Context) -> Iterator[_Candidate]:
    now = datetime.now(timezone.utc)
    for key, kind in (("preferences", "preference"), ("incidents", "incident")):
        rows = store.get(key, [])
        if not isinstance(rows, list):
            raise ValueError(f"prefs_store {key}: expected an array")
        seen: set[str] = set()
        for index, row in enumerate(rows):
            label = f"prefs_store {key}[{index}]"
            if not isinstance(row, dict):
                raise ValueError(f"{label}: expected an object")
            identifier = _string(row.get("id"), f"{label}.id").strip()
            if identifier in seen:
                raise ValueError(f"{label}.id: duplicate {kind} ID {identifier!r}")
            seen.add(identifier)
            scope = _scope(row.get("scope", {}), f"{label}.scope")
            if not scope.matches(request_scope):
                continue
            status = row.get("status", "active")
            active = _flag(row, "active", label)
            adopted = _flag(row, "adopted", label)
            if status not in ("active", "adopted", "conflicted") or False in (
                active,
                adopted,
            ):
                continue
            if "expires_at" in row and _expired(
                row["expires_at"], now, f"{label}.expires_at"
            ):
                continue
            evidence_ref = None
            if kind == "incident":
                evidence = row.get("evidence_ref")
                if (
                    _flag(row, "verified", label) is not True
                    or not isinstance(evidence, str)
                    or not evidence.strip()
                ):
                    continue
                evidence_ref = evidence.strip()
            hint = _string(row.get("text"), f"{label}.text")
            terms = _string_list(row.get("terms", []), f"{label}.terms")
            yield _Candidate(
                kind,
                identifier,
                hint,
                _keywords(_words(" ".join(terms) if terms else hint)),
                tuple(
                    cue
                    for term in terms
                    if _keywords(cue := _words(term), stop_words=_NON_CUE_WORDS)
                ),
                _specificity(scope),
                _string_list(row.get("hard_negatives", []), f"{label}.hard_negatives"),
                _string_list(row.get("conflicts_with", []), f"{label}.conflicts_with"),
                status == "conflicted" or _flag(row, "conflicted", label) is True,
                evidence_ref,
            )


def _store_candidates(
    source: Path | None, selectors: dict[str, str | None]
) -> list[_Candidate]:
    store = read_store(source) if source is not None else None
    if isinstance(store, list):
        scope = _parse_scope(selectors, "request scope")
        return list(_learn_candidates(effective_preferences(store, scope)))
    scope = _scope(
        {field: raw for field, raw in selectors.items() if raw is not None},
        "request scope",
    )
    return list(_legacy_candidates(store, scope)) if store is not None else []


def _skill_directories(root: Path | None) -> list[Path]:
    if root is None:
        return []
    try:
        # Stop at packages, whether the supplied root is a catalog or an installation.
        return host_skill_dirs(root, "pi", catalog=False)
    except (OSError, ValueError) as error:
        raise ValueError(f"skills_dir: {error}") from error


def _duplicate_hidden_flag(raw: str) -> bool:
    loader = yaml.SafeLoader(raw)
    try:
        node = loader.get_single_node()
        if not isinstance(node, yaml.MappingNode):
            return False
        loader.flatten_mapping(node)
        return sum(key.value == HIDDEN_KEY for key, _ in node.value) > 1
    finally:
        loader.dispose()


def _skill_text(
    description: str, body: str
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    template = ENTRY_DESCRIPTION_RE.fullmatch(description)
    body = HTML_COMMENT_RE.sub("", body)
    phrases = [HTML_COMMENT_RE.sub("", template[1] if template else description)]
    phrases.extend(
        section_body(body, heading) or "" for heading in ("Triggers", "When to Use")
    )
    positives = []
    negatives = []
    cues = []
    for index, phrase in enumerate(phrases):
        for clause in _SENTENCE.split(phrase):
            negative = _SKILL_NEGATION.search(clause)
            if negative is not None:
                # Exclusion phrases often end with a parenthesized skill reference.
                tail = re.sub(r"\([^)]*\)", "", clause[negative.end() :])
                negatives.extend(re.split(r",|\bor\b", tail))
                clause = clause[: negative.start()]
            positives.append(clause)
            if index:  # Quoted prompts in trigger sections are authored cues.
                for _, prompt in _QUOTED_CUE.findall(clause):
                    cue = _words(prompt)
                    if len(_keywords(cue, stop_words=_NON_CUE_WORDS)) >= 2:
                        cues.append(cue)
    for heading in ("Hard Negatives", "When Not to Use"):
        negatives.extend((section_body(body, heading) or "").splitlines())
    return " ".join(positives), tuple(cues), tuple(negatives)


def _skill_candidates(
    directories: list[Path], *, manual: bool
) -> Iterator[tuple[_Candidate, bool]]:
    for directory in directories:
        identifier = directory.name
        skill_md = directory / "SKILL.md"
        try:
            frontmatter, raw, body = split_frontmatter(
                read_text_file(skill_md), skill_md
            )
        except (OSError, ValueError):
            # A YAML error can quote text from a hidden package.
            raise ValueError(
                f"skills_dir: cannot read metadata for skill {identifier!r}"
            ) from None
        is_hidden = frontmatter.get(HIDDEN_KEY, False) is not False or (
            HIDDEN_KEY in frontmatter and _duplicate_hidden_flag(raw)
        )
        if not is_hidden:
            metadata = frontmatter.get("metadata", {})
            if not isinstance(metadata, dict):
                raise ValueError(
                    f"skills_dir: skill {identifier!r} metadata must be a mapping"
                )
            try:
                policy, policy_error = read_openai_policy(
                    directory / "agents" / "openai.yaml"
                )
            except UnicodeError:
                policy, policy_error = None, "invalid UTF-8"
            is_hidden = (
                policy is False
                or policy_error is not None
                or metadata.get("opencode/autoinvoke") is False
            )
            role = metadata.get("kind")
            if (
                not manual
                and not is_hidden
                and isinstance(role, str)
                and role.strip() in ("mechanism", "stage")
            ):
                continue
        description = frontmatter.get("description")
        description = description if isinstance(description, str) else ""
        positive, cues, negatives = _skill_text(description, body)
        candidate = _Candidate(
            "skill",
            identifier,
            f"Skill: {identifier}",
            _keywords(_words(f"{identifier} {positive}")),
            cues,
            hard_negatives=negatives,
        )
        yield candidate, is_hidden


def _matches_cue(candidate: _Candidate, query: _Lexical) -> bool:
    return (
        candidate.kind == "skill" and candidate.id.casefold() in query.atoms
    ) or any(query.contains(cue) for cue in candidate.cues)


def _score(candidate: _Candidate, query: _Lexical) -> int:
    matched = len(candidate.words & query.words)
    whole_cue = _matches_cue(candidate, query)
    if whole_cue or matched >= 2 or (matched == 1 and candidate.words == query.words):
        return 2 * matched + 4 * whole_cue
    return 0


def _normalized_prompt(text: str) -> str:
    return _words(
        _NEGATION_MARKER.sub(
            lambda match: _NEGATED_MODALS.get(match[0].replace("’", "'"), match[0]),
            text.casefold(),
        )
    )


def _matches_hard_negative(
    prompt: str, full_text: str, positive_text: str, positive_words: set[str]
) -> bool:
    words = _normalized_prompt(prompt)
    if not words:
        return False
    if _NEGATION_MARKER.search(prompt):
        return f" {words} " in full_text
    terms = frozenset(words.split()) - {"a", "an", "the", "please"}
    return f" {words} " in positive_text or (
        len(terms) >= 2 and terms <= positive_words
    )


def _denied(candidate: _Candidate, targets: set[str]) -> bool:
    return bool(targets) and (
        (candidate.kind == "skill" and candidate.id.casefold() in targets)
        or not targets.isdisjoint(candidate.cues)
    )


def _excluded(candidate: _Candidate, names: set[str], cues: set[str]) -> bool:
    return (candidate.kind == "skill" and candidate.id in names) or _denied(
        candidate, cues
    )


def _rank(
    candidates: list[_Candidate],
    positive: _Lexical,
    query: str,
    unavailable: set[str],
    excluded_names: set[str],
    denied_cues: set[str],
) -> tuple[list[_Candidate], str]:
    scoped_ids = {(candidate.kind, candidate.id) for candidate in candidates}
    conflicts = set()
    for candidate in candidates:
        key = (candidate.kind, candidate.id)
        if candidate.conflicted:
            conflicts.add(key)
        for other in candidate.conflicts_with:
            peer = (candidate.kind, other)
            if peer != key and peer in scoped_ids:
                conflicts.update((key, peer))
    ranked: dict[str, list[tuple[int, _Candidate]]] = {kind: [] for kind in _KINDS}
    reasons = {"negated"} if denied_cues else set()
    positive_words: set[str] | None = None
    for candidate in candidates:
        if _excluded(candidate, excluded_names, denied_cues):
            reasons.add("negated")
            continue
        strength = _score(candidate, positive)
        if not strength:
            reasons.add("low_evidence")
            continue
        if candidate.kind == "skill" and candidate.id in unavailable:
            reasons.add("ambiguous")
            continue
        if candidate.hard_negatives:
            if positive_words is None:
                parts = positive.text.split()
                positive_text = " " + " ".join(parts) + " "
                positive_words = set(parts)
                full_text = (
                    f" {_normalized_prompt(query)} " if denied_cues else positive_text
                )
            if any(
                _matches_hard_negative(
                    example, full_text, positive_text, positive_words
                )
                for example in candidate.hard_negatives
            ):
                reasons.add("hard_negative")
                continue
        if (candidate.kind, candidate.id) in conflicts:
            reasons.add("conflict")
        else:
            # Enough scoped specificity can resolve equal lexical evidence, never create it.
            ranked[candidate.kind].append(
                (strength + min(candidate.specificity, 3) * 3, candidate)
            )
    winners = []
    for ranks in ranked.values():
        ranks.sort(key=lambda pair: (-pair[0], pair[1].id))
        if len(ranks) > 1 and ranks[0][0] - ranks[1][0] <= 2:
            reasons.add("ambiguous")
        elif ranks:
            winners.append(ranks[0])
    winners.sort(key=lambda pair: (-pair[0], pair[1].kind, pair[1].id))
    reason = next(
        (reason for reason in _ABSTENTION_ORDER if reason in reasons), "no_candidates"
    )
    return [candidate for _, candidate in winners], reason


def _report(
    candidates: list[_Candidate], hidden: set[str], reason: str, budget: int
) -> dict:
    used = 0
    selected = []
    hints = []
    for candidate in candidates:
        try:
            size = len(candidate.hint.encode("utf-8")) + (2 if hints else 0)
        except UnicodeError:
            raise ValueError(
                f"{candidate.kind} {candidate.id!r}: hint is not valid UTF-8"
            ) from None
        if used + size > budget:
            continue
        entry = {"kind": candidate.kind, "id": candidate.id}
        if candidate.evidence_ref is not None:
            entry["evidence_ref"] = candidate.evidence_ref
        selected.append(entry)
        hints.append(candidate.hint)
        used += size
    return {
        "status": "selected" if selected else "abstain",
        "selected": selected,
        "reason": reason if selected or not candidates else "budget_exceeded",
        "skipped_hidden": sorted(hidden),
        "snippet": "\n\n".join(hints),
        "tokens": used,
        "budget_unit": "utf8_bytes",
    }


def retrieve(
    *,
    query: str,
    repo: str | None = None,
    path: str | None = None,
    stack: str | None = None,
    workflow: str | None = None,
    skills_dir: Path | None = None,
    prefs_store: Path | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    explicit_skill: str | None = None,
    exclude_skills: Sequence[str] = (),
) -> dict:
    """Return bounded local hints or a machine-readable abstention."""
    if not isinstance(query, str):
        raise ValueError("query: expected task text as a string")
    if type(max_tokens) is not int or max_tokens < 0:
        raise ValueError("max_tokens: expected a non-negative integer")
    budget = min(max_tokens, DEFAULT_MAX_TOKENS)
    if not isinstance(exclude_skills, Sequence) or isinstance(exclude_skills, str):
        raise ValueError("exclude_skills: expected a sequence of skill names")
    excluded_names = {
        _string(name, "exclude_skills").strip() for name in exclude_skills
    }
    explicit = None
    if explicit_skill is not None:
        explicit = _string(explicit_skill, "explicit_skill").strip()
        if explicit in excluded_names:
            return _report([], set(), "negated", budget)
    directories = _skill_directories(skills_dir)
    has_negation = _NEGATION_MARKER.search(query) is not None
    names = (
        {directory.name.casefold() for directory in directories}
        if has_negation
        else set()
    )
    if has_negation and "-" in query:
        has_negation = _has_negation(query, names)
    if explicit is not None:
        matches = sum(directory.name == explicit for directory in directories)
        if matches != 1:
            detail = "not found" if matches == 0 else "ambiguous"
            raise ValueError(f"explicit_skill: {explicit!r} {detail} in skills_dir")
        if not has_negation:
            candidate = _Candidate(
                "skill", explicit, f"Skill: {explicit}", frozenset(), ()
            )
            return _report([candidate], set(), "explicit_skill", budget)

    selectors = {"repo": repo, "path": path, "stack": stack, "workflow": workflow}
    candidates: list[_Candidate] | None = None
    store_cues: set[str] | None = None
    skills: Iterator[tuple[_Candidate, bool]] | list[tuple[_Candidate, bool]] = (
        _skill_candidates(directories, manual=explicit is not None)
    )
    denied_cues: set[str] = set()
    if has_negation:
        skills = list(skills)
        cues = {cue for candidate, _ in skills for cue in candidate.cues}

        def has_store_cue(cue: str) -> bool:
            nonlocal candidates, store_cues
            if store_cues is None:
                # A missing cue is only worth looking up if the whole query can parse.
                if (
                    _parse_negated_query(query, _Targets(names, cues, tentative=True))
                    is None
                ):
                    store_cues = set()
                else:
                    candidates = _store_candidates(prefs_store, selectors)
                    store_cues = {
                        term for candidate in candidates for term in candidate.cues
                    }
            return cue in store_cues

        parsed = _parse_negated_query(
            query,
            _Targets(
                names,
                cues,
                has_store_cue if explicit is None and prefs_store is not None else None,
            ),
        )
        if parsed is None:
            result = _report([], set(), "ambiguous_negation_scope", budget)
            result["diagnostic"] = {
                "message": "Clarify the query or use a positive query with --exclude-skill NAME."
            }
            return result
        clauses, denied_cues = parsed
        if explicit is not None:
            candidate = next(
                candidate for candidate, _ in skills if candidate.id == explicit
            )
            if _denied(candidate, denied_cues):
                return _report([], set(), "negated", budget)
            return _report([candidate], set(), "explicit_skill", budget)
        conflicts = denied_cues.copy()
        for candidate, hidden in skills:
            if not hidden and _denied(candidate, denied_cues):
                conflicts.add(candidate.id.casefold())
                conflicts.update(candidate.cues)
        conflicting_names = names & conflicts
        conflicting_cues = {f" {cue} " for cue in conflicts - names}
        remaining = []
        atoms = set()
        for clause in clauses:
            tokens = clause.split()
            if not conflicting_names.isdisjoint(tokens):
                continue
            words = _words(clause)
            padded = f" {words} "
            if not any(cue in padded for cue in conflicting_cues):
                remaining.append(words)
                atoms.update(tokens)
        if not remaining:
            return _report([], set(), "negated", budget)
        positive = _lexical(remaining, atoms)
    else:
        folded = query.casefold()
        positive = _lexical(
            [_words(clause) for clause in _LEXICAL_SEPARATOR.split(folded)],
            set(_ATOM.findall(folded)),
        )

    if candidates is None:
        candidates = _store_candidates(prefs_store, selectors)
    skipped_hidden: set[str] = set()
    for candidate, hidden in skills:
        if not hidden:
            candidates.append(candidate)
        elif not _excluded(candidate, excluded_names, denied_cues) and _score(
            candidate, positive
        ):
            skipped_hidden.add(candidate.id)
    if not candidates:
        if denied_cues or any(
            directory.name in excluded_names for directory in directories
        ):
            reason = "negated"
        else:
            reason = "hidden_only" if skipped_hidden else "no_candidates"
        return _report([], skipped_hidden, reason, budget)
    duplicate = {
        name
        for name, count in Counter(directory.name for directory in directories).items()
        if count > 1
    }
    winners, abstention = _rank(
        candidates, positive, query, duplicate, excluded_names, denied_cues
    )
    return _report(
        winners, skipped_hidden, "lexical_match" if winners else abstention, budget
    )
