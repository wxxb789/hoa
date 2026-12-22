"""Multi-channel tokenization for rule reconciliation."""

from __future__ import annotations

import re

_BACKTICK_RE = re.compile(r"`([^`\n]{2,80})`")
_CLI_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_])--[a-z][a-z0-9-]{1,40}\b")
_ENV_VAR_RE = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./:-]{2,}")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{1,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "into",
        "when",
        "then",
        "only",
        "must",
        "never",
        "always",
        "should",
        "have",
        "has",
        "been",
        "were",
        "will",
        "would",
        "could",
        "also",
        "more",
        "most",
        "some",
        "each",
        "than",
        "what",
        "where",
        "which",
        "while",
        "before",
        "after",
        "about",
        "above",
        "below",
        "under",
        "over",
        "between",
        "through",
        "during",
        "without",
        "within",
        "not",
        "are",
        "was",
        "but",
        "can",
        "use",
        "used",
        "using",
        "all",
        "any",
        "one",
        "two",
        "new",
        "run",
        "set",
        "get",
        "file",
        "files",
        "line",
        "lines",
    }
)


def _stem_en(word: str) -> str:
    w = word.lower()
    if len(w) <= 3:
        return w
    for suffix in ("ings", "ing", "ied", "ies", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            if suffix in ("ied", "ies"):
                return w[:-3] + "y"
            return w[: -len(suffix)]
    return w


def tokenize_weighted(text: str) -> dict[str, float]:
    """Extract multi-channel weighted terms: code/path identifiers, English words, and CJK 2/3-grams."""
    weights: dict[str, float] = {}

    def _add(term: str, weight: float) -> None:
        if not term:
            return
        weights[term] = weights.get(term, 0.0) + weight

    # Channel 1: high-signal code/CLI/env/path identifiers (2.5x)
    ident_sources: list[str] = []
    ident_sources.extend(_BACKTICK_RE.findall(text))
    ident_sources.extend(_CLI_FLAG_RE.findall(text))
    ident_sources.extend(_ENV_VAR_RE.findall(text))
    for match in _IDENT_RE.findall(text):
        if any(ch in match for ch in ("_", "/", ".", "-", ":")) or any(
            c.isupper() for c in match[1:]
        ):
            ident_sources.append(match)
    for raw in ident_sources:
        cleaned = raw.strip("`'\"()[]{}.,;:")
        if len(cleaned) < 2:
            continue
        low = cleaned.lower()
        _add(f"id:{low}", 2.5)
        for part in re.split(r"[/\\._:\-\s]+", cleaned):
            if len(part) >= 2:
                _add(f"id:{part.lower()}", 1.2)
            for sub in _CAMEL_SPLIT_RE.findall(part):
                if len(sub) >= 2:
                    sub_low = _stem_en(sub)
                    if sub_low not in _STOPWORDS:
                        _add(f"en:{sub_low}", 0.8)

    # Channel 2: normalized English words (1.0x)
    for word in _WORD_RE.findall(text):
        low = _stem_en(word)
        if len(low) >= 2 and low not in _STOPWORDS:
            _add(f"en:{low}", 1.0)

    # Channel 3: CJK character 2-grams and 3-grams (1.2x)
    for run in _CJK_RUN_RE.findall(text):
        n = len(run)
        for i in range(n - 1):
            _add(f"zh:{run[i : i + 2]}", 1.2)
        for i in range(n - 2):
            _add(f"zh:{run[i : i + 3]}", 1.2)

    return weights
