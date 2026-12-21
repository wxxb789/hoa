"""CLI for offline Mirror profile and triage evidence."""

from __future__ import annotations

import argparse
import json


def run_profile(args: argparse.Namespace) -> int:
    from .profile import build_profile
    from .profile_sources import read_evidence
    from .rates import load_rate_table, resolve_rates_path

    table = load_rate_table(resolve_rates_path(args.rates_file))
    evidence, origin = read_evidence(
        {
            "session": args.session,
            "gdd-ledger": args.gdd_ledger,
            "review-receipt": args.review_receipt,
            "digest": args.digest,
        },
        args.data_origin,
        table,
    )
    is_triage = args.command == "triage"
    report = build_profile(evidence, origin, table, triage=is_triage)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        _print_text(report, triage=is_triage)
    return 0


def _print_text(report: dict, *, triage: bool) -> None:
    print(
        f"Mirror {'triage' if triage else 'profile'} ({report['data_origin']}) · {len(report['sources'])} local sources"
    )
    if triage:
        details = report["triage"]
        print(
            " · ".join(
                f"{state}: {count}" for state, count in details["counts"].items()
            )
        )
        for item in details["items"]:
            locator = item["evidence_refs"][0]["ref"]
            print(f"- {item['state']}: {item['id']} — {item['rationale']} [{locator}]")
        if not details["items"]:
            print("No actionable evidence; do not proceed from this report alone.")
        return
    proof = report["proof"]
    for kind, tax in proof["context_tax"].items():
        ratio = tax["ratio"]
        value = "unknown" if ratio is None else f"{ratio:.1%}"
        print(
            f"Context tax ({kind}): {value} ({tax['paired_sessions']}/{tax['eligible_sessions']} sessions paired)"
        )

    def measurement(metric: dict) -> str:
        value = metric["total"]
        return (
            f"{value:g}"
            if value is not None
            else f"unknown ({metric['observed']}/{metric['eligible']} recorded)"
        )

    for label, rounds in proof["review_rounds"].items():
        if rounds["rounds"]:
            print(
                f"Review round {label}: {measurement(rounds['independent_findings'])} independent findings; "
                f"{measurement(rounds['tokens'])} tokens; USD {measurement(rounds['spend_usd'])}"
            )
    print(
        "Time (seconds): "
        + ", ".join(
            f"{label.removesuffix('_seconds')} {measurement(value)}"
            for label, value in proof["time"].items()
        )
    )
    for label in ("first_pass_accepted", "not_first_pass_accepted"):
        rework = proof["rework"][label]
        if rework["sessions"]:
            print(
                f"Rework ({label}): {measurement(rework['tokens'])} tokens; {measurement(rework['turns'])} turns"
            )
    population = len(proof["recurrence"]["population"])
    print(
        f"Recurrence: {population} complete sessions"
        if population
        else "Recurrence: unknown (no complete session population)"
    )
    print(f"Matched Pareto cohorts: {len(proof['pareto']['cohorts'])}")
    if report["recommendations"]:
        print("Advisory recommendations (not proof):")
    for item in report["recommendations"]:
        print(f"- {item['kind']}: {item['signal_id']} — {item['rationale']}")
