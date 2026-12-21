"""Mine single-feature associations with errors and OOD on temporal windows.

Each episode is an object with a unique id, group_id, timestamp, text, expected
label, and predicted label. The shared temporal validator enforces the window
contract. Labels are bool or non-blank str, with matching types on each row;
an explicit null prediction is an abstention. Wrong bools are false positives
or false negatives; wrong strings are label confusions. An OOD error is also
counted in its base error kind, and correct OOD predictions are not errors.

Features are derived only from pre-prediction text and metadata: the first 32
distinct casefolded word tokens of length 3–64; file extensions from files;
exact non-blank surface and error_taxonomy; missing_oracle (bool); retry_count
(non-negative int, bucketed 0/1/2+); and sum of diff_additions and diff_deletions
(non-negative ints, both required for the 0/1–20/21–100/101+ bucket). Optional
fields may be omitted, not null. The caller must not include post-prediction
information in text or feature metadata. The OOD flag is not a feature.

The report contains aggregate residual counts per window, `hypotheses` for any
prediction error, and `ood_hypotheses` for `ood is True` independently of
prediction correctness. Each list is capped by `max_hypotheses` and selected
and ordered solely by train evidence. Each predicate tests equality with one
feature value. Counterexamples are matched correct episodes for error
hypotheses and matched non-OOD episodes for OOD hypotheses.

Validation requires enough distinct groups with matched positives, a
counterexample rate at or below the configured maximum, and a strictly higher
positive rate among matches than nonmatches in each supplied window. A
hypothesis also needs a matched train counterexample to qualify as supported.
A qualifying train pattern that is contradicted later is overfitted; an
unqualified train pattern or a lack of later evidence is unsupported. Absent
denominators produce null rates. Only train emits examples (id and a bounded
text excerpt, by id), up to `max_examples` each for positives and controls.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from heapq import nsmallest
from typing import Literal

from .temporal import validate_windows

_WORDS = re.compile(r"[^\W\d_][\w-]*")
_KINDS = (
    "false_positive",
    "false_negative",
    "label_confusion",
    "abstention",
    "ood_error",
)
_CONTRADICTIONS = {"counterexample_rate_above_limit", "not_enriched"}

type _Predicate = tuple[str, str | bool]
type _Target = Literal["error", "ood"]


def _label(value: object) -> bool:
    return type(value) is bool or (isinstance(value, str) and bool(value.strip()))


def _outcome(row: dict, window: str) -> str | None:
    expected, predicted = row.get("expected"), row.get("predicted")
    if not _label(expected):
        raise ValueError(f"{window}: expected must be a bool or non-blank str")
    if "predicted" not in row or (
        predicted is not None
        and (not _label(predicted) or type(predicted) is not type(expected))
    ):
        raise ValueError(
            f"{window}: predicted must match the expected label type or be null"
        )
    if predicted is None:
        return "abstention"
    if predicted == expected:
        return None
    if type(expected) is bool:
        return "false_positive" if predicted else "false_negative"
    return "label_confusion"


def _features(row: dict, window: str) -> set[_Predicate]:
    text = row.get("text")
    if not isinstance(text, str):
        raise ValueError(f"{window}: text must be a str")
    tokens = set()
    for match in _WORDS.finditer(text):
        if 3 <= match.end() - match.start() <= 64:
            tokens.add(("text_token", match[0].casefold()))
            if len(tokens) == 32:
                break

    features: set[_Predicate] = tokens
    for name in ("surface", "error_taxonomy"):
        if name in row:
            value = row[name]
            if not isinstance(value, str):
                raise ValueError(f"{window}: {name} must be a str")
            if value.strip():
                features.add((name, value))
    for name in ("ood", "missing_oracle"):
        if name in row and type(row[name]) is not bool:
            raise ValueError(f"{window}: {name} must be a bool")
    if "missing_oracle" in row:
        features.add(("missing_oracle", row["missing_oracle"]))

    for name in ("diff_additions", "diff_deletions", "retry_count"):
        if name in row and (type(row[name]) is not int or row[name] < 0):
            raise ValueError(f"{window}: {name} must be a non-negative int")
    if "retry_count" in row:
        retries = row["retry_count"]
        features.add(("retry_count_bucket", str(retries) if retries < 2 else "2+"))
    if "diff_additions" in row and "diff_deletions" in row:
        size = row["diff_additions"] + row["diff_deletions"]
        bucket = (
            "0"
            if size == 0
            else "1-20"
            if size <= 20
            else "21-100"
            if size <= 100
            else "101+"
        )
        features.add(("diff_size_bucket", bucket))

    if "files" in row:
        files = row["files"]
        if not isinstance(files, list):
            raise ValueError(f"{window}: files must be a list of non-blank paths")
        for path in files:
            if not isinstance(path, str) or not path.strip():
                raise ValueError(f"{window}: files must be a list of non-blank paths")
            basename = path[max(path.rfind("/"), path.rfind("\\")) + 1 :]
            stem, _, suffix = basename.rpartition(".")
            if stem and suffix:
                features.add(("file_extension", f".{suffix.casefold()}"))
    return features


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _count_modes(modes: Counter[str], kind: str, ood: bool) -> None:
    modes[kind] += 1
    if ood:
        modes["ood_error"] += 1


@dataclass
class _Evidence:
    matches: int = 0
    positives: int = 0
    groups: set[str] = field(default_factory=set)
    modes: Counter[str] | None = None
    examples: list[dict] = field(default_factory=list)
    controls: list[dict] = field(default_factory=list)

    def record(self, row: dict, positive: bool, max_examples: int) -> None:
        self.matches += 1
        if positive:
            self.positives += 1
            self.groups.add(row["group_id"])
        if max_examples:
            samples = self.examples if positive else self.controls
            if len(samples) < max_examples:
                samples.append(row)

    def report(self, total: int, positives: int, target: _Target) -> dict:
        clean, outside, outside_positives = (
            self.matches - self.positives,
            total - self.matches,
            positives - self.positives,
        )
        count_name = "errors" if target == "error" else "ood"
        return {
            "matches": self.matches,
            f"matched_{count_name}": self.positives,
            f"matched_{target}_groups": len(self.groups),
            **(
                {"residual_modes": {kind: self.modes[kind] for kind in _KINDS}}
                if self.modes is not None
                else {}
            ),
            "counterexamples": clean,
            "counterexample_rate": _rate(clean, self.matches),
            f"matched_{target}_rate": _rate(self.positives, self.matches),
            "nonmatches": outside,
            f"nonmatched_{count_name}": outside_positives,
            f"nonmatched_{target}_rate": _rate(outside_positives, outside),
        }

    def rejections(
        self, total: int, positives: int, target: _Target, support: int, limit: float
    ) -> list[str]:
        reasons = []
        if len(self.groups) < support:
            reasons.append(f"insufficient_{target}_groups")
        if self.matches and (self.matches - self.positives) / self.matches > limit:
            reasons.append("counterexample_rate_above_limit")
        outside = total - self.matches
        if not self.matches or not outside:
            reasons.append("missing_match_or_nonmatch_cohort")
        elif self.positives * outside <= (positives - self.positives) * self.matches:
            reasons.append("not_enriched")
        return reasons


@dataclass
class _TargetProfile:
    positives: int = 0
    evidence: dict[_Predicate, _Evidence] = field(default_factory=dict)


@dataclass
class _WindowProfile:
    residuals: dict
    targets: dict[_Target, _TargetProfile]


def _profile(
    window: str,
    rows: list[dict],
    *,
    selected: dict[_Target, list[_Predicate]] | None = None,
    max_examples: int = 0,
) -> _WindowProfile:
    targets: dict[_Target, _TargetProfile] = {"error": _TargetProfile()}
    track_ood = (
        any(row.get("ood") is True for row in rows)
        if selected is None
        else bool(selected["ood"])
    )
    if track_ood:
        targets["ood"] = _TargetProfile()
    if selected is not None:
        for target, profile in targets.items():
            profile.evidence = {
                predicate: _Evidence(modes=Counter() if target == "error" else None)
                for predicate in selected[target]
            }

    counts: Counter[str] = Counter()
    for row in sorted(rows, key=lambda row: row["id"]) if max_examples else rows:
        kind = _outcome(row, window)
        features = _features(row, window)
        ood = row.get("ood") is True
        if kind is not None:
            _count_modes(counts, kind, ood)
        for target, profile in targets.items():
            residual = target == "error"
            positive = kind is not None if residual else ood
            profile.positives += positive
            evidence = profile.evidence
            for predicate in features:
                entry = evidence.get(predicate)
                if entry is None:
                    if selected is not None:
                        continue
                    entry = evidence[predicate] = _Evidence(
                        modes=Counter() if residual else None
                    )
                entry.record(row, positive, max_examples)
                if kind is not None and entry.modes is not None:
                    _count_modes(entry.modes, kind, ood)

    errors = targets["error"].positives
    return _WindowProfile(
        residuals={
            "total": len(rows),
            "errors": errors,
            "error_rate": _rate(errors, len(rows)),
            **{kind: counts[kind] for kind in _KINDS},
        },
        targets=targets,
    )


def _samples(rows: list[dict]) -> list[dict]:
    return [{"id": row["id"], "excerpt": row["text"][:240]} for row in rows]


def _select(
    train: _WindowProfile, target: _Target, cap: int, support: int, limit: float
) -> list[_Predicate]:
    profile = train.targets.get(target)
    if profile is None:
        return []
    total, positives = train.residuals["total"], profile.positives

    def rank(candidate: tuple[_Predicate, _Evidence]) -> tuple:
        predicate, entry = candidate
        rejections = entry.rejections(total, positives, target, support, limit)
        return (
            bool(rejections or not entry.controls),
            -len(entry.groups),
            -entry.positives / entry.matches,
            -entry.positives,
            predicate[0] == "text_token",
            predicate,
        )

    return [
        predicate
        for predicate, _ in nsmallest(
            cap,
            (pair for pair in profile.evidence.items() if pair[1].positives),
            key=rank,
        )
    ]


def _hypotheses(
    profiles: dict[str, _WindowProfile],
    selected: list[_Predicate],
    target: _Target,
    support: int,
    limit: float,
) -> list[dict]:
    if not selected:
        return []
    training = profiles["train"].targets[target].evidence
    hypotheses = []
    for predicate in selected:
        feature, value = predicate
        train_entry = training[predicate]
        reasons = []
        if not train_entry.controls:
            reasons.append(
                "train:no_clean_counterexample"
                if target == "error"
                else "train:no_non_ood_counterexample"
            )
        train_rejected = bool(reasons)
        contradicted = False
        evidence = {}
        for name, window in profiles.items():
            profile = window.targets[target]
            entry = profile.evidence[predicate]
            total, positives = window.residuals["total"], profile.positives
            evidence[name] = entry.report(total, positives, target)
            rejections = entry.rejections(total, positives, target, support, limit)
            reasons.extend(f"{name}:{reason}" for reason in rejections)
            if name == "train":
                train_rejected |= bool(rejections)
            else:
                contradicted |= any(reason in _CONTRADICTIONS for reason in rejections)
        if not reasons:
            status = "supported"
        elif not train_rejected and contradicted:
            status = "overfitted"
        else:
            status = "unsupported"
        hypotheses.append(
            {
                "predicate": {"feature": feature, "value": value},
                "status": status,
                "why": reasons or ["all_windows_pass"],
                "examples": _samples(train_entry.examples),
                "counterexamples": _samples(train_entry.controls),
                "windows": evidence,
            }
        )
    return hypotheses


def discover(
    train: list[dict],
    holdout: list[dict],
    *,
    dev: list[dict] | None = None,
    max_hypotheses: int = 12,
    max_examples: int = 3,
    min_support: int = 2,
    max_counterexample_rate: float = 0.4,
) -> dict:
    """Report train-selected error and OOD associations validated on later rows."""
    for name, value in (
        ("max_hypotheses", max_hypotheses),
        ("max_examples", max_examples),
        ("min_support", min_support),
    ):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive int")
    if (
        type(max_counterexample_rate) not in (int, float)
        or not 0 <= max_counterexample_rate <= 1
    ):
        raise ValueError("max_counterexample_rate must be between 0 and 1 inclusive")

    later = (
        [("holdout", holdout)] if dev is None else [("dev", dev), ("holdout", holdout)]
    )
    windows = [("train", train), *later]
    for name, rows in windows:
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"{name}: expected a list of objects")
    validate_windows(*windows)

    training = _profile("train", train, max_examples=max_examples)
    targets: tuple[_Target, ...] = ("error", "ood")
    selected = {
        target: _select(
            training, target, max_hypotheses, min_support, max_counterexample_rate
        )
        for target in targets
    }
    profiles = {"train": training}
    for name, rows in later:
        profiles[name] = _profile(name, rows, selected=selected)
    return {
        "residuals": {name: profile.residuals for name, profile in profiles.items()},
        "hypotheses": _hypotheses(
            profiles, selected["error"], "error", min_support, max_counterexample_rate
        ),
        "ood_hypotheses": _hypotheses(
            profiles, selected["ood"], "ood", min_support, max_counterexample_rate
        ),
    }
