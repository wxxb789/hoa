"""Build a proposal from explicitly selected profile evidence and user-authored text."""

import argparse
import json


def run_proposal(args: argparse.Namespace) -> int:
    from .proposals import validate_proposal
    from .recurrence import read_recurrence_profile

    evidence = read_recurrence_profile(
        args.profile, args.signal, signal_kind=args.signal_kind, require_signal=True
    )
    record = {
        "schema_version": "hoa.proposal.v1",
        "proposal_id": args.id,
        "title": args.title,
        "rationale": args.rationale,
        "target_skill": args.target_skill,
        "target_section": args.target_section,
        "proposed_markdown": args.markdown.read_text(encoding="utf-8"),
        "positive_examples": [
            {"prompt": prompt, "expected_match": True} for prompt in args.example
        ],
        "hard_negatives": [
            {"prompt": prompt, "expected_match": False} for prompt in args.hard_negative
        ],
        "evidence_refs": evidence["evidence_refs"],
        "signal_id": evidence["signal"],
        "signal_kind": evidence["signal_kind"],
        "data_origin": evidence["data_origin"],
        "weakens_gate": False,
        "action": args.action,
    }
    if args.target_markdown is not None:
        record["target_markdown"] = args.target_markdown.read_text(encoding="utf-8")
    validate_proposal(record, expected_origin=evidence["data_origin"])
    print(json.dumps(record, indent=2, ensure_ascii=False))
    return 0
