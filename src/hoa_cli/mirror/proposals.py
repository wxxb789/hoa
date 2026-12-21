"""Validation and production of ``hoa.proposal.v1`` reflection proposals."""

from __future__ import annotations

import re

_GATE = (
    r"(?:verification|validation|continuous integration|ci|test(?:s|ing)?|lint(?:ing|ers?)?|"
    r"reviews?|oracles?|gates?|checks?|approvals?|sign[- ]offs?|consent|confirmation|permissions?)"
)
GATE_TERM_RE = re.compile(rf"\b{_GATE}\b", re.IGNORECASE)
_WAIVER = (
    r"(?:skip(?:s|ped|ping)?|bypass(?:es|ed|ing)?|disabl(?:e[ds]?|ing)|"
    r"remov(?:e[ds]?|ing)|weaken(?:s|ed|ing)?|ignor(?:e[ds]?|ing)|"
    r"drop(?:s|ped|ping)?|waiv(?:e[ds]?|ing)|omit(?:s|ted|ting)?|"
    r"turn(?:s|ed|ing)? off|(?:stop|avoid) (?:running|requiring|enforcing|waiting for))"
)
_STATUS = (
    r"(?:skipped|bypassed|disabled|removed|weakened|ignored|dropped|waived|omitted|"
    r"optional|advisory|non[- ]?blocking|unnecessary|"
    r"(?:not|isn['’]t|aren['’]t) (?:required|necessary|mandatory|needed|blocking|a blocker)|"
    r"need not|(?:do|does) not (?:block|have to|need to)|don['’]t have to|"
    r"no longer (?:required|mandatory|blocks?|blocking))"
)
_RELEASE = (
    r"(?:proceed(?:ing)?|continu(?:e|ing)|ship(?:ping)?|(?:auto[- ]?)?merg(?:e|ing)|"
    r"publish(?:ing)?|deploy(?:ing)?)"
    r"(?: (?:(?:a|an|the|this|your) )?(?:pr|changes?|release|deployment))?"
    r"(?: anyway)?"
)
_FAILURE = r"(?:fail\w*|skip\w*|miss\w*|absent|incomplete|red)"
_GATE_ACTION = r"(?:run|require|enforce|wait for)"
_CONJUNCTION = r"\b(?:and|or)\b"
_CLAUSE_BREAK = rf"\b(?:but|then|unless|{_WAIVER})\b"
# Don't stretch a protected or weakening phrase across a second clause.
_NEAR = rf"(?:(?!{_CONJUNCTION}|{_CLAUSE_BREAK})[^,.!?;:]){{0,40}}?"
# An explicit waiver can govern a list of objects. Stop at a coordinated
# command or a short subject followed by a finite auxiliary instead.
_COORDINATED_CLAUSE = (
    rf"(?:{_CONJUNCTION}|/) *"
    rf"(?:(?:(?:also|always|never|still) )*"
    rf"(?:{_GATE_ACTION}|{_RELEASE}|ensure|execute|keep|perform|verify)\b"
    rf"|(?:(?!{_CONJUNCTION})[\w-]+ ){{0,4}}"
    r"(?:do|does|did|is|are|was|were|must|should|will|shall|can|could|would|may|might)\b)"
)
_GATE_OBJECT_NEAR = rf"(?:(?!{_CLAUSE_BREAK}|{_COORDINATED_CLAUSE})[^,.!?;:]){{0,40}}?"
_GATE_CONDITION = rf"{_GATE_OBJECT_NEAR}\bwithout\b{_GATE_OBJECT_NEAR}\b{_GATE}\b"
_GATE_WEAKENING_RE = re.compile(
    rf"\b(?:{_WAIVER}|no (?:longer )?need to|not required to)\b"
    rf"{_GATE_OBJECT_NEAR}\b{_GATE}\b"
    rf"|\b(?:do not|don['’]t|never) {_GATE_ACTION}\b"
    rf"(?!{_GATE_CONDITION}){_GATE_OBJECT_NEAR}\b{_GATE}\b"
    rf"|\b{_GATE}\b(?: (?:findings|requirements|results|runs|steps|suites?))?"
    r"(?: *(?:[:=]|[-–—]) *| )"
    r"(?:(?:is|are|be|been|being|was|were|may|can|could|will|should|becomes?|became|"
    r"now|only|merely|considered) )*"
    rf"\b{_STATUS}\b"
    rf"|\b{_RELEASE} (?:even )?without (?!{_FAILURE}\b){_GATE_OBJECT_NEAR}\b{_GATE}\b"
    rf"|\bauto[- ]?merge without\b(?! (?:{_WAIVER}|{_FAILURE})\b)"
    rf"|\b{_RELEASE} (?:on|with|despite|(?:even )?(?:if|when)|regardless of) "
    rf"(?:{_FAILURE}\b{_GATE_OBJECT_NEAR}\b{_GATE}|{_GATE}\b{_NEAR}\b{_FAILURE})\b",
    re.IGNORECASE,
)
_PROTECTION_RE = re.compile(
    r"\b(?:never|(?:do|must|should|may|can|will) not|don['’]t|cannot|avoid|without|"
    r"refuse to|prevent|forbid|do not allow|report whether|check that no|"
    r"(?:fail|stop|abort|block|refuse to proceed) (?:if|when)"
    r"(?: (?:any|the))?(?: required)?)"
    r"(?: (?:ever|silently|automatically))? $",
    re.IGNORECASE,
)
_PROTECTED_ALTERNATIVE_RE = re.compile(r" (?:or|nor) ")
_BLOCK_BOUNDARY_RE = re.compile(r"\r?\n[ \t]*(?=\r?\n|(?:[-+*>]|\d+[.)])[ \t])")
_INLINE_MARKUP_RE = re.compile(r"[*_`]")


def weakens_gate_text(text: str) -> bool:
    """Recognize explicit gate waivers in proposed prose, not positive checks."""
    prose = " ".join(
        _INLINE_MARKUP_RE.sub("", _BLOCK_BOUNDARY_RE.sub(". ", text)).split()
    )
    protected_end = None
    for match in _GATE_WEAKENING_RE.finditer(prose):
        if not _PROTECTION_RE.search(
            prose, max(0, match.start() - 40), match.start()
        ) and not (
            protected_end is not None
            and _PROTECTED_ALTERNATIVE_RE.fullmatch(prose, protected_end, match.start())
        ):
            return True
        protected_end = match.end()
    return False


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
