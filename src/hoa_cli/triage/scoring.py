"""Deterministic overlap scoring, candidate dedup, and bucket classification for unfettered triage."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Protocol

BUCKETS = ("promote", "harvest-merge", "superseded")
SUPERSEDED_THRESHOLD = 0.50
HARVEST_THRESHOLD = 0.25
NOVEL_HEADINGS_PROTECT_RATIO = 0.55
NAME_SUPERSEDED_RATIO = 0.72
NAME_SUPERSEDED_MIN_OVERLAP = 0.42
HIGH_NOVELTY_HARVEST_RATIO = 0.70
HIGH_NOVELTY_MIN_LINES = 150
CANDIDATE_OVERLAP_THRESHOLD = 0.32

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "for",
        "from",
        "has",
        "have",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "more",
        "must",
        "no",
        "not",
        "of",
        "on",
        "one",
        "only",
        "or",
        "our",
        "out",
        "over",
        "per",
        "run",
        "set",
        "should",
        "skill",
        "skills",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "this",
        "to",
        "use",
        "used",
        "using",
        "via",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "without",
        "work",
        "you",
        "your",
    }
)


class _SkillLike(Protocol):
    name: str
    source: str
    path: str
    description: str
    headings: tuple[str, ...]
    triggers: tuple[str, ...]
    related_skills: tuple[str, ...]
    lines: int


def _normalize_token(tok: str) -> str:
    if len(tok) >= 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def _tokenize(text: str) -> set[str]:
    result: set[str] = set()
    for raw in _TOKEN_RE.findall(text.lower()):
        if len(raw) < 2 or raw in _STOPWORDS:
            continue
        norm = _normalize_token(raw)
        if len(norm) >= 2 and norm not in _STOPWORDS:
            result.add(norm)
    return result


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _containment(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def _bare_name(name: str) -> str:
    stripped = name.lower()
    for prefix in ("hermes-", "hoa-", "ce-", "gdd-"):
        if stripped.startswith(prefix) and len(stripped) > len(prefix):
            return stripped[len(prefix) :]
    return stripped


def name_similarity(cand_name: str, ref_name: str) -> float:
    left_bare, right_bare = _bare_name(cand_name), _bare_name(ref_name)
    left_tokens = {_normalize_token(t) for t in re.split(r"[-_]+", left_bare) if t}
    right_tokens = {_normalize_token(t) for t in re.split(r"[-_]+", right_bare) if t}
    tok_jac = _jaccard(left_tokens, right_tokens)
    tok_contain = _containment(left_tokens, right_tokens)
    seq_ratio = SequenceMatcher(None, left_bare, right_bare).ratio()
    return round(
        max(tok_jac, 0.45 * tok_jac + 0.25 * tok_contain + 0.30 * seq_ratio), 4
    )


def summary_tokens(doc: _SkillLike) -> set[str]:
    parts = [doc.name.replace("-", " "), doc.description, *doc.triggers]
    return _tokenize(" ".join(parts))


def heading_tokens(doc: _SkillLike) -> set[str]:
    return _tokenize(" ".join(doc.headings))


def score_pair(cand: _SkillLike, ref: _SkillLike) -> dict[str, Any]:
    name_sim = name_similarity(cand.name, ref.name)
    cand_kw = summary_tokens(cand)
    ref_kw = summary_tokens(ref)
    kw_jac = round(_jaccard(cand_kw, ref_kw), 4)
    contain = round(_containment(cand_kw, ref_kw), 4)
    cand_hd = heading_tokens(cand)
    ref_hd = heading_tokens(ref)
    hd_jac = round(_jaccard(cand_hd, ref_hd), 4) if ref_hd else 0.0
    related_hit = 1.0 if ref.name in cand.related_skills else 0.0
    if ref_hd:
        raw_score = (
            0.28 * name_sim
            + 0.30 * kw_jac
            + 0.27 * contain
            + 0.15 * hd_jac
            + 0.18 * related_hit
        )
    else:
        raw_score = (
            0.32 * name_sim + 0.33 * kw_jac + 0.35 * contain + 0.18 * related_hit
        )
    overlap = round(min(1.0, raw_score), 4)
    return {
        "name": ref.name,
        "source": ref.source,
        "path": ref.path,
        "overlap_score": overlap,
        "name_similarity": name_sim,
        "keyword_jaccard": kw_jac,
        "heading_jaccard": hd_jac,
        "containment": contain,
    }


def score_candidate_pair(left: _SkillLike, right: _SkillLike) -> dict[str, Any]:
    """Symmetrical lexical/structural overlap between two unfettered candidates."""
    name_sim = name_similarity(left.name, right.name)
    left_kw, right_kw = summary_tokens(left), summary_tokens(right)
    kw_jac = round(_jaccard(left_kw, right_kw), 4)
    contain = round(_containment(left_kw, right_kw), 4)
    left_hd, right_hd = heading_tokens(left), heading_tokens(right)
    hd_jac = round(_jaccard(left_hd, right_hd), 4) if (left_hd and right_hd) else 0.0
    if left_hd and right_hd:
        raw_score = 0.28 * name_sim + 0.30 * kw_jac + 0.27 * contain + 0.15 * hd_jac
    else:
        raw_score = 0.32 * name_sim + 0.33 * kw_jac + 0.35 * contain
    overlap = round(min(1.0, raw_score), 4)
    return {
        "left": left.name,
        "right": right.name,
        "overlap_score": overlap,
        "name_similarity": name_sim,
        "keyword_jaccard": kw_jac,
        "heading_jaccard": hd_jac,
        "containment": contain,
    }


def find_candidate_duplicates(
    candidates: list[Any],
    *,
    threshold: float = CANDIDATE_OVERLAP_THRESHOLD,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Detect overlapping candidate pairs and connected clusters for pre-promotion dedup."""
    pairs: list[dict[str, Any]] = []
    per_candidate: dict[str, list[dict[str, Any]]] = {c.name: [] for c in candidates}
    adj: dict[str, set[str]] = {c.name: set() for c in candidates}
    for i, left in enumerate(candidates):
        for right in candidates[i + 1 :]:
            pair = score_candidate_pair(left, right)
            if pair["overlap_score"] < threshold:
                continue
            pairs.append(pair)
            adj[left.name].add(right.name)
            adj[right.name].add(left.name)
            per_candidate[left.name].append(
                {
                    "name": right.name,
                    "overlap_score": pair["overlap_score"],
                    "name_similarity": pair["name_similarity"],
                    "keyword_jaccard": pair["keyword_jaccard"],
                    "heading_jaccard": pair["heading_jaccard"],
                    "containment": pair["containment"],
                }
            )
            per_candidate[right.name].append(
                {
                    "name": left.name,
                    "overlap_score": pair["overlap_score"],
                    "name_similarity": pair["name_similarity"],
                    "keyword_jaccard": pair["keyword_jaccard"],
                    "heading_jaccard": pair["heading_jaccard"],
                    "containment": pair["containment"],
                }
            )
    for matches in per_candidate.values():
        matches.sort(
            key=lambda m: (-m["overlap_score"], -m["name_similarity"], m["name"])
        )

    visited: set[str] = set()
    clusters: list[dict[str, Any]] = []
    for cand in candidates:
        start = cand.name
        if start in visited or not adj[start]:
            continue
        stack = [start]
        members: list[str] = []
        while stack:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            members.append(node)
            stack.extend(sorted(adj[node] - visited))
        member_set = set(members)
        members.sort()
        cluster_pairs = [
            p for p in pairs if p["left"] in member_set and p["right"] in member_set
        ]
        cluster_pairs.sort(key=lambda p: (-p["overlap_score"], p["left"], p["right"]))
        clusters.append(
            {
                "members": members,
                "max_overlap_score": cluster_pairs[0]["overlap_score"],
                "pairs": cluster_pairs,
            }
        )
    clusters.sort(key=lambda cl: (-cl["max_overlap_score"], cl["members"]))
    return clusters, per_candidate


