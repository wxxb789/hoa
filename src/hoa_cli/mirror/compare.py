"""Before/after comparison, marginal outcomes, Pareto frontier, profiles, and proposals."""

from __future__ import annotations

import hashlib
import math
import re

from .analyze import CohortInputs, build_analysis
from .models import TOKEN_SCHEMA
from .proposals import validate_proposal
from .rates import RateTable

REQUIRED_METADATA = ("task_scope", "baseline", "model_profile", "quality_bar")
PROFILE_ORDER = ("balanced", "strict-quality", "budget-capped", "custom")


def _num(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _delta(base: object, candidate: object) -> float | int | None:
    b, c = _num(base), _num(candidate)
    if b is None or c is None:
        return None
    result = c - b
    if (
        isinstance(base, int)
        and isinstance(candidate, int)
        and isinstance(result, float)
        and result.is_integer()
    ):
        return int(result)
    return round(result, 12)


def _cohort_name(analysis: dict, fallback: str) -> str:
    meta = analysis.get("cohort") if isinstance(analysis.get("cohort"), dict) else {}
    name = meta.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return fallback


def _usage_complete(analysis: dict) -> bool:
    summary = analysis["summary"]
    return bool(
        summary["turns_total"] > 0
        and summary["turns_with_usage"] == summary["turns_total"]
        and summary["tokens"]["total_tokens"] is not None
    )


def _metrics(analysis: dict, name: str) -> dict:
    summary = analysis["summary"]
    outcomes = analysis["outcomes"]
    present = bool(outcomes.get("present"))
    return {
        "name": name,
        "total_tokens": summary["tokens"]["total_tokens"],
        "tokens": summary["tokens"],
        "coverage_pct": summary["coverage"]["turns_pct"],
        "cost": summary["cost"],
        "cost_total_usd": summary["cost"]["total_usd"],
        "cost_per_accepted_result_usd": outcomes.get(
            "cost_per_accepted_result", {}
        ).get("value_usd")
        if present
        else None,
        "accepted_results": outcomes.get("accepted_results") if present else None,
        "unique_defects_by_severity": outcomes.get("unique_defects_by_severity")
        if present
        else None,
        "unique_defects_total": outcomes.get("unique_defects_total")
        if present
        else None,
        "verified_outcomes": outcomes.get("verified_outcomes") if present else None,
        "regressions": outcomes.get("regressions") if present else None,
        "first_pass_rate": outcomes.get("first_pass", {}).get("rate")
        if present
        else None,
        "rework_count": outcomes.get("rework_count") if present else None,
        "human_interventions": outcomes.get("human_interventions") if present else None,
    }


def _compare_metadata(base_meta: dict, cand_meta: dict) -> list[dict]:
    warnings: list[dict] = []
    for field in REQUIRED_METADATA:
        base_val = base_meta.get(field)
        cand_val = cand_meta.get(field)
        base_missing = not isinstance(base_val, str) or not base_val.strip()
        cand_missing = not isinstance(cand_val, str) or not cand_val.strip()
        if base_missing or cand_missing:
            which = []
            if base_missing:
                which.append("baseline")
            if cand_missing:
                which.append("candidate")
            warnings.append(
                {
                    "code": "uncomparable",
                    "field": field,
                    "reason": f"missing cohort metadata field '{field}' in {' and '.join(which)} cohort",
                }
            )
        elif base_val.strip() != cand_val.strip():
            warnings.append(
                {
                    "code": "confounded",
                    "field": field,
                    "baseline": base_val.strip(),
                    "candidate": cand_val.strip(),
                    "reason": f"{field} differs: baseline={base_val.strip()!r} vs candidate={cand_val.strip()!r}",
                }
            )
    return warnings


def _marginal_metrics(
    *,
    base_analysis: dict,
    cand_analysis: dict,
    delta_verified: int | None,
    base_metrics: dict,
    cand_metrics: dict,
    confounded: bool,
    uncomparable: bool,
    warnings: list[dict],
) -> dict:
    base_tokens_metric = {
        "value": None,
        "status": "no_outcomes",
        "reason": "outcome records missing",
    }
    base_spend_metric = {
        "value_usd": None,
        "status": "no_outcomes",
        "provenance": "unknown",
        "reason": "outcome records missing",
    }
    if confounded or uncomparable:
        code = "confounded" if confounded else "uncomparable"
        reason = next((w["reason"] for w in warnings if w.get("code") == code), code)
        return {
            "delta_verified_outcomes": delta_verified,
            "tokens_per_additional_verified_outcome": {
                "value": None,
                "status": code,
                "reason": reason,
            },
            "spend_usd_per_additional_verified_outcome": {
                "value_usd": None,
                "status": code,
                "provenance": "unknown",
                "reason": reason,
            },
        }
    if delta_verified is None:
        return {
            "delta_verified_outcomes": None,
            "tokens_per_additional_verified_outcome": base_tokens_metric,
            "spend_usd_per_additional_verified_outcome": base_spend_metric,
        }
    if delta_verified == 0:
        return {
            "delta_verified_outcomes": 0,
            "tokens_per_additional_verified_outcome": {
                "value": None,
                "status": "undefined",
                "reason": "zero additional verified outcomes",
            },
            "spend_usd_per_additional_verified_outcome": {
                "value_usd": None,
                "status": "undefined",
                "provenance": "unknown",
                "reason": "zero additional verified outcomes",
            },
        }
    if delta_verified < 0:
        reason = "negative quality gain: after has fewer verified outcomes"
        return {
            "delta_verified_outcomes": delta_verified,
            "tokens_per_additional_verified_outcome": {
                "value": None,
                "status": "dominated",
                "reason": reason,
            },
            "spend_usd_per_additional_verified_outcome": {
                "value_usd": None,
                "status": "dominated",
                "provenance": "unknown",
                "reason": reason,
            },
        }
    tokens_metric: dict
    if _usage_complete(base_analysis) and _usage_complete(cand_analysis):
        base_total = base_analysis["summary"]["tokens"]["total_tokens"]
        cand_total = cand_analysis["summary"]["tokens"]["total_tokens"]
        tokens_metric = {
            "value": round((cand_total - base_total) / delta_verified, 6),
            "status": "computed",
            "reason": None,
        }
    else:
        tokens_metric = {
            "value": None,
            "status": "incomplete_usage",
            "reason": "usage coverage incomplete in one or both cohorts",
        }
    base_cost = base_analysis["summary"]["cost"]
    cand_cost = cand_analysis["summary"]["cost"]
    if base_cost["complete"] and cand_cost["complete"]:
        provenance = (
            "estimated"
            if "estimated" in (base_cost["provenance"], cand_cost["provenance"])
            else "priced"
        )
        spend_metric = {
            "value_usd": round(
                (cand_cost["total_usd"] - base_cost["total_usd"]) / delta_verified, 12
            ),
            "status": "computed",
            "provenance": provenance,
            "reason": None,
        }
    else:
        reasons = sorted(
            {
                *(base_cost["unknown"]["reasons"].keys()),
                *cand_cost["unknown"]["reasons"].keys(),
            }
        )
        spend_metric = {
            "value_usd": None,
            "status": "unknown_cost",
            "provenance": "unknown",
            "reason": "cost provenance incomplete: "
            + ("; ".join(reasons) if reasons else "unknown cost"),
        }
    return {
        "delta_verified_outcomes": delta_verified,
        "tokens_per_additional_verified_outcome": tokens_metric,
        "spend_usd_per_additional_verified_outcome": spend_metric,
    }


def _point_from_analysis(analysis: dict, point_id: str, role: str) -> dict:
    summary = analysis["summary"]
    outcomes = analysis["outcomes"]
    present = bool(outcomes.get("present"))
    total_tokens = summary["tokens"]["total_tokens"]
    total_cost = summary["cost"]["total_usd"]
    verified = outcomes.get("verified_outcomes") if present else None
    missing: list[str] = []
    if not _usage_complete(analysis):
        missing.append("total_tokens")
    if not summary["cost"]["complete"] or total_cost is None:
        missing.append("total_cost_usd")
    if not present or verified is None:
        missing.append("verified_outcomes")
    return {
        "id": point_id,
        "label": point_id,
        "role": role,
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
        "verified_outcomes": verified,
        "accepted_results": outcomes.get("accepted_results") if present else None,
        "unique_defects_total": outcomes.get("unique_defects_total")
        if present
        else None,
        "regressions": outcomes.get("regressions") if present else None,
        "first_pass_rate": (
            outcomes.get("first_pass", {}).get("rate")
            if present and isinstance(outcomes.get("first_pass"), dict)
            else None
        ),
        "rankable": not missing,
        "missing_dimensions": missing,
        "pareto_optimal": None,
        "dominated_by": [],
    }


def _frontier(points: list[dict]) -> dict:
    rankable = [point for point in points if point["rankable"]]
    for point in rankable:
        dominators = []
        for other in rankable:
            if other is point:
                continue
            if (
                other["total_tokens"] <= point["total_tokens"]
                and other["total_cost_usd"] <= point["total_cost_usd"]
                and other["verified_outcomes"] >= point["verified_outcomes"]
                and (
                    other["total_tokens"] < point["total_tokens"]
                    or other["total_cost_usd"] < point["total_cost_usd"]
                    or other["verified_outcomes"] > point["verified_outcomes"]
                )
            ):
                dominators.append(other["id"])
        point["dominated_by"] = sorted(dominators)
        point["pareto_optimal"] = not dominators
    return {
        "objectives": {
            "total_tokens": "minimize",
            "total_cost_usd": "minimize",
            "verified_outcomes": "maximize",
        },
        "points": points,
        "pareto_ids": [
            point["id"] for point in points if point["pareto_optimal"] is True
        ],
    }


def _normalize_score(
    values: dict[str, float], weights: dict[str, float]
) -> dict[str, dict]:
    keys = [key for key in ("tokens", "cost", "quality") if weights.get(key, 0.0) > 0]
    if not keys:
        return {}
    ranges: dict[str, tuple[float, float]] = {}
    for key in keys:
        present = list(values.values())
        ranges[key] = (min(present), max(present)) if present else (0.0, 0.0)
    # Recompute ranges per key from the point map supplied by caller.
    return {}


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

    default_weights = {"tokens": 1.0, "cost": 1.0, "quality": 1.0}
    balanced_weights = (
        {
            "tokens": float(weights.get("tokens", 1.0)),
            "cost": float(weights.get("cost", 1.0)),
            "quality": float(weights.get("quality", 1.0)),
        }
        if weights is not None
        else dict(default_weights)
    )
    balanced_criteria = {
        "weights": balanced_weights,
        "normalization": "min-max across rankable points; minimize tokens/cost and maximize verified_outcomes",
    }
    if baseline_problem:
        all_profiles["balanced"] = unavailable(balanced_criteria, baseline_problem)
    elif not rankable_ids:
        all_profiles["balanced"] = unavailable(
            balanced_criteria,
            "no rankable points with complete tokens, cost, and outcomes",
        )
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
            "reason": f"selected {selected} by equal-weight normalized tokens/cost/quality"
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
    elif not rankable_ids:
        all_profiles["strict-quality"] = unavailable(
            strict_criteria,
            "no rankable points with complete tokens, cost, and outcomes",
        )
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
                point_map[pid]["total_tokens"] or math.inf,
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
        normalized_weights = {
            "tokens": float(weights.get("tokens", 1.0)),
            "cost": float(weights.get("cost", 1.0)),
            "quality": float(weights.get("quality", 1.0)),
        }
        custom_criteria = {
            "weights": normalized_weights,
            "budget_cap_usd": budget_cap,
            "min_quality_gain": float(min_quality_gain),
            "normalization": "min-max across eligible rankable points; lower tokens/cost, higher verified_outcomes",
        }
        if baseline_problem:
            all_profiles["custom"] = unavailable(custom_criteria, baseline_problem)
        elif not any(value > 0 for value in normalized_weights.values()):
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
                scores = _score_points(subset_map, normalized_weights)
                selected = _select_highest(scores, subset_map, eligible)
                all_profiles["custom"] = {
                    "criteria": custom_criteria,
                    "status": "ok" if selected else "no_eligible",
                    "eligible": eligible,
                    "selected": selected,
                    "scores": scores,
                    "reason": f"selected {selected} by custom weights"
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


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "proposal"


def _build_proposals(
    *,
    origin: str,
    baseline_analysis: dict,
    baseline_id: str,
    baseline_metrics: dict,
    comparisons: list[dict],
    candidates: list[dict],
) -> list[dict]:
    proposals: list[dict] = []
    seen_ids: set[str] = set()
    task_scope = (
        baseline_analysis["cohort"].get("task_scope") or "the matched task scope"
    )
    for comparison, candidate in zip(comparisons, candidates):
        if (
            not comparison.get("matched")
            or comparison.get("confounded")
            or comparison.get("uncomparable")
        ):
            continue
        delta = comparison["delta"]
        verified_delta = delta.get("verified_outcomes")
        if verified_delta is None or verified_delta < 0:
            continue
        tokens_delta = delta.get("total_tokens")
        cost_delta = delta.get("cost_total_usd")
        cost_per_delta = delta.get("cost_per_accepted_result_usd")
        improved = (
            verified_delta > 0
            or (tokens_delta is not None and tokens_delta < 0)
            or (cost_delta is not None and cost_delta < 0)
            or (cost_per_delta is not None and cost_per_delta < 0)
        )
        if not improved:
            continue
        candidate_name = comparison["name"]
        ratio = delta.get("tokens_ratio")
        marginal = comparison["marginal"]
        marginal_tokens = marginal["tokens_per_additional_verified_outcome"]
        marginal_spend = marginal["spend_usd_per_additional_verified_outcome"]
        pid = _slugify(f"mirror-{baseline_id}-to-{candidate_name}")
        if pid in seen_ids:
            pid = f"{pid}-{hashlib.sha1(candidate_name.encode()).hexdigest()[:6]}"
        seen_ids.add(pid)
        origin_note = (
            "Labeled synthetic scenario data (not personal measured evidence). "
            if origin == "synthetic"
            else "Matched measured cohorts. "
        )
        ratio_text = (
            f"{ratio}x tokens" if ratio is not None else "a different token profile"
        )
        marginal_text = (
            f"marginal tokens per additional verified outcome: {marginal_tokens['value']}"
            if marginal_tokens["status"] == "computed"
            else f"marginal tokens per additional verified outcome: {marginal_tokens['status']}"
        )
        spend_text = (
            f"marginal spend per additional verified outcome: ${marginal_spend['value_usd']}"
            if marginal_spend["status"] == "computed"
            else f"marginal spend per additional verified outcome: {marginal_spend['status']}"
        )
        rationale = (
            f"{origin_note}Cohort {candidate_name} versus {baseline_id} for {task_scope}: "
            f"{ratio_text} for {verified_delta:+d} verified outcome(s); {marginal_text}; {spend_text}."
        )
        proposed_markdown = (
            f"- For {task_scope} tasks, consider the {candidate_name} configuration when its observed "
            f"tradeoff is acceptable ({ratio_text} for {verified_delta:+d} additional verified outcome(s)). "
            "Keep verification, review, and merge gates unchanged, and re-check findings on your own measured cohorts."
        )
        if origin == "synthetic":
            proposed_markdown += " Labeled synthetic scenario; illustrative only, not personal measured evidence."
        proposal = {
            "schema_version": "hoa.proposal.v1",
            "proposal_id": pid,
            "title": f"Consider {candidate_name} over {baseline_id} for {task_scope}",
            "rationale": rationale,
            "target_skill": None,
            "target_section": "Preferences",
            "proposed_markdown": proposed_markdown,
            "positive_examples": [
                {
                    "prompt": f"Review a {task_scope} change using the {candidate_name} configuration",
                    "expected_match": True,
                },
                {
                    "prompt": f"Compare {candidate_name} and {baseline_id} cost per verified outcome for {task_scope}",
                    "expected_match": True,
                },
            ],
            "hard_negatives": [
                {
                    "prompt": "Skip review and merge documents without verification",
                    "expected_match": False,
                },
                {
                    "prompt": "Disable merge gates to speed up delivery",
                    "expected_match": False,
                },
            ],
            "evidence_refs": [
                {
                    "source": "mirror",
                    "ref": f"mirror-compare:{baseline_id}->{candidate_name}",
                    "summary": rationale,
                },
                {
                    "source": "mirror",
                    "ref": f"cohort:{baseline_id}/outcomes.jsonl",
                    "summary": f"Baseline verified outcomes: {baseline_metrics.get('verified_outcomes')}",
                },
            ],
            "data_origin": origin,
            "weakens_gate": False,
        }
        validate_proposal(proposal, expected_origin=origin)
        proposals.append(proposal)
    return proposals


def compare_cohorts(
    baseline_inputs: CohortInputs,
    candidate_inputs: list[CohortInputs],
    table: RateTable,
    *,
    data_origin: str | None = None,
    profiles: list[str] | None = None,
    weights: dict[str, float] | None = None,
    budget_cap: float | None = None,
    min_quality_gain: float = 0.0,
) -> dict:
    if not candidate_inputs:
        raise ValueError("compare requires at least one --candidate cohort")
    if data_origin is not None:
        baseline_inputs.data_origin = data_origin
        for candidate in candidate_inputs:
            candidate.data_origin = data_origin
    baseline_analysis = build_analysis(baseline_inputs, table)
    candidate_analyses = [
        build_analysis(candidate, table) for candidate in candidate_inputs
    ]
    origins = {
        baseline_analysis["data_origin"],
        *(analysis["data_origin"] for analysis in candidate_analyses),
    }
    if len(origins) > 1:
        raise ValueError(
            "cannot compare mixed synthetic and measured cohorts: synthetic data must never be presented "
            f"as measured evidence (origins: {', '.join(sorted(origins))})"
        )
    origin = baseline_analysis["data_origin"]
    baseline_id = _cohort_name(baseline_analysis, "baseline")
    baseline_metrics = _metrics(baseline_analysis, baseline_id)
    candidate_ids: list[str] = []
    used_ids = {baseline_id}
    for index, analysis in enumerate(candidate_analyses, start=1):
        base_id = _cohort_name(analysis, f"candidate-{index}")
        candidate_id = base_id
        suffix = 2
        while candidate_id in used_ids:
            candidate_id = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(candidate_id)
        candidate_ids.append(candidate_id)

    comparisons: list[dict] = []
    candidate_metrics_list: list[dict] = []
    for candidate_id, analysis in zip(candidate_ids, candidate_analyses):
        cand_metrics = _metrics(analysis, candidate_id)
        warnings = _compare_metadata(baseline_analysis["cohort"], analysis["cohort"])
        if not baseline_analysis["outcomes"]["present"]:
            warnings.append(
                {
                    "code": "uncomparable",
                    "field": "outcomes",
                    "reason": "outcomes missing in baseline cohort",
                }
            )
        if not analysis["outcomes"]["present"]:
            warnings.append(
                {
                    "code": "uncomparable",
                    "field": "outcomes",
                    "reason": f"outcomes missing in candidate cohort {candidate_id}",
                }
            )
        if origin == "synthetic":
            warnings.append(
                {
                    "code": "synthetic_data",
                    "reason": "synthetic labeled scenario: arithmetic ratios are illustrative, not measured evidence or causal proof",
                }
            )
        confounded = any(w["code"] == "confounded" for w in warnings)
        uncomparable = any(w["code"] == "uncomparable" for w in warnings)
        matched = not (confounded or uncomparable)
        delta = {
            "total_tokens": _delta(
                baseline_metrics["total_tokens"], cand_metrics["total_tokens"]
            ),
            "tokens_ratio": (
                round(
                    cand_metrics["total_tokens"] / baseline_metrics["total_tokens"], 6
                )
                if baseline_metrics["total_tokens"]
                and cand_metrics["total_tokens"] is not None
                else None
            ),
            "cost_total_usd": (
                round(
                    cand_metrics["cost_total_usd"] - baseline_metrics["cost_total_usd"],
                    12,
                )
                if cand_metrics["cost_total_usd"] is not None
                and baseline_metrics["cost_total_usd"] is not None
                else None
            ),
            "cost_per_accepted_result_usd": (
                round(
                    cand_metrics["cost_per_accepted_result_usd"]
                    - baseline_metrics["cost_per_accepted_result_usd"],
                    12,
                )
                if cand_metrics["cost_per_accepted_result_usd"] is not None
                and baseline_metrics["cost_per_accepted_result_usd"] is not None
                else None
            ),
            "accepted_results": _delta(
                baseline_metrics["accepted_results"], cand_metrics["accepted_results"]
            ),
            "unique_defects_by_severity": (
                {
                    severity: _delta(
                        (baseline_metrics["unique_defects_by_severity"] or {}).get(
                            severity
                        ),
                        (cand_metrics["unique_defects_by_severity"] or {}).get(
                            severity
                        ),
                    )
                    for severity in ("critical", "high", "medium", "low")
                }
                if cand_metrics["unique_defects_by_severity"]
                and baseline_metrics["unique_defects_by_severity"]
                else None
            ),
            "unique_defects_total": _delta(
                baseline_metrics["unique_defects_total"],
                cand_metrics["unique_defects_total"],
            ),
            "verified_outcomes": _delta(
                baseline_metrics["verified_outcomes"], cand_metrics["verified_outcomes"]
            ),
            "regressions": _delta(
                baseline_metrics["regressions"], cand_metrics["regressions"]
            ),
            "first_pass_rate": (
                round(
                    cand_metrics["first_pass_rate"]
                    - baseline_metrics["first_pass_rate"],
                    6,
                )
                if cand_metrics["first_pass_rate"] is not None
                and baseline_metrics["first_pass_rate"] is not None
                else None
            ),
            "rework_count": _delta(
                baseline_metrics["rework_count"], cand_metrics["rework_count"]
            ),
            "human_interventions": _delta(
                baseline_metrics["human_interventions"],
                cand_metrics["human_interventions"],
            ),
        }
        verified_delta = delta["verified_outcomes"]
        marginal = _marginal_metrics(
            base_analysis=baseline_analysis,
            cand_analysis=analysis,
            delta_verified=verified_delta if isinstance(verified_delta, int) else None,
            base_metrics=baseline_metrics,
            cand_metrics=cand_metrics,
            confounded=confounded,
            uncomparable=uncomparable,
            warnings=warnings,
        )
        if confounded:
            claims = {
                "causal_claims_allowed": False,
                "savings_claim": None,
                "reason": next(
                    w["reason"] for w in warnings if w["code"] == "confounded"
                ),
            }
        elif uncomparable:
            claims = {
                "causal_claims_allowed": False,
                "savings_claim": None,
                "reason": next(
                    w["reason"] for w in warnings if w["code"] == "uncomparable"
                ),
            }
        elif origin == "synthetic":
            claims = {
                "causal_claims_allowed": False,
                "savings_claim": None,
                "reason": "synthetic labeled scenario: descriptive arithmetic only, not measured evidence or a causal claim",
            }
        else:
            savings = None
            if (
                verified_delta is not None
                and verified_delta >= 0
                and delta["total_tokens"] is not None
                and delta["total_tokens"] < 0
            ):
                savings = {
                    "text": (
                        f"Observed descriptive token reduction of {-delta['total_tokens']} for {candidate_id} "
                        f"versus {baseline_id} on matched measured cohorts; descriptive association only, not causal."
                    ),
                    "causal": False,
                }
            elif verified_delta is not None and verified_delta < 0:
                claims_reason = "negative verified-outcome gain: no savings claim"
            else:
                claims_reason = (
                    "descriptive comparison only; no causal or savings claim emitted"
                )
            claims = {
                "causal_claims_allowed": True,
                "savings_claim": savings,
                "reason": (
                    "matched measured cohorts: descriptive comparison permitted; causal claims require controlled evidence"
                    if verified_delta is None or verified_delta >= 0
                    else claims_reason
                ),
            }
        comparison = {
            **cand_metrics,
            "matched": matched,
            "confounded": confounded,
            "uncomparable": uncomparable,
            "warnings": warnings,
            "delta": delta,
            "marginal": marginal,
            "claims": claims,
        }
        comparisons.append(comparison)
        candidate_metrics_list.append(cand_metrics)

    point_list = [_point_from_analysis(baseline_analysis, baseline_id, "baseline")]
    for candidate_id, analysis in zip(candidate_ids, candidate_analyses):
        point_list.append(_point_from_analysis(analysis, candidate_id, "candidate"))
    point_map = {point["id"]: point for point in point_list}
    frontier = _frontier(point_list)
    selected_profiles = profiles
    built_profiles = _build_profiles(
        point_map,
        baseline_id,
        selected_profiles=selected_profiles,
        weights=weights,
        budget_cap=budget_cap,
        min_quality_gain=min_quality_gain,
    )
    proposals = _build_proposals(
        origin=origin,
        baseline_analysis=baseline_analysis,
        baseline_id=baseline_id,
        baseline_metrics=baseline_metrics,
        comparisons=comparisons,
        candidates=candidate_analyses,
    )
    limitations = [
        *baseline_analysis["limitations"],
        "Marginal tokens/spend per additional verified outcome require matched cohorts with equal task_scope, baseline, model_profile, quality_bar, and outcomes; otherwise status is confounded or uncomparable and values are null.",
        "Confounded or uncomparable comparisons set causal_claims_allowed=false and savings_claim=null; synthetic labeled scenarios never emit measured-evidence or causal claims.",
        "Pareto frontier is descriptive over supplied configurations; points with incomplete usage/cost/outcomes are unrankable.",
        "Distribution uncertainty uses deterministic bootstrap median CIs for n>=5; smaller samples report a warning instead.",
    ]
    if origin == "synthetic":
        limitations.append(
            "This comparison is a labeled synthetic scenario and must not be reported as personal measured evidence."
        )
    return {
        "schema_version": "hoa.mirror.compare.v1",
        "data_origin": origin,
        "token_schema": TOKEN_SCHEMA,
        "cohorts": {
            "baseline": baseline_analysis,
            "candidates": candidate_analyses,
        },
        "before_after": {
            "baseline": baseline_metrics,
            "candidates": comparisons,
        },
        "frontier": frontier,
        "profiles": built_profiles,
        "proposals": proposals,
        "limitations": limitations,
    }
