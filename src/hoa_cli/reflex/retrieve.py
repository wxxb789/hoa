"""Offline Reflex ranking over explicit local sources; this module never invokes a skill.

The JSON store has ``preferences`` and/or ``incidents`` arrays. Each row has an
``id`` and ``text``, optional ``terms`` and ``hard_negatives`` string arrays,
and optional ``scope`` with exact ``repo``/``workflow`` and component-prefix
``path``. Paths use either slash and reject parent traversal. Missing request
scope cannot match a scoped row. Provided terms replace text as lexical cues.
Rows default to eligible; a supplied ``status`` must be ``active`` or
``adopted`` to select, and ``active: false`` or ``adopted: false`` excludes a row.
``expires_at`` accepts ISO dates (midnight UTC) or datetimes (naive means UTC).
``conflicted: true`` withholds a row. ``conflicts_with`` referencing another
eligible row of the same kind in scope withholds both rows. Incidents also
require ``verified: true`` and a non-blank ``evidence_ref``; the ref is reported
for selected incidents but never loaded.

Automatic ranking requires a whole skill name or authored cue, two distinct
shared domain words, or a single domain word when neither side has any other
domain words. Generic action verbs are not domain words.
Negated cues and hard negatives are excluded, even when other words match.
At most one unambiguous winner of each kind is rendered. Explicit selection is
manual: it selects by lexical package name regardless of implicit invocation
policy and needs no lexical evidence. Skill hints contain names, never bodies
or descriptions. Matching hidden skills are reported by name but not selected.
The budget counts UTF-8 bytes of the exact snippet (an upper bound for
byte-based tokenizers), capped at 300, and never truncates an item.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

import yaml

from ..personal.graph import (
    ENTRY_DESCRIPTION_RE,
    HIDDEN_KEY,
    HTML_COMMENT_RE,
    STOP_WORDS,
    host_skill_dirs,
)
from ..personal.skillfile import (
    read_openai_policy,
    read_text_file,
    section_body,
    split_frontmatter,
)
from . import DEFAULT_MAX_TOKENS

_WORDS = re.compile(r"[^\W_]+")
_CONTRACTION = re.compile(r"\b(?:\w+n['’]t|cannot)\b")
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
_CLAUSE = re.compile(r"[,.!?;:\n]+|\b(?:but|however|instead(?!\s+of\b))\b")
_AND = re.compile(r"(?<=\s)and(?=\s)")
_COMMAND_HEAD = re.compile(
    r"\s*(?:please\s+)?(?:(?:i|we|you|they)\s+)?(\w+)\s+(?!of\b)(?=\S)"
)
# Contractions have already been expanded by the time clauses are split.
_NEGATIVE_COMMAND = re.compile(
    r"\s+(?:please\s+)?(?:do\s+not|never|avoid|skip|without|not\s+use)\b"
)
_POSITIVE_COMMAND = re.compile(
    r"\s+(?:please\s+)?(?:use|run|invoke|apply|call|enable|prefer|select|keep|follow)\b"
    r"(?!\s+of\b)"
)
_MODALS = (
    r"must|should|shall|will|can|could|would|may|might|is|are|was|were|be|do|does|did"
)
_NEGATED = r"not(?!\s+only\b)|never|no\s+longer"
_SUBJECT_NEGATION = re.compile(rf"\s+[\w-]+\s+(?:{_MODALS})\s+(?:{_NEGATED})\b")
_NEGATION = re.compile(
    rf"\b(?:(?:(?P<modal>{_MODALS})\s+)?(?:{_NEGATED})"
    r"|no|avoid|skip|exclude|omit|without|rather than|instead of)\b"
)
_SKILL_NEGATION = re.compile(
    r"\b(?:not for|(?:do not|never) use(?: for| when)?)\b", re.IGNORECASE
)
_SENTENCE = re.compile(r"[.!?;\n]+")
_QUOTED_CUE = re.compile(r'(["`])([^"`\n]+)\1')
_SCOPE_FIELDS = ("repo", "path", "workflow")
_KINDS = ("skill", "preference", "incident")
_ABSTENTION_ORDER = (
    "ambiguous",
    "conflict",
    "hard_negative",
    "negated",
    "low_evidence",
)
_Scope = dict[str, str | PurePosixPath]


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


def _lexical(clauses: list[str]) -> _Lexical:
    parts = [_words(clause) for clause in clauses]
    return _Lexical(" " + " \n ".join(parts) + " ", _keywords(" ".join(parts)))


def _expand_contraction(match: re.Match[str]) -> str:
    return _NEGATED_MODALS.get(match[0].replace("’", "'"), "not")


def _coordinated_clauses(clause: str) -> Iterator[str]:
    start = 0
    for conjunction in _AND.finditer(clause):
        end = conjunction.start()
        right = conjunction.end()
        if not _NEGATIVE_COMMAND.match(clause, right):
            if _SUBJECT_NEGATION.match(clause, right):
                continue
            if not _POSITIVE_COMMAND.match(clause, right):
                head = _COMMAND_HEAD.match(clause, start, end)
                if (
                    not head
                    or head[1] not in _COMMAND_VERBS
                    or _NEGATION.search(clause, start, end)
                ):
                    continue
        yield clause[start:end]
        start = right
    yield clause[start:]


def _query_lexical(query: str) -> tuple[_Lexical, _Lexical, _Lexical]:
    clauses = _CLAUSE.split(_CONTRACTION.sub(_expand_contraction, query.casefold()))
    positive = []
    negative = []
    for clause in clauses:
        if not _NEGATION.search(clause):
            positive.append(clause)
            continue
        for part in _coordinated_clauses(clause):
            negation = _NEGATION.search(part)
            if negation is None:
                positive.append(part)
            elif negation["modal"] is not None:
                negative.append(part)
            else:
                positive.append(part[: negation.start()])
                negative.append(part[negation.end() :])
    return _lexical(clauses), _lexical(positive), _lexical(negative)


def _string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: expected a non-blank string")
    return value


def _string_list(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{label}: expected an array of strings")
    return tuple(_string(item, label).strip() for item in value)


def _scope_path(value: str, label: str) -> PurePosixPath:
    path = PurePosixPath(value.replace("\\", "/"))
    if ".." in path.parts:
        raise ValueError(f"{label}: parent traversal is not a valid scope component")
    return path


def _scope(value: object, label: str) -> _Scope:
    if not isinstance(value, dict) or value.keys() - set(_SCOPE_FIELDS):
        raise ValueError(
            f"{label}: expected an object with only repo, path, and workflow fields"
        )
    result: _Scope = {}
    for key, raw in value.items():
        field = f"{label}.{key}"
        text = _string(raw, field).strip()
        result[key] = _scope_path(text, field) if key == "path" else text
    return result


def _specificity(scope: _Scope, request_scope: _Scope) -> int | None:
    specificity = len(scope)
    for key, expected in scope.items():
        actual = request_scope.get(key)
        if isinstance(expected, PurePosixPath):
            if not isinstance(actual, PurePosixPath) or not actual.is_relative_to(
                expected
            ):
                return None
            specificity += len(expected.parts)
        elif actual != expected:
            return None
    return specificity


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


def _store_candidates(source: Path, request_scope: _Scope) -> Iterator[_Candidate]:
    try:
        store = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(
            f"prefs_store {source}: cannot read UTF-8 JSON ({error})"
        ) from error
    if not isinstance(store, dict) or not (store.keys() & {"preferences", "incidents"}):
        raise ValueError(
            f"prefs_store {source}: expected an object with preferences or incidents arrays"
        )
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
            specificity = _specificity(scope, request_scope)
            if specificity is None:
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
                specificity,
                _string_list(row.get("hard_negatives", []), f"{label}.hard_negatives"),
                _string_list(row.get("conflicts_with", []), f"{label}.conflicts_with"),
                status == "conflicted" or _flag(row, "conflicted", label) is True,
                evidence_ref,
            )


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
    directories: list[Path],
    positive_query: _Lexical,
    negative_query: _Lexical,
    skipped_hidden: set[str],
) -> Iterator[_Candidate]:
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
                not is_hidden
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
            (_words(identifier), *cues),
            hard_negatives=negatives,
        )
        if is_hidden:
            if not _matches_cue(candidate, negative_query) and _score(
                candidate, positive_query
            ):
                skipped_hidden.add(identifier)
        else:
            yield candidate


def _matches_cue(candidate: _Candidate, query: _Lexical) -> bool:
    return any(cue and query.contains(cue) for cue in candidate.cues)


def _score(candidate: _Candidate, query: _Lexical) -> int:
    matched = len(candidate.words & query.words)
    whole_cue = _matches_cue(candidate, query)
    if whole_cue or matched >= 2 or (matched == 1 and candidate.words == query.words):
        return 2 * matched + 4 * whole_cue
    return 0


def _matches_hard_negative(prompt: str, query: str, query_words: set[str]) -> bool:
    prompt = _CONTRACTION.sub(_expand_contraction, prompt.casefold())
    words = _words(prompt)
    terms = frozenset(words.split()) - {"a", "an", "the", "please"}
    # Allow extra query words, but don't treat a negated example as a positive one.
    return bool(words) and (
        f" {words} " in query
        or (not _NEGATION.search(prompt) and len(terms) >= 2 and terms <= query_words)
    )


def _rank(
    candidates: list[_Candidate],
    lexical: tuple[_Lexical, _Lexical, _Lexical],
    unavailable: set[str],
) -> tuple[list[_Candidate], str]:
    full, positive, negative = lexical
    query_words = full.text.split()
    full_text = " " + " ".join(query_words) + " "
    full_words = set(query_words)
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
    reasons = set()
    for candidate in candidates:
        if _matches_cue(candidate, negative):
            reasons.add("negated")
            continue
        strength = _score(candidate, positive)
        if not strength:
            reasons.add("negated" if _score(candidate, full) else "low_evidence")
        elif candidate.kind == "skill" and candidate.id in unavailable:
            reasons.add("ambiguous")
        elif any(
            _matches_hard_negative(example, full_text, full_words)
            for example in candidate.hard_negatives
        ):
            reasons.add("hard_negative")
        elif (
            matched := candidate.words & positive.words
        ) and matched <= negative.words:
            reasons.add("negated")
        elif (candidate.kind, candidate.id) in conflicts:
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
    workflow: str | None = None,
    skills_dir: Path | None = None,
    prefs_store: Path | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    explicit_skill: str | None = None,
) -> dict:
    """Return bounded local hints or a machine-readable abstention."""
    if not isinstance(query, str):
        raise ValueError("query: expected task text as a string")
    if type(max_tokens) is not int or max_tokens < 0:
        raise ValueError("max_tokens: expected a non-negative integer")
    budget = min(max_tokens, DEFAULT_MAX_TOKENS)
    request_scope = _scope(
        {
            key: value
            for key, value in zip(_SCOPE_FIELDS, (repo, path, workflow), strict=True)
            if value is not None
        },
        "request scope",
    )
    directories = _skill_directories(skills_dir)
    lexical = _query_lexical(query)
    if explicit_skill is not None:
        name = _string(explicit_skill, "explicit_skill").strip()
        matches = sum(directory.name == name for directory in directories)
        if matches != 1:
            detail = "not found" if matches == 0 else "ambiguous"
            raise ValueError(f"explicit_skill: {name!r} {detail} in skills_dir")
        if lexical[2].contains(_words(name)):
            return _report([], set(), "negated", budget)
        candidate = _Candidate("skill", name, f"Skill: {name}", frozenset(), ())
        return _report([candidate], set(), "explicit_skill", budget)

    skipped_hidden: set[str] = set()
    candidates = list(
        _skill_candidates(directories, lexical[1], lexical[2], skipped_hidden)
    )
    if prefs_store is not None:
        candidates.extend(_store_candidates(prefs_store, request_scope))
    if not candidates:
        reason = "hidden_only" if skipped_hidden else "no_candidates"
        return _report([], skipped_hidden, reason, budget)
    duplicate = {
        name
        for name, count in Counter(directory.name for directory in directories).items()
        if count > 1
    }
    winners, abstention = _rank(candidates, lexical, duplicate)
    return _report(
        winners, skipped_hidden, "lexical_match" if winners else abstention, budget
    )
