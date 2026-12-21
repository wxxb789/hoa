"""Validation and production of ``hoa.proposal.v1`` reflection proposals."""

from __future__ import annotations

import re

_GATE_WEAKENING_RE = re.compile(
    r"(?i)\b(?:skip|disable|bypass|remove|weaken|ignore)\b[^.\n]{0,40}"
    r"\b(?:gate|gates|review|verification|merge|checks?)\b"
)


def comparison_evidence_ref(baseline_id: str, candidate_id: str) -> str:
    return f"mirror-compare:{baseline_id}->{candidate_id}"


def validate_proposal(proposal: object, *, expected_origin: str | None = None) -> dict:
    from ..personal.proposal import validate_proposal_record

    record = validate_proposal_record(proposal)
    origin = record["data_origin"]
    if origin == "measured":
        haystack = " ".join(
            [
                record["rationale"],
                record["proposed_markdown"],
                *(item["summary"] for item in record["evidence_refs"]),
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
