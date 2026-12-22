"""Profile policies for ranking points in a Mirror comparison."""

from __future__ import annotations

import math

PROFILE_ORDER = ("balanced", "strict-quality", "budget-capped", "custom")


def _score_points(
    point_map: dict[str, dict], weights: dict[str, float]
) -> dict[str, dict]:
    keys = [key for key in ("tokens", "cost", "quality") if weights.get(key, 0.0) > 0]
    if not keys or not point_map:
        return {}
    raw = {
        pid: {
            "tokens": point["total_tokens"],
            "cost": point["total_cost_usd"],
            "quality": point["verified_outcomes"],
        }
        for pid, point in point_map.items()
    }
    ranges = {
        key: (min(raw[pid][key] for pid in raw), max(raw[pid][key] for pid in raw))
        for key in keys
    }
    total_weight = sum(weights[key] for key in keys)
    scores: dict[str, dict] = {}
    for pid, components in raw.items():
        normalized: dict[str, float] = {}
        score = 0.0
        for key in keys:
            low, high = ranges[key]
            if high == low:
                value = 0.5
            elif key == "quality":
                value = (components[key] - low) / (high - low)
            else:
                value = 1.0 - (components[key] - low) / (high - low)
            normalized[key] = round(value, 6)
            score += value * weights[key]
        scores[pid] = {
            "components": normalized,
            "score": round(score / total_weight, 6),
        }
    return scores


def _select_highest(
    scores: dict[str, dict], point_map: dict[str, dict], order: list[str]
) -> str | None:
    if not scores:
        return None
    best = max(
        scores,
        key=lambda pid: (
            scores[pid]["score"],
            -float(
                point_map[pid]["total_cost_usd"]
                if point_map[pid]["total_cost_usd"] is not None
                else math.inf
            ),
            -float(
                point_map[pid]["total_tokens"]
                if point_map[pid]["total_tokens"] is not None
                else math.inf
            ),
            -order.index(pid),
        ),
    )
    return best


