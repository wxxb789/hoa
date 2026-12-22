"""Compare advisory cascade and shadow scoring."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import math
from time import perf_counter

from .outcome_export import export_outcomes as export_outcomes
from .packs import (
    assess_prediction,
    enforce_privacy,
    evaluate_pack,
    validate_records,
)
from .responses import ModelRefusal
from .routing import escalation_reason, route_prediction


_TIERS = ("tier1", "tier2")
_PRICE_FIELDS = (
    "input_usd_per_million",
    "output_usd_per_million",
    "cached_input_usd_per_million",
    "cache_write_usd_per_million",
)
_USAGE_FIELDS = ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens")
_ROUTES = {True: "auto_admit", False: "auto_reject", None: "abstain"}
_INVALID_REASONS = {"invalid_prediction", "missing_probabilities"}


def _sampling_digest(*parts: int | str) -> str:
    material = json.dumps(
        parts,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return hashlib.sha256(material).hexdigest()


def _nonnegative(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


def _validate_prices(prices: dict | None) -> dict:
    if prices is None:
        return {}
    if not isinstance(prices, dict) or prices.keys() - set(_TIERS):
        raise ValueError("prices must be keyed by tier1 and/or tier2")
    for tier, table in prices.items():
        if (
            not isinstance(table, dict)
            or table.keys() - set(_PRICE_FIELDS)
            or not all(_nonnegative(rate) for rate in table.values())
        ):
            raise ValueError(f"{tier} prices must be nonnegative USD-per-million rates")
    return prices


def _usage(prediction: dict) -> dict | None:
    raw = prediction.get("usage")
    if not isinstance(raw, dict):
        return None
    counts = {key: raw[key] for key in _USAGE_FIELDS if key in raw}
    if (
        not {"input_tokens", "output_tokens"} <= counts.keys()
        or any(type(n) is not int or n < 0 for n in counts.values())
        or counts.get("cached_tokens", 0) + counts.get("cache_write_tokens", 0)
        > counts["input_tokens"]
    ):
        return None
    return counts


def _cost(usage: dict | None, prices: dict) -> float | None:
    if usage is None or not set(_PRICE_FIELDS[:2]) <= prices.keys():
        return None
    cached = usage.get("cached_tokens", 0)
    written = usage.get("cache_write_tokens", 0)
    amounts = (
        usage["input_tokens"] - cached - written,
        usage["output_tokens"],
        cached,
        written,
    )
    if any(
        n and key not in prices for key, n in zip(_PRICE_FIELDS, amounts, strict=True)
    ):
        return None
    return math.fsum(
        n * (prices.get(key, 0) / 1_000_000)
        for key, n in zip(_PRICE_FIELDS, amounts, strict=True)
    )


@dataclass(frozen=True)
class _Scored:
    assessment: dict
    elapsed_ms: float | None
    usage: dict | None
    usd: float | None
    source: str
    rare: bool

    def report(self) -> dict:
        return {
            **self.assessment,
            "elapsed_ms": self.elapsed_ms,
            "usage": self.usage,
            "usd": self.usd,
            "source": self.source,
        }


def _score(
    pack: dict,
    record: dict,
    name: str,
    scorer: Callable[[dict], dict] | None,
    prices: dict,
    *,
    use_input_ood: bool = True,
) -> _Scored:
    start = perf_counter() if scorer is not None else None
    failure = None
    try:
        prediction = record.get(name) if scorer is None else scorer(record)
    except ModelRefusal:
        prediction, failure = None, "refusal"
    except (OSError, RuntimeError, ValueError):
        prediction, failure = None, "scoring_error"
    source = (
        "live"
        if scorer is not None
        else "replay"
        if prediction is not None
        else "unobserved"
    )
    if not isinstance(prediction, dict):
        prediction = {}
        reason = (
            "missing_prediction" if source == "unobserved" else "invalid_prediction"
        )
        assessment = {
            "label": None,
            "confidence": None,
            "margin": None,
            "answers": {},
            "suggestion": None,
            "reason": failure or reason,
        }
    else:
        assessment = assess_prediction(
            pack, record, prediction, use_input_ood=use_input_ood
        )
    elapsed = prediction.get("elapsed_ms")
    if not _nonnegative(elapsed):
        elapsed = (perf_counter() - start) * 1000 if start is not None else None
    usage = _usage(prediction)
    return _Scored(
        assessment,
        elapsed,
        usage,
        _cost(usage, prices),
        source,
        record.get("rare_class") is True or prediction.get("rare_class") is True,
    )


def _sample(
    records: list[dict], first: dict[str, _Scored], rate: float, seed: int
) -> tuple[set[str], dict]:
    groups = defaultdict(list)
    for row in records:
        if row.get("ood") is True:
            continue
        item = first[row["id"]]
        if (
            item.assessment["label"] is False
            and escalation_reason(item.assessment, rare=item.rare) is None
        ):
            groups[row.get("stratum", "default")].append(row["id"])
    total = sum(map(len, groups.values()))
    count = math.ceil(Fraction(str(rate)) * total)
    selected = set()
    strata = {}
    if total:
        # A seeded systematic rounding gives each stratum its proportional quota in expectation,
        # and the exact batch quota, even when there are more strata than audit slots.
        shift = int(_sampling_digest("quota", seed), 16) % total
        end = 0
        for stratum, ids in sorted(groups.items()):
            begin = end
            end += len(ids)
            quota = (end * count + shift) // total - (begin * count + shift) // total
            ranked = sorted(
                ids,
                key=lambda identifier: (
                    _sampling_digest("sample", seed, stratum, identifier),
                    identifier,
                ),
            )
            selected.update(ranked[:quota])
            strata[stratum] = {
                "eligible": len(ids),
                "selected": quota,
                "decisive_count": 0,
                "contradiction_count": 0,
            }
    return selected, {
        "seed": seed,
        "rate": rate,
        "eligible_count": total,
        "strata": strata,
        "selected_ids": sorted(selected),
    }


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _metrics(expected: list, labels: list) -> dict:
    matched = [
        (actual, predicted)
        for actual, predicted in zip(expected, labels, strict=True)
        if type(actual) is bool
    ]
    true_positives = sum(
        actual is True and predicted is True for actual, predicted in matched
    )
    predicted_positives = sum(predicted is True for _, predicted in matched)
    actual_positives = sum(actual is True for actual, _ in matched)
    return {
        "labeled_count": len(matched),
        "abstained_count": sum(predicted is None for _, predicted in matched),
        "true_positives": true_positives,
        "false_positives": predicted_positives - true_positives,
        "missed_positives": actual_positives - true_positives,
        "precision_denominator": predicted_positives,
        "recall_denominator": actual_positives,
        "precision": _ratio(true_positives, predicted_positives),
        "recall": _ratio(true_positives, actual_positives),
    }


def _delta(left: float | None, right: float | None) -> float | None:
    return left - right if left is not None and right is not None else None


def _cost_totals(planned: Sequence[tuple[str, _Scored | None]]) -> dict:
    def summarize(items: Sequence[_Scored | None]) -> dict:
        missing = sum(item is None or item.usd is None for item in items)
        missing_usage = sum(item is None or item.usage is None for item in items)
        counts = (
            {
                key: sum(item.usage.get(key, 0) for item in items if item is not None)
                for key in _USAGE_FIELDS
            }
            if items and not missing_usage
            else None
        )
        return {
            "usd": math.fsum(item.usd for item in items if item is not None)
            if items and not missing
            else None,
            "tokens": counts["input_tokens"] + counts["output_tokens"]
            if counts is not None
            else None,
            "usage": counts,
            "calls": len(items),
            "unknown_cost_calls": missing,
            "unknown_usage_calls": missing_usage,
            "sources": dict(
                Counter(
                    item.source if item is not None else "unobserved" for item in items
                )
            ),
        }

    return {
        **summarize([item for _, item in planned]),
        "by_tier": {
            name: summarize([item for tier, item in planned if tier == name])
            for name in _TIERS
        },
    }


def _shadow(expected: list, rows: list[dict], costs: dict) -> dict:
    labels = (True, False, None)
    names = {True: "positive", False: "negative", None: "abstain"}
    counts = Counter()
    unobserved_count = scoring_error_count = invalid_count = 0
    comparable_expected, first_labels, second_labels, adaptive_labels, shadow_labels = (
        [],
        [],
        [],
        [],
        [],
    )
    matched, wall = [], []
    for actual, row in zip(expected, rows, strict=True):
        first, second = row["tier1"], row["tier2"]
        reasons = (first["reason"], second["reason"])
        unobserved = first["source"] == "unobserved" or second["source"] == "unobserved"
        scoring_error = "scoring_error" in reasons
        invalid = any(reason in _INVALID_REASONS for reason in reasons)
        unobserved_count += unobserved
        scoring_error_count += scoring_error
        invalid_count += invalid
        if unobserved or scoring_error or invalid:
            continue
        counts[first["label"], second["label"]] += 1
        comparable_expected.append(actual)
        first_labels.append(first["label"])
        second_labels.append(second["label"])
        adaptive_labels.append(row["adaptive_label"])
        shadow_labels.append(row["label"])
        # Keep identical records across all component latency baselines.
        a, b = first["elapsed_ms"], second["elapsed_ms"]
        if a is not None and b is not None:
            needs_second = row["tier2_reason"] is not None
            matched.append((a, a + b if needs_second else a, max(a, b), a + b))
        if row["shadow_pair_wall_ms"] is not None:
            wall.append(row["shadow_pair_wall_ms"])

    comparable_count = len(comparable_expected)
    agree = counts[True, True] + counts[False, False]
    disagree = counts[True, False] + counts[False, True]
    first_metrics = _metrics(comparable_expected, first_labels)
    second_metrics = _metrics(comparable_expected, second_labels)
    adaptive_metrics = _metrics(comparable_expected, adaptive_labels)
    matched_metrics = _metrics(comparable_expected, shadow_labels)

    def metrics_delta(left: dict, right: dict) -> dict:
        return {key: _delta(left[key], right[key]) for key in ("precision", "recall")}

    latency = {
        "matched_count": len(matched),
        "comparison_clock": "component_elapsed_ms",
    }
    for name, pos in (
        ("tier1_only_ms", 0),
        ("adaptive_ms", 1),
        ("full_dual_pass_ms", 2),
        ("full_serial_ms", 3),
    ):
        latency[name] = _ratio(math.fsum(item[pos] for item in matched), len(matched))
    latency["adaptive_minus_tier1_ms"] = _delta(
        latency["adaptive_ms"], latency["tier1_only_ms"]
    )
    latency["adaptive_minus_full_dual_pass_ms"] = _delta(
        latency["adaptive_ms"], latency["full_dual_pass_ms"]
    )
    latency["observed_full_dual_pass_wall_ms"] = _ratio(math.fsum(wall), len(wall))
    latency["observed_wall_count"] = len(wall)
    return {
        "status": "comparable" if comparable_count else "non_comparable",
        "matched_count": comparable_count,
        "comparable_pair_count": comparable_count,
        "unobserved_count": unobserved_count,
        "scoring_error_count": scoring_error_count,
        "invalid_count": invalid_count,
        "agreement_rate": _ratio(agree + counts[None, None], comparable_count),
        "decisive_agreement": agree,
        "decisive_disagreement": disagree,
        "decisive_denominator": agree + disagree,
        "decisive_agreement_rate": _ratio(agree, agree + disagree),
        "buckets": {
            f"{names[a]}_{names[b]}": counts[a, b] for a in labels for b in labels
        },
        "metrics": {
            "tier1_only": first_metrics,
            "tier2_only": second_metrics,
            "adaptive": adaptive_metrics,
            "matched_shadow": matched_metrics,
            "tier2_minus_tier1": metrics_delta(second_metrics, first_metrics),
            "adaptive_minus_tier1": metrics_delta(adaptive_metrics, first_metrics),
            "adaptive_minus_tier2": metrics_delta(adaptive_metrics, second_metrics),
        },
        "latency": latency,
        "cost": costs,
    }


def run_cascade(
    pack: dict,
    records: list[dict],
    *,
    mode: str = "adaptive",
    negative_sample_rate: float = 0.05,
    seed: int | None = None,
    tier1: Callable[[dict], dict] | None = None,
    tier2: Callable[[dict], dict] | None = None,
    tier1_base_url: str | None = None,
    tier2_base_url: str | None = None,
    prices: dict | None = None,
) -> dict:
    """Score a batch without taking actions. Scorers share inputs read-only in shadow."""
    if mode not in {"adaptive", "shadow"}:
        raise ValueError("cascade mode must be adaptive or shadow")
    if type(seed) is not int:
        raise ValueError("negative sampling requires an integer seed")
    if not _nonnegative(negative_sample_rate) or not 0 < negative_sample_rate <= 1:
        raise ValueError(
            "negative sample rate must be greater than zero and at most one"
        )
    prices = _validate_prices(prices)
    if not evaluate_pack(pack)["passed"]:
        raise ValueError(
            "cascade requires a Decision Pack that passes offline fixture and calibration evaluation"
        )
    validate_records(pack, records)
    for scorer, base_url in ((tier1, tier1_base_url), (tier2, tier2_base_url)):
        enforce_privacy(
            pack, records, (base_url or "") if scorer is not None else base_url
        )

    first, seconds, pair_wall = {}, {}, {}
    if mode == "shadow":
        with ThreadPoolExecutor(max_workers=2) as pool:
            for record in records:
                started = (
                    perf_counter() if tier1 is not None and tier2 is not None else None
                )
                a = pool.submit(
                    _score,
                    pack,
                    record,
                    "tier1",
                    tier1,
                    prices.get("tier1", {}),
                    use_input_ood=False,
                )
                b = pool.submit(
                    _score,
                    pack,
                    record,
                    "tier2",
                    tier2,
                    prices.get("tier2", {}),
                    use_input_ood=False,
                )
                first[record["id"]], seconds[record["id"]] = a.result(), b.result()
                if started is not None:
                    pair_wall[record["id"]] = (perf_counter() - started) * 1000
    else:
        first = {
            record["id"]: _score(pack, record, "tier1", tier1, prices.get("tier1", {}))
            for record in records
        }

    selected, audit = _sample(records, first, negative_sample_rate, seed)
    rows, adaptive_tier2, abstain_queue, contradictions = [], [], [], []
    for record in records:
        identifier = record["id"]
        a, b = first[identifier], seconds.get(identifier)
        audited = identifier in selected
        # The input veto applies to routing, not to the shadow tier measurements.
        routing_first = a.assessment
        if record.get("ood") is True and routing_first["reason"] != "ood":
            routing_first = {"label": None, "reason": "ood"}
        escalation = escalation_reason(routing_first, rare=a.rare)
        needed = "negative_audit" if audited else escalation
        if needed is not None:
            if b is None:
                b = seconds[identifier] = _score(
                    pack, record, "tier2", tier2, prices.get("tier2", {})
                )
            adaptive_tier2.append(("tier2", b))
            if audited and b.assessment["label"] is not None:
                stratum = audit["strata"][record.get("stratum", "default")]
                stratum["decisive_count"] += 1
                stratum["contradiction_count"] += b.assessment["label"] is True
        adaptive_label, adaptive_reason = route_prediction(
            routing_first,
            b.assessment if needed is not None else None,
            audited,
        )
        label, reason = adaptive_label, adaptive_reason
        if mode == "shadow" and needed is None:
            label, reason = route_prediction(routing_first, b.assessment, audited)
        if label is None:
            abstain_queue.append(identifier)
        if reason == "sampled_contradiction":
            contradictions.append(identifier)
        rows.append(
            {
                "id": identifier,
                "label": label,
                "route": _ROUTES[label],
                "reason": reason,
                "adaptive_label": adaptive_label,
                "adaptive_route": _ROUTES[adaptive_label],
                "adaptive_reason": adaptive_reason,
                "tier1_route": "escalate_tier2"
                if escalation
                else _ROUTES[routing_first["label"]],
                "shadow_pair_wall_ms": pair_wall.get(identifier),
                "tier2_reason": needed,
                "tier1": a.report(),
                "tier2": b.report() if b is not None else None,
            }
        )
    audit["contradiction_ids"] = sorted(contradictions)
    audit_strata = audit["strata"].values()
    audit["sampled_contradiction_rate"] = _ratio(
        len(contradictions), sum(s["decisive_count"] for s in audit_strata)
    )
    for stratum in audit_strata:
        stratum["contradiction_rate"] = _ratio(
            stratum["contradiction_count"], stratum["decisive_count"]
        )
    audit["weighted_contradiction_rate"] = (
        _ratio(
            math.fsum(s["eligible"] * s["contradiction_rate"] for s in audit_strata),
            audit["eligible_count"],
        )
        if all(s["contradiction_rate"] is not None for s in audit_strata)
        else None
    )
    baseline = [("tier1", item) for item in first.values()]
    executed = baseline + [("tier2", item) for item in seconds.values()]
    costs = {
        "actual": _cost_totals(
            [(tier, item) for tier, item in executed if item.source == "live"]
        ),
        "execution": _cost_totals(executed),
        "tier1_only": _cost_totals(baseline),
        "adaptive": _cost_totals(baseline + adaptive_tier2),
        "full_dual_pass": _cost_totals(
            baseline + [("tier2", seconds.get(key)) for key in first]
        ),
    }
    costs["adaptive_minus_tier1_usd"] = _delta(
        costs["adaptive"]["usd"], costs["tier1_only"]["usd"]
    )
    for name in ("usd", "tokens"):
        costs[f"{name}_saved_vs_full_dual_pass"] = _delta(
            costs["full_dual_pass"][name], costs["adaptive"][name]
        )
    expected = [
        (row.get("expected") or {}).get(pack["routing_question"]) for row in records
    ]
    return {
        "schema_version": "hoa.decision-cascade.v1",
        "pack_id": pack["pack_id"],
        "mode": mode,
        "advisory_only": True,
        "rows": rows,
        "abstain_queue": abstain_queue,
        "negative_audit": audit,
        "cost": costs,
        "shadow": _shadow(expected, rows, costs) if mode == "shadow" else None,
    }
