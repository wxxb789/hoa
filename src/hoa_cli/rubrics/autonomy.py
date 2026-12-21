"""Recommend autonomy levels offline from independently verified outcomes.

Each JSONL object has a globally unique nonblank string ``id`` and nonblank string
``risk_class``, ``scope``, and ``workflow``. The latter three form the group key
and must not have surrounding whitespace.
Only ``data_origin: "measured"`` rows can contribute. Evidence requires a nonblank
``evidence_ref``, ``verified: true``, ``comparable: true``, ``confounded: false``,
and explicit booleans ``accepted``, ``regression``, and ``reviewed``. A reviewed
row must report boolean ``review_yield`` (whether review changed the outcome); an
unreviewed row may omit it or report false. Missing/null evidence fields are
gaps; invalid field types are errors. Explicitly synthetic rows are excluded
without treating them as gaps in measured evidence. Other row keys are ignored.

Caps must be an object with ``max_autonomy_level``, ``min_verified_sample_size``
(positive integer), ``max_regression_rate`` (number in [0, 1]), and
``hard_gate_protected_scopes`` (list of nonblank strings). Optional keys are
``current_level`` (default advisory_only) and ``max_review_yield_rate`` (number in
[0, 1], default zero). Unknown keys are errors. In ascending order, the levels are
advisory_only, assisted_with_review, bounded_auto_with_checks. A protected scope
and its literal slash-delimited descendants are capped at assisted_with_review.
Scope segments must not be blank, padded, or dot segments.

Evidence references (stripped of surrounding whitespace) count once per group;
conflicting reuse is a gap and retains any adverse observation. The positive
sample is accepted, non-regressing evidence. The regression rate divides observed
regressions by positive samples plus regressions. The review yield rate divides
observed yields by positive reviewed samples plus yields outside that sample.
Thus rejected or failed rows cannot dilute either rate or pad positive samples.
Empty rate denominators produce null. Comparisons use unrounded ratios against
the decimal representation of each cap. Missing, ineligible measured, or
conflicting evidence and too few positive samples block increases. A breached
regression cap recommends advisory_only; high review yield keeps review mandatory.
Bounded auto also requires the minimum
positive sample among reviewed outcomes. Recommendations never weaken gates.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from typing import NamedTuple

_LEVELS = ("advisory_only", "assisted_with_review", "bounded_auto_with_checks")
_REQUIRED_CAPS = {
    "max_autonomy_level",
    "min_verified_sample_size",
    "max_regression_rate",
    "hard_gate_protected_scopes",
}
_OPTIONAL_CAPS = {"current_level", "max_review_yield_rate"}
_BOOL_FIELDS = (
    "verified",
    "comparable",
    "confounded",
    "accepted",
    "regression",
    "reviewed",
    "review_yield",
)


class _Caps(NamedTuple):
    maximum: int
    current: int
    minimum: int
    regression: Fraction
    review_yield: Fraction
    protected: list[str]


class _Evidence(NamedTuple):
    accepted: bool
    regression: bool
    reviewed: bool
    yielded: bool


@dataclass
class _Group:
    total: int = 0
    incomplete: bool = False
    evidence: dict[str, _Evidence] = field(default_factory=dict)
    exclusions: Counter[str] = field(default_factory=Counter)


def _nonblank(value: object, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location} must be a nonblank string")
    return value


def _group_label(value: object, location: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(
            f"{location} must be a nonblank string without surrounding whitespace"
        )
    return value


def _level(value: object, key: str) -> int:
    if not isinstance(value, str) or value not in _LEVELS:
        raise ValueError(f"caps.{key} must be one of {', '.join(_LEVELS)}")
    return _LEVELS.index(value)


def _scope(value: object, location: str) -> str:
    scope = _group_label(value, location)
    if "\\" in scope or any(
        not part or part != part.strip() or part in {".", ".."}
        for part in scope.split("/")
    ):
        raise ValueError(
            f"{location} must use nonblank, unpadded '/'-delimited scope segments"
        )
    return scope


def _rate_cap(value: object, key: str) -> Fraction:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= 1
    ):
        raise ValueError(f"caps.{key} must be a number in [0, 1]")
    return Fraction(str(value))


def _parse_caps(caps: object) -> _Caps:
    if not isinstance(caps, dict):
        raise ValueError("caps must be an object")
    if missing := _REQUIRED_CAPS - caps.keys():
        raise ValueError(f"missing autonomy caps: {', '.join(sorted(missing))}")
    if unexpected := caps.keys() - (_REQUIRED_CAPS | _OPTIONAL_CAPS):
        raise ValueError(
            f"unknown autonomy caps: {', '.join(sorted(map(repr, unexpected)))}"
        )
    minimum = caps["min_verified_sample_size"]
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum <= 0:
        raise ValueError("caps.min_verified_sample_size must be a positive integer")
    protected = caps["hard_gate_protected_scopes"]
    if not isinstance(protected, list):
        raise ValueError(
            "caps.hard_gate_protected_scopes must be a list of nonblank strings"
        )
    for index, scope in enumerate(protected):
        _scope(scope, f"caps.hard_gate_protected_scopes[{index}]")
    return _Caps(
        _level(caps["max_autonomy_level"], "max_autonomy_level"),
        _level(caps.get("current_level", _LEVELS[0]), "current_level"),
        minimum,
        _rate_cap(caps["max_regression_rate"], "max_regression_rate"),
        _rate_cap(caps.get("max_review_yield_rate", 0), "max_review_yield_rate"),
        protected,
    )


def _evidence_gap(row: dict, location: str) -> str | None:
    for key in _BOOL_FIELDS:
        value = row.get(key)
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"{location}.{key} must be a boolean")
    origin = row.get("data_origin")
    if origin is not None and origin not in ("measured", "synthetic"):
        raise ValueError(f"{location}.data_origin must be 'measured' or 'synthetic'")
    ref = row.get("evidence_ref")
    if ref is not None:
        _nonblank(ref, f"{location}.evidence_ref")
    if row.get("reviewed") is False and row.get("review_yield") is True:
        raise ValueError(
            f"{location}.review_yield cannot be true on an unreviewed outcome"
        )
    if origin == "synthetic":
        return "synthetic"
    if row.get("confounded") is True:
        return "confounded"
    if row.get("comparable") is False:
        return "not_comparable"
    if row.get("verified") is False:
        return "unverified"
    fields = (*_BOOL_FIELDS[:-1], "data_origin", "evidence_ref")
    if any(row.get(key) is None for key in fields) or (
        row["reviewed"] and row.get("review_yield") is None
    ):
        return "missing_evidence"
    return None


def _record(group: _Group, row: dict, location: str) -> None:
    group.total += 1
    if reason := _evidence_gap(row, location):
        group.exclusions[reason] += 1
        group.incomplete |= reason != "synthetic"
        return

    reference = row["evidence_ref"].strip()
    sample = _Evidence(
        row["accepted"],
        row["regression"],
        row["reviewed"],
        row.get("review_yield") is True,
    )
    previous = group.evidence.get(reference)
    if previous is None:
        group.evidence[reference] = sample
    else:
        group.exclusions["duplicate_evidence"] += 1
        if previous != sample:
            group.incomplete = True
            group.evidence[reference] = _Evidence(
                previous.accepted and sample.accepted,
                previous.regression or sample.regression,
                previous.reviewed and sample.reviewed,
                previous.yielded or sample.yielded,
            )


def _group_recommendation(
    key: tuple[str, str, str], group: _Group, caps: _Caps
) -> dict:
    verified = reviewed = rejected = regressions = yields = review_denominator = 0
    for evidence in group.evidence.values():
        positive = evidence.accepted and not evidence.regression
        positive_reviewed = positive and evidence.reviewed
        verified += positive
        reviewed += positive_reviewed
        rejected += not evidence.accepted
        regressions += evidence.regression
        yields += evidence.yielded
        review_denominator += positive_reviewed or evidence.yielded
    regression_denominator = verified + regressions
    regression_rate = (
        Fraction(regressions, regression_denominator)
        if regression_denominator
        else None
    )
    review_rate = Fraction(yields, review_denominator) if review_denominator else None
    regression_exceeded = (
        regression_rate is not None and regression_rate > caps.regression
    )
    review_exceeded = review_rate is not None and review_rate > caps.review_yield

    risk_class, scope, workflow = key
    level = caps.maximum
    if any(
        scope == protected or scope.startswith(f"{protected}/")
        for protected in caps.protected
    ):
        level = min(level, 1)
    if reviewed < caps.minimum or review_exceeded:
        level = min(level, 1)
    if group.incomplete or verified < caps.minimum:
        status = "insufficient_evidence"
        level = min(level, caps.current, 1)
    elif regression_exceeded or review_exceeded:
        status = "threshold_exceeded"
    else:
        status = "recommended"
    if regression_exceeded:
        level = 0

    return {
        "risk_class": risk_class,
        "scope": scope,
        "workflow": workflow,
        "status": status,
        "level": _LEVELS[level],
        "weakens_gate": False,
        "counts": {
            "outcomes": group.total,
            "eligible_evidence": len(group.evidence),
            "verified_samples": verified,
            "reviewed_verified_samples": reviewed,
            "rejected": rejected,
            "regressions": regressions,
            "regression_denominator": regression_denominator,
            "review_yields": yields,
            "review_yield_denominator": review_denominator,
        },
        "rates": {
            "regression": float(regression_rate)
            if regression_rate is not None
            else None,
            "review_yield": float(review_rate) if review_rate is not None else None,
        },
        "exclusions": dict(sorted(group.exclusions.items())),
    }


def recommend_autonomy(outcomes: list[dict], caps: object) -> dict:
    """Return group recommendations sorted by risk class, scope, and workflow."""
    limits = _parse_caps(caps)
    if not isinstance(outcomes, list):
        raise ValueError("outcomes must be a list of objects")
    seen: set[str] = set()
    groups: dict[tuple[str, str, str], _Group] = {}
    for index, row in enumerate(outcomes, start=1):
        location = f"outcomes row {index}"
        if not isinstance(row, dict):
            raise ValueError(f"{location} must be an object")
        identity = _nonblank(row.get("id"), f"{location}.id")
        if identity in seen:
            raise ValueError(f"{location} has duplicate id {identity!r}")
        seen.add(identity)
        group_key = (
            _group_label(row.get("risk_class"), f"{location}.risk_class"),
            _scope(row.get("scope"), f"{location}.scope"),
            _group_label(row.get("workflow"), f"{location}.workflow"),
        )
        group = groups.get(group_key)
        if group is None:
            group = groups[group_key] = _Group()
        _record(group, row, location)
    if not groups:
        return {"status": "insufficient_evidence", "recommendations": []}
    return {
        "recommendations": [
            _group_recommendation(key, groups[key], limits) for key in sorted(groups)
        ]
    }
