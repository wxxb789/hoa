"""Validation and production of ``hoa.proposal.v1`` reflection proposals."""

from __future__ import annotations

import re

REQUIRED_KEYS = (
    "schema_version",
    "proposal_id",
    "title",
    "rationale",
    "target_skill",
    "target_section",
    "proposed_markdown",
    "positive_examples",
    "hard_negatives",
    "evidence_refs",
    "data_origin",
    "weakens_gate",
)
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_GATE_WEAKENING_RE = re.compile(
    r"(?i)\b(?:skip|disable|bypass|remove|weaken|ignore)\b[^.\n]{0,40}"
    r"\b(?:gate|gates|review|verification|merge|checks?)\b"
)


def comparison_evidence_ref(baseline_id: str, candidate_id: str) -> str:
    return f"mirror-compare:{baseline_id}->{candidate_id}"


def _non_empty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _exact_keys(obj: dict, expected: tuple[str, ...], loc: str) -> None:
    missing = [key for key in expected if key not in obj]
    if missing:
        raise ValueError(f"{loc}: missing required key(s): {', '.join(missing)}")
    extra = sorted(set(obj) - set(expected))
    if extra:
        raise ValueError(f"{loc}: unexpected key(s): {', '.join(extra)}")


def validate_proposal(proposal: object, *, expected_origin: str | None = None) -> dict:
    if not isinstance(proposal, dict):
        raise ValueError("proposal must be a JSON object")
    _exact_keys(proposal, REQUIRED_KEYS, "proposal")
    if proposal["schema_version"] != "hoa.proposal.v1":
        raise ValueError(
            f"proposal.schema_version must be 'hoa.proposal.v1', got {proposal['schema_version']!r}"
        )
    if not _non_empty_str(proposal["proposal_id"]) or not _SLUG_RE.fullmatch(
        proposal["proposal_id"]
    ):
        raise ValueError(
            f"proposal.proposal_id must be a kebab-case identifier, got {proposal['proposal_id']!r}"
        )
    for field in ("title", "rationale", "target_section", "proposed_markdown"):
        if not _non_empty_str(proposal[field]):
            raise ValueError(f"proposal.{field} must be a non-empty string")
    target_skill = proposal["target_skill"]
    if target_skill is not None and (
        not isinstance(target_skill, str) or not _SLUG_RE.fullmatch(target_skill)
    ):
        raise ValueError(
            f"proposal.target_skill must be null or a kebab-case slug, got {target_skill!r}"
        )
    for field, expected_match in (
        ("positive_examples", True),
        ("hard_negatives", False),
    ):
        items = proposal[field]
        if not isinstance(items, list) or not items:
            raise ValueError(f"proposal.{field} must be a non-empty array")
        for index, item in enumerate(items):
            loc = f"proposal.{field}[{index}]"
            if not isinstance(item, dict):
                raise ValueError(f"{loc} must be an object")
            _exact_keys(item, ("prompt", "expected_match"), loc)
            if not _non_empty_str(item["prompt"]):
                raise ValueError(f"{loc}.prompt must be a non-empty string")
            if item["expected_match"] is not expected_match:
                raise ValueError(
                    f"{loc}.expected_match must be {str(expected_match).lower()}, got {item['expected_match']!r}"
                )
    refs = proposal["evidence_refs"]
    if not isinstance(refs, list) or not refs:
        raise ValueError("proposal.evidence_refs must be a non-empty array")
    for index, item in enumerate(refs):
        loc = f"proposal.evidence_refs[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{loc} must be an object")
        _exact_keys(item, ("source", "ref", "summary"), loc)
        for field in ("source", "ref", "summary"):
            if not _non_empty_str(item[field]):
                raise ValueError(f"{loc}.{field} must be a non-empty string")
    origin = proposal["data_origin"]
    if origin not in ("measured", "synthetic"):
        raise ValueError(
            f"proposal.data_origin must be 'measured' or 'synthetic', got {origin!r}"
        )
    if origin == "measured":
        haystack = " ".join(
            [
                proposal["rationale"],
                proposal["proposed_markdown"],
                *(str(item["summary"]) for item in refs),
            ]
        ).lower()
        if "synthetic" in haystack:
            raise ValueError(
                "proposal.data_origin='measured' mislabels synthetic evidence; labeled synthetic scenarios "
                "must keep data_origin='synthetic'"
            )
    if expected_origin is not None and origin != expected_origin:
        if expected_origin == "synthetic":
            raise ValueError(
                f"proposal.data_origin={origin!r} mislabels synthetic evidence; expected 'synthetic'"
            )
        raise ValueError(
            f"proposal.data_origin mismatch: expected {expected_origin!r}, got {origin!r}"
        )
    weakens = proposal["weakens_gate"]
    if weakens is not False:
        raise ValueError(
            f"proposal.weakens_gate must be boolean false, got {weakens!r}"
        )
    if _GATE_WEAKENING_RE.search(proposal["proposed_markdown"]):
        raise ValueError(
            "proposal.proposed_markdown must not weaken verification, review, or merge gates"
        )
    return proposal


def validate_proposal_list(
    proposals: object, *, expected_origin: str | None = None
) -> list[dict]:
    if not isinstance(proposals, list):
        raise ValueError("proposals must be a list")
    seen: set[str] = set()
    for proposal in proposals:
        proposal = validate_proposal(proposal, expected_origin=expected_origin)
        pid = proposal["proposal_id"]
        if pid in seen:
            raise ValueError(f"duplicate proposal_id {pid!r}")
        seen.add(pid)
    return proposals
