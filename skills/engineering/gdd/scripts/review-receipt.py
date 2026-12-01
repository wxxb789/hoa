#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Validate one fresh pi session receipt against explicit lane identity/transport.

All identity/transport inputs are required flags; no model-name inference or defaults.
Use a new per-round session directory. Stdout is the verified identity JSON, not a report.
"""
import argparse
import json
from pathlib import Path
import sys

from machine_review import (
    EvidenceError, RECEIPT_FORMATS, load_receipt_records, validate_route_receipt,
)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--session-dir', type=Path, required=True)
    p.add_argument('--route', choices=RECEIPT_FORMATS, default='pi',
                   help='session receipt schema (default: pi)')
    p.add_argument('--provider', required=True)
    p.add_argument('--model', required=True)
    p.add_argument('--transport', choices=('responses', 'other'), default=None,
                   help='required for --route pi')
    p.add_argument('--api-id', action='append', default=None,
                   help='permitted actual API ID (required for --route pi; repeat for multiple)')
    a = p.parse_args(argv)
    try:
        if a.route == 'pi' and (not a.transport or not a.api_id):
            raise EvidenceError('--transport and --api-id are required for --route pi')
        session_file, records = load_receipt_records(a.session_dir)
        identity = validate_route_receipt(
            records, a.route, a.provider, a.model, transport=a.transport, api_ids=a.api_id
        )
        identity['session_file'] = str(session_file)
        print(json.dumps(identity, sort_keys=True))
    except (OSError, ValueError, RecursionError) as exc:
        p.error(str(exc))
    return 0


if __name__ == '__main__':
    sys.exit(main())