def _build_profiles(
    point_map: dict[str, dict],
    baseline_id: str,
    *,
    selected_profiles: list[str] | None,
    weights: dict[str, float] | None,
    budget_cap: float | None,
    min_quality_gain: float,
) -> dict:
    baseline = point_map[baseline_id]
    all_profiles: dict[str, dict] = {}
    baseline_problem = None
    if not baseline["rankable"]:
        baseline_problem = f"baseline metrics incomplete: missing {', '.join(baseline['missing_dimensions'])}"
    rankable_ids = [pid for pid, point in point_map.items() if point["rankable"]]

    def unavailable(criteria: dict, reason: str) -> dict:
        return {
            "criteria": criteria,
            "status": "unavailable",
            "eligible": [],
            "selected": None,
            "scores": {},
            "reason": reason,
        }

    supplied_weights = weights if weights is not None else {}
    balanced_weights = {
        key: float(supplied_weights.get(key, 1.0))
        for key in ("tokens", "cost", "quality")
    }
    weight_description = ", ".join(
        f"{key}={value}" for key, value in balanced_weights.items()
    )
    balanced_criteria = {
        "weights": balanced_weights,
        "normalization": "min-max across matched rankable points; minimize tokens/cost and maximize verified_outcomes",
    }
    if baseline_problem:
        all_profiles["balanced"] = unavailable(balanced_criteria, baseline_problem)
    else:
        balanced_points = {pid: point_map[pid] for pid in rankable_ids}
        scores = _score_points(balanced_points, balanced_weights)
        selected = _select_highest(scores, balanced_points, rankable_ids)
        all_profiles["balanced"] = {
            "criteria": balanced_criteria,
            "status": "ok" if selected else "no_eligible",
            "eligible": rankable_ids,
            "selected": selected,
            "scores": scores,
            "reason": f"selected {selected} by normalized weights ({weight_description})"
            if selected
            else "no eligible point",
        }

    strict_criteria = {
        "require_verified_outcomes_at_least_baseline": True,
        "require_accepted_results_at_least_baseline": True,
        "require_regressions_not_worse_than_baseline": True,
        "require_first_pass_rate_not_worse_than_baseline": True,
        "ranking": [
            "verified_outcomes desc",
            "accepted_results desc",
            "total_cost_usd asc",
            "total_tokens asc",
        ],
    }
    if baseline_problem:
        all_profiles["strict-quality"] = unavailable(strict_criteria, baseline_problem)
    else:
        eligible: list[str] = []
        rejected: dict[str, str] = {}
        for pid in rankable_ids:
            point = point_map[pid]
            reasons = []
            if point["verified_outcomes"] < baseline["verified_outcomes"]:
                reasons.append("fewer verified outcomes")
            if (point["accepted_results"] or 0) < (baseline["accepted_results"] or 0):
                reasons.append("fewer accepted results")
            if (
                point["regressions"] is not None
                and baseline["regressions"] is not None
                and point["regressions"] > baseline["regressions"]
            ):
                reasons.append("more regressions than baseline")
            if (
                point["first_pass_rate"] is not None
                and baseline["first_pass_rate"] is not None
                and point["first_pass_rate"] < baseline["first_pass_rate"] - 1e-9
            ):
                reasons.append("lower first-pass rate than baseline")
            if reasons:
                rejected[pid] = "; ".join(reasons)
            else:
                eligible.append(pid)
        ordered = sorted(
            eligible,
            key=lambda pid: (
                -(point_map[pid]["verified_outcomes"] or 0),
                -(point_map[pid]["accepted_results"] or 0),
                float(
                    point_map[pid]["total_cost_usd"]
                    if point_map[pid]["total_cost_usd"] is not None
                    else math.inf
                ),
                float(
                    point_map[pid]["total_tokens"]
                    if point_map[pid]["total_tokens"] is not None
                    else math.inf
                ),
                pid,
            ),
        )
        selected = ordered[0] if ordered else None
        all_profiles["strict-quality"] = {
            "criteria": strict_criteria,
            "status": "ok" if selected else "no_eligible",
            "eligible": ordered,
            "selected": selected,
            "scores": {},
            "rejected": rejected,
            "reason": (
                f"selected {selected} under strict-quality floor"
                if selected
                else "no eligible point without degrading quality"
            ),
        }

    cap = budget_cap
    cap_source = "cli"
    cap_reason = None
    if cap is None:
        cap = baseline["total_cost_usd"]
        cap_source = "default_baseline_cost"
    budget_criteria = {
        "budget_cap_usd": cap,
        "cap_source": cap_source,
        "require_verified_outcomes_at_least_baseline": True,
        "ranking": ["total_cost_usd asc", "verified_outcomes desc", "total_tokens asc"],
    }
    if baseline_problem:
        all_profiles["budget-capped"] = unavailable(budget_criteria, baseline_problem)
    elif cap is None:
        all_profiles["budget-capped"] = unavailable(
            budget_criteria, "no budget cap supplied and baseline cost is unknown"
        )
    else:
        eligible = [
            pid
            for pid in rankable_ids
            if point_map[pid]["total_cost_usd"] is not None
            and point_map[pid]["total_cost_usd"] <= cap + 1e-15
            and point_map[pid]["verified_outcomes"] >= baseline["verified_outcomes"]
        ]
        ordered = sorted(
            eligible,
            key=lambda pid: (
                point_map[pid]["total_cost_usd"],
                -(point_map[pid]["verified_outcomes"] or 0),
                point_map[pid]["total_tokens"],
                pid,
            ),
        )
        selected = ordered[0] if ordered else None
        cap_reason = (
            f"selected {selected} within budget cap"
            if selected
            else f"no rankable point within budget cap {cap}"
        )
        all_profiles["budget-capped"] = {
            "criteria": budget_criteria,
            "status": "ok" if selected else "no_eligible",
            "eligible": ordered,
            "selected": selected,
            "scores": {},
            "reason": cap_reason,
        }

    if weights is not None:
        custom_criteria = {
            "weights": balanced_weights,
            "budget_cap_usd": budget_cap,
            "min_quality_gain": float(min_quality_gain),
            "normalization": "min-max across eligible matched rankable points; lower tokens/cost, higher verified_outcomes",
        }
        if baseline_problem:
            all_profiles["custom"] = unavailable(custom_criteria, baseline_problem)
        elif not any(value > 0 for value in balanced_weights.values()):
            all_profiles["custom"] = unavailable(
                custom_criteria, "all custom weights are zero"
            )
        else:
            eligible = []
            for pid in rankable_ids:
                point = point_map[pid]
                if (
                    budget_cap is not None
                    and point["total_cost_usd"] is not None
                    and point["total_cost_usd"] > budget_cap + 1e-15
                ):
                    continue
                if (
                    point["verified_outcomes"] - baseline["verified_outcomes"]
                    < min_quality_gain - 1e-15
                ):
                    continue
                eligible.append(pid)
            if not eligible:
                all_profiles["custom"] = {
                    "criteria": custom_criteria,
                    "status": "no_eligible",
                    "eligible": [],
                    "selected": None,
                    "scores": {},
                    "reason": "no eligible point satisfies custom weights/caps",
                }
            else:
                subset_map = {pid: point_map[pid] for pid in eligible}
                scores = _score_points(subset_map, balanced_weights)
                selected = _select_highest(scores, subset_map, eligible)
                all_profiles["custom"] = {
                    "criteria": custom_criteria,
                    "status": "ok" if selected else "no_eligible",
                    "eligible": eligible,
                    "selected": selected,
                    "scores": scores,
                    "reason": f"selected {selected} by custom weights ({weight_description})"
                    if selected
                    else "no eligible point",
                }

    requested = (
        list(selected_profiles)
        if selected_profiles
        else ["balanced", "strict-quality", "budget-capped"]
    )
    if weights is not None and "custom" not in requested:
        requested.append("custom")
    return {
        key: all_profiles[key]
        for key in PROFILE_ORDER
        if key in requested and key in all_profiles
    }
