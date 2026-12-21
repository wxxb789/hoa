"""Compare recorded ablations on the same tasks using the three-way Mirror adapter.

Each run supplies the cohort and observations accepted by three_way_eval, a
``configuration`` with versioned IDs for rules, skills and workflows, and a
``reviewer_count`` of 0, 1 or 2. Each observation additionally records an
``implementer_id`` and ``reviewer_ids`` (stable participant IDs, not run IDs).
The caller explicitly names each contrast's baseline, candidate and factor.
Reported deltas are candidate minus baseline; even matched contrasts are
observational, not proof of a causal effect.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from hoa_cli.mirror.rates import RateTable, load_rate_table

from evals.three_way_eval import (
    _compare_validated_runs,
    _validate_comparison_inputs,
    load_json_object,
    prepare_run,
    task_index,
)

FACTORS = ("rules", "skills", "workflows", "reviewer_count")


def _identifier(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value.isprintable()
        and value == value.strip()
    )


def _configuration(name: str, run: dict) -> tuple[dict, dict]:
    config = run.get("configuration")
    if not isinstance(config, dict) or config.keys() != set(FACTORS):
        raise ValueError(
            f"{name}: configuration must declare exactly {', '.join(FACTORS)}"
        )
    for factor in FACTORS[:-1]:
        if not _identifier(config[factor]):
            raise ValueError(f"{name}: {factor} requires a versioned configuration ID")
    count = config["reviewer_count"]
    if type(count) is not int or count not in (0, 1, 2):
        raise ValueError(f"{name}: reviewer_count must be 0, 1 or 2")

    participants = {}
    for row in run["observations"]:
        task = row["task_id"]
        implementer = row.get("implementer_id")
        reviewers = row.get("reviewer_ids")
        if (
            not _identifier(implementer)
            or not isinstance(reviewers, list)
            or len(reviewers) != count
            or not all(_identifier(person) for person in reviewers)
        ):
            raise ValueError(
                f"{name}/{task}: expected {count} distinct reviewers independent of the implementer"
            )
        author = implementer.casefold()
        distinct = {person.casefold() for person in reviewers}
        if len(distinct) != count or author in distinct:
            raise ValueError(
                f"{name}/{task}: expected {count} distinct reviewers independent of the implementer"
            )
        participants[task] = author, distinct
    return config, participants


def _confounders(
    baseline: tuple[dict, dict], candidate: tuple[dict, dict], factor: str
) -> list[dict]:
    before, before_people = baseline
    after, after_people = candidate
    reasons = [
        {
            "code": "confounded",
            "field": key,
            "reason": f"non-ablated factor {key} also changed",
        }
        for key in FACTORS
        if key != factor and before[key] != after[key]
    ]
    for task in sorted(before_people.keys() & after_people.keys()):
        before_author, before_reviewers = before_people[task]
        after_author, after_reviewers = after_people[task]
        reviewers_match = (
            before_reviewers <= after_reviewers or after_reviewers <= before_reviewers
            if factor == "reviewer_count"
            else before_reviewers == after_reviewers
        )
        if before_author != after_author or not reviewers_match:
            reasons.append(
                {
                    "code": "confounded",
                    "field": "participants",
                    "task_id": task,
                    "reason": "implementer or retained reviewers changed",
                }
            )
    return reasons


def evaluate_ablation(
    spec: dict,
    runs: dict,
    table: RateTable,
    *,
    contrasts: list[dict],
    evidence_kind: str,
    root: Path = Path("."),
) -> dict:
    """Score explicitly paired, single-factor contrasts; unknown metrics stay null."""
    tasks = task_index(spec)
    if not isinstance(contrasts, list) or not contrasts or not isinstance(runs, dict):
        raise ValueError("ablation requires runs and a nonempty list of contrasts")
    by_baseline = defaultdict(dict)
    pairs = []
    for row in contrasts:
        if not isinstance(row, dict):
            raise ValueError("contrast must name baseline, candidate and factor")
        baseline, candidate, factor = (
            row.get(key) for key in ("baseline", "candidate", "factor")
        )
        if (
            not _identifier(baseline)
            or not _identifier(candidate)
            or baseline == candidate
            or baseline not in runs
            or candidate not in runs
            or factor not in FACTORS
        ):
            raise ValueError(f"invalid ablation contrast: {row!r}")
        if candidate in by_baseline[baseline]:
            raise ValueError(f"duplicate contrast: {baseline!r} to {candidate!r}")
        by_baseline[baseline][candidate] = factor
        pairs.append((baseline, candidate))

    prepared, configs = {}, {}
    for name in dict.fromkeys(name for pair in pairs for name in pair):
        prepared[name] = prepare_run(name, runs[name], tasks, evidence_kind, root)
        configs[name] = _configuration(name, runs[name])
    _validate_comparison_inputs(prepared.values(), evidence_kind)

    by_pair = {}
    for baseline, candidates in by_baseline.items():
        for candidate, factor in candidates.items():
            if configs[baseline][0][factor] == configs[candidate][0][factor]:
                raise ValueError(
                    f"{baseline!r} to {candidate!r}: {factor} did not change"
                )
        comparisons = _compare_validated_runs(
            prepared[baseline],
            [prepared[name] for name in candidates],
            table,
            evidence_kind,
        )
        for candidate, comparison in zip(candidates, comparisons, strict=True):
            factor = candidates[candidate]
            reasons = _confounders(configs[baseline], configs[candidate], factor)
            if reasons:
                comparison["comparability"] = "confounded"
                comparison["warnings"] = [*comparison["warnings"], *reasons]
                comparison["claims"] = {
                    "causal_claims_allowed": False,
                    "savings_claim": None,
                    "reason": reasons[0]["reason"],
                }
            matched = comparison["comparability"] == "comparable"
            delta = comparison.pop("delta")
            by_pair[baseline, candidate] = {
                **comparison,
                "factor": factor,
                "baseline_value": configs[baseline][0][factor],
                "candidate_value": configs[candidate][0][factor],
                "interpretation": "matched_observational"
                if matched
                else f"non_causal_{comparison['comparability']}",
                "descriptive_delta": delta,
                "marginal_delta": {
                    key: delta[key] if matched else None
                    for key in (
                        "accepted_results",
                        "verified_outcomes",
                        "unique_defects_by_severity",
                        "total_tokens",
                        "cost_total_usd",
                        "wall_seconds",
                        "human_seconds",
                        "follow_up_edit_seconds",
                    )
                },
            }
    return {
        "schema_version": "hoa.evals.ablation.v1",
        "evidence_kind": evidence_kind,
        "comparisons": [by_pair[pair] for pair in pairs],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument(
        "--runs", required=True, type=Path, help="JSON object with runs and contrasts"
    )
    parser.add_argument("--rates", required=True, type=Path)
    parser.add_argument(
        "--root",
        type=Path,
        help="base directory for cohort paths (default: runs file directory)",
    )
    parser.add_argument(
        "--evidence-kind",
        required=True,
        choices=("synthetic_fixture", "measured_public_pinned"),
    )
    args = parser.parse_args(argv)
    try:
        bundle = load_json_object(args.runs)
        report = evaluate_ablation(
            load_json_object(args.spec),
            bundle.get("runs"),
            load_rate_table(args.rates),
            contrasts=bundle.get("contrasts"),
            evidence_kind=args.evidence_kind,
            root=args.root if args.root is not None else args.runs.parent,
        )
    except (ValueError, OSError) as exc:
        parser.exit(2, f"ablation_eval: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
