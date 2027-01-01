#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Generate a PR comment from a real completed UTF-8 machine-review report.

Usage:
  uv run review-evidence.py --report REPORT --head FULL_SHA --model MODEL_ID \
      --provider PROVIDER_ID --findings false --blocking-findings false --output COMMENT

All provenance/findings inputs are explicit flags, with no environment or model
fallbacks. --marker defaults to machine-review-state:v1; --output defaults to
stdout. Does not invoke a reviewer, post a comment, or grant merge permission.
Exit 0: comment generated; 2: usage, evidence, or file error.
"""

import argparse
from pathlib import Path
import sys

from machine_review import (
    DEFAULT_MARKER, EvidenceError, RECEIPT_FORMATS, evidence_comment,
    load_receipt_records, make_evidence, validate_route_receipt,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True, help="completed UTF-8 report file")
    parser.add_argument("--head", required=True, help="exact full 40-hex reviewed PR head SHA")
    parser.add_argument("--model", required=True, help="operator-selected model identifier (no default)")
    parser.add_argument("--provider", required=True, help="configured provider identifier (no default)")
    parser.add_argument("--findings", choices=("true", "false"), required=True,
                        help="explicit report verdict; true records any finding for provenance")
    parser.add_argument("--blocking-findings", choices=("true", "false"), required=True,
                        help="explicit verdict for unresolved P0/P1 findings; true blocks merge")
    parser.add_argument("--marker", default=DEFAULT_MARKER, help="marker token (default: %(default)s)")
    parser.add_argument("--output", type=Path, help="comment file (default: UTF-8 stdout)")
    parser.add_argument("--session-dir", type=Path, default=None,
                        help="optional per-round receipt directory; validates runtime receipt before emitting comment")
    parser.add_argument("--route", choices=RECEIPT_FORMATS, default="pi",
                        help="receipt format when --session-dir is supplied (default: pi)")
    parser.add_argument("--transport", choices=("responses", "other"), default=None,
                        help="lane transport (required with --session-dir --route pi)")
    parser.add_argument("--api-id", action="append", default=None,
                        help="permitted actual API ID (required with --session-dir --route pi)")
    parser.add_argument("--exclude-model", action="append", default=None,
                        help="reject evidence if reviewer model matches this author model (enforces independence)")
    args = parser.parse_args(argv)
    try:
        if args.output is not None and args.output.resolve() == args.report.resolve():
            raise EvidenceError("output must not overwrite the report")
        if args.session_dir is not None:
            if args.route == "pi" and (not args.transport or not args.api_id):
                raise EvidenceError("--transport and --api-id are required when validating a pi receipt")
            _, records = load_receipt_records(args.session_dir)
            identity = validate_route_receipt(
                records, args.route, args.provider, args.model,
                transport=args.transport, api_ids=args.api_id,
            )
            observed = identity.get("model")
        else:
            observed = args.model
        excluded = {m.strip() for m in (args.exclude_model or []) if m and m.strip()}
        if observed in excluded:
            raise EvidenceError(f"reviewer model {observed!r} matches excluded author model")
        evidence = make_evidence(args.report.read_bytes(), args.head, args.model,
                                 args.provider, args.findings == "true",
                                 args.blocking_findings == "true")
        comment = evidence_comment(evidence, args.marker).encode("utf-8")
        if args.output is None:
            sys.stdout.buffer.write(comment)
        else:
            args.output.write_bytes(comment)
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
