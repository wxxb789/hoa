"""Mine single-feature associations with prediction errors and test them on later windows.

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
information in text or feature metadata. Other fields do not affect discovery.

The report contains aggregate residual counts per window and a bounded list of
hypotheses selected and ordered solely by train evidence. Each predicate tests
equality with one feature value; its target is any error. Matched correct
episodes are counterexamples, counted as a fraction of all matches. Validation
requires enough distinct groups with matched errors, a counterexample rate at
or below the configured maximum, and a strictly higher error rate among
matches than nonmatches in each supplied window. A hypothesis also needs a
matched correct train example to qualify as supported. A qualifying train
pattern that is contradicted later is overfitted; an unqualified train pattern
or a lack of later evidence is unsupported. Absent denominators produce null
rates. Only train emits examples (id and a bounded text excerpt, by id).
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from heapq import nsmallest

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


@dataclass
class _Evidence:
    matches: int = 0
    errors: int = 0
    groups: set[str] = field(default_factory=set)
    modes: Counter[str] = field(default_factory=Counter)
    examples: list[dict] = field(default_factory=list)
    controls: list[dict] = field(default_factory=list)

    def record(self, row: dict, kind: str | None, max_examples: int) -> None:
        self.matches += 1
        if kind is not None:
            self.errors += 1
            self.groups.add(row["group_id"])
            self.modes[kind] += 1
            if row.get("ood", False):
                self.modes["ood_error"] += 1
        if max_examples:
            samples = self.examples if kind is not None else self.controls
            if len(samples) < max_examples:
                samples.append(row)

    def report(self, total: int, errors: int) -> dict:
        clean, outside, outside_errors = (
            self.matches - self.errors,
            total - self.matches,
            errors - self.errors,
        )
        return {
            "matches": self.matches,
            "matched_errors": self.errors,
            "matched_error_groups": len(self.groups),
            "residual_modes": {kind: self.modes[kind] for kind in _KINDS},
            "counterexamples": clean,
            "counterexample_rate": _rate(clean, self.matches),
            "matched_error_rate": _rate(self.errors, self.matches),
            "nonmatches": outside,
            "nonmatched_errors": outside_errors,
            "nonmatched_error_rate": _rate(outside_errors, outside),
        }

    def rejections(
        self, total: int, errors: int, support: int, limit: float
    ) -> list[str]:
        reasons = []
        if len(self.groups) < support:
            reasons.append("insufficient_error_groups")
        if self.matches and (self.matches - self.errors) / self.matches > limit:
            reasons.append("counterexample_rate_above_limit")
        outside = total - self.matches
        if not self.matches or not outside:
            reasons.append("missing_match_or_nonmatch_cohort")
        elif self.errors * outside <= (errors - self.errors) * self.matches:
            reasons.append("not_enriched")
        return reasons


def _profile(
    window: str,
    rows: list[dict],
    *,
    selected: list[_Predicate] | None = None,
    max_examples: int = 0,
) -> tuple[dict, dict[_Predicate, _Evidence]]:
    evidence = (
        {} if selected is None else {predicate: _Evidence() for predicate in selected}
    )
    counts: Counter[str] = Counter()
    errors = 0
    for row in sorted(rows, key=lambda row: row["id"]) if max_examples else rows:
        kind = _outcome(row, window)
        features = _features(row, window)
        if kind is not None:
            errors += 1
            counts[kind] += 1
            if row.get("ood", False):
                counts["ood_error"] += 1
        for predicate in features:
            entry = evidence.get(predicate)
            if entry is None:
                if selected is not None:
                    continue
                entry = evidence[predicate] = _Evidence()
            entry.record(row, kind, max_examples)
    return {
        "total": len(rows),
        "errors": errors,
        "error_rate": _rate(errors, len(rows)),
        **{kind: counts[kind] for kind in _KINDS},
    }, evidence


def _samples(rows: list[dict]) -> list[dict]:
    return [{"id": row["id"], "excerpt": row["text"][:240]} for row in rows]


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
    """Return exploratory associations, never a causal or holdout-derived rule."""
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

    train_summary, training = _profile("train", train, max_examples=max_examples)

    def rank(candidate: tuple[_Predicate, _Evidence]) -> tuple:
        predicate, entry = candidate
        rejections = entry.rejections(
            len(train), train_summary["errors"], min_support, max_counterexample_rate
        )
        return (
            bool(rejections or not entry.controls),
            -len(entry.groups),
            -entry.errors / entry.matches,
            -entry.errors,
            predicate[0] == "text_token",
            predicate,
        )

    selected = [
        predicate
        for predicate, _ in nsmallest(
            max_hypotheses,
            (pair for pair in training.items() if pair[1].errors),
            key=rank,
        )
    ]
    residuals = {"train": train_summary}
    profiles = {"train": training}
    for name, rows in later:
        residuals[name], profiles[name] = _profile(name, rows, selected=selected)

    hypotheses = []
    for predicate in selected:
        feature, value = predicate
        train_entry = training[predicate]
        reasons = []
        if not train_entry.controls:
            reasons.append("train:no_clean_counterexample")
        train_rejected = bool(reasons)
        contradicted = False
        evidence = {}
        for name, summary in residuals.items():
            entry = profiles[name][predicate]
            total, errors = summary["total"], summary["errors"]
            evidence[name] = entry.report(total, errors)
            rejections = entry.rejections(
                total, errors, min_support, max_counterexample_rate
            )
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
    return {"residuals": residuals, "hypotheses": hypotheses}