def classify_deterministic(
    cand: _SkillLike,
    top_matches: list[dict[str, Any]],
    refs_by_key: dict[tuple[str, str], Any],
) -> tuple[str, float, str, bool]:
    if not top_matches:
        return (
            "promote",
            1.0,
            "No curated or external reference catalog entries to compare against.",
            False,
        )
    best = top_matches[0]
    best_ref = refs_by_key[(best["source"], best["name"])]
    cand_hd = heading_tokens(cand)
    ref_surface = heading_tokens(best_ref) | summary_tokens(best_ref)
    novel_ratio = (
        round(len(cand_hd - ref_surface) / len(cand_hd), 4) if cand_hd else 0.0
    )
    score = best["overlap_score"]
    name_sim = best["name_similarity"]
    is_high_novelty = (
        novel_ratio >= HIGH_NOVELTY_HARVEST_RATIO
        and cand.lines >= HIGH_NOVELTY_MIN_LINES
    )
    name_superseded = (
        score >= NAME_SUPERSEDED_MIN_OVERLAP and name_sim >= NAME_SUPERSEDED_RATIO
    )
    if score >= SUPERSEDED_THRESHOLD and novel_ratio < NOVEL_HEADINGS_PROTECT_RATIO:
        rationale = (
            f"High overlap ({score:.2f}) with {best['name']} ({best['source']}); "
            f"novel headings ratio {novel_ratio:.2f}; candidate for owner-approved archival."
        )
        return "superseded", novel_ratio, rationale, False
    if name_superseded:
        if is_high_novelty:
            rationale = (
                f"Name/overlap match ({score:.2f}, name_sim {name_sim:.2f}) with {best['name']} ({best['source']}), "
                f"but high novel headings ratio {novel_ratio:.2f} across {cand.lines} lines; "
                f"harvest-check required before archival."
            )
            return "harvest-merge", novel_ratio, rationale, True
        rationale = (
            f"High overlap ({score:.2f}) with {best['name']} ({best['source']}); "
            f"novel headings ratio {novel_ratio:.2f}; candidate for owner-approved archival."
        )
        return "superseded", novel_ratio, rationale, False
    if score >= HARVEST_THRESHOLD:
        rationale = (
            f"Moderate/high overlap ({score:.2f}) with {best['name']} ({best['source']}) "
            f"with novel headings ratio {novel_ratio:.2f}; inspect for clauses to harvest-merge."
        )
        return "harvest-merge", novel_ratio, rationale, False
    rationale = (
        f"Low overlap (top {score:.2f} vs {best['name']} in {best['source']}); "
        f"appears net-new for port review."
    )
    return "promote", novel_ratio, rationale, False
