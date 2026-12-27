"""Export sanitized outcomes and incremental reflection snapshots."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
import csv
from datetime import UTC, datetime
import io
import json
from pathlib import Path
import re

from ..history.gdd_artifacts import MACHINE_REVIEW_MARKER
from ..io import (
    STRICT_JSON,
    atomic_write_bytes,
    canonical_json_bytes,
    loads_strict_json,
    sha256_canonical_json,
)
from .judge import is_marked_local


def _digest(*parts: object) -> str:
    return sha256_canonical_json(parts)


_SCOPES = {"local_only", "cloud_safe"}
_STAGES = {
    "setup",
    "contract",
    "implement",
    "verify",
    "simplify",
    "apply",
    "review",
    "fix",
    "commit",
    "gates",
    "pr",
    "babysit",
    "merge",
    "done",
    "blocked",
}
_FEEDBACK = {"accepted", "rejected", "done", "deferred", "rolled_back"}
_VERDICTS = {"MERGE-OK", "MERGE-QUEUED", "BLOCKED"}
_REVIEW_STATUSES = {"completed", "pending", "in_progress", "failed", "skipped"}
_REVIEW_FACTS = (
    "has_any_findings",
    "has_blocking_findings",
    "pass",
    "head_match",
    "report_valid",
)
_REVIEW_PAYLOAD_FIELDS = {
    "code_review",
    "status",
    "findings",
    "verdict",
    "checks",
    *_REVIEW_FACTS,
}
_REVIEW_RECEIPT_FIELDS = _REVIEW_PAYLOAD_FIELDS | {
    "report_sha256",
    "commit_sha",
    "body",
}
_OUTCOME_SCHEMA = "hoa.outcomes.v1"
_HASH = re.compile(r"[0-9a-f]{64}")


def _scope(value: object, parent: str | None = None) -> str | None:
    if value is None:
        return parent
    scope = value.replace("-", "_") if isinstance(value, str) else ""
    if scope not in _SCOPES:
        raise ValueError("privacy_scope must be local_only or cloud_safe")
    return "local_only" if parent == "local_only" else scope


def _record_scope(
    row: dict, parent: str | None, *, children: str | None = None
) -> str | None:
    scope = _scope(row.get("privacy_scope"), parent)
    if scope == "local_only":
        return scope
    envelope = (
        row
        if children is None
        else {key: value for key, value in row.items() if key != children}
    )
    return "local_only" if is_marked_local(envelope) else scope


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _objects(value: object) -> list[dict]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("outcome source records must be objects")
    return value


def _ledger_rows(text: str) -> list[dict]:
    table = csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    header = table.fieldnames
    if header is None:
        return []
    if len(set(header)) != len(header) or not {"repo", "goal", "stage"} <= set(header):
        raise ValueError("GDD ledger requires repo, goal and stage TSV columns")
    rows = list(table)
    if any(None in row for row in rows):
        raise ValueError("GDD ledger row contains unexpected TSV cells")
    return rows


def _marker_review(text: str) -> dict:
    prefix, _, tail = text.partition(MACHINE_REVIEW_MARKER)
    tail = tail.lstrip()
    value, end = STRICT_JSON.raw_decode(tail)
    suffix = tail[end:].lstrip()
    valid_end = (
        suffix.startswith("-->") if prefix.rstrip().endswith("<!--") else not suffix
    )
    if not isinstance(value, dict) or not valid_end:
        raise ValueError("invalid machine review marker payload")
    return value


def _review_comment(row: dict, parent: str | None) -> tuple[dict, str | None]:
    body = row.get("body")
    if (
        not isinstance(body, str)
        or MACHINE_REVIEW_MARKER not in body
        or not _REVIEW_PAYLOAD_FIELDS.isdisjoint(row)
    ):
        return row, parent
    marker = _marker_review(body)
    scope = _record_scope(marker, _record_scope(row, parent))
    record = {**marker, **row}
    if not (record.get("timestamp") or record.get("ts") or record.get("date")):
        record["timestamp"] = record.get("updated_at") or record.get("created_at")
    return record, scope


def _load_source(kind: str, path: Path) -> list[tuple[dict, str | None]]:
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        return []
    first = text.lstrip()
    if kind == "ledger" and (
        path.suffix.lower() == ".tsv" or not first.startswith(("{", "["))
    ):
        return [(row, None) for row in _ledger_rows(text)]
    try:
        value = loads_strict_json(text)
    except json.JSONDecodeError:
        try:
            value = [
                loads_strict_json(line) for line in text.splitlines() if line.strip()
            ]
        except json.JSONDecodeError:
            if kind != "review" or MACHINE_REVIEW_MARKER not in text:
                raise
            return [(_marker_review(text), None)]
    top = [value] if isinstance(value, dict) else _objects(value)
    keys = {
        "ledger": ("records", "rows"),
        "review": ("records", "reviews", "comments"),
        "decision": ("records", "decisions"),
    }[kind]
    rows = []
    for row in top:
        if (
            kind == "review"
            and "comments" in row
            and not _REVIEW_RECEIPT_FIELDS.isdisjoint(row)
        ):
            key = None
        else:
            key = next((name for name in keys if name in row), None)
        scope = _record_scope(row, None, children=key) if key is not None else None
        items = _objects(row[key]) if key is not None else (row,)
        for item in items:
            item, item_scope = (
                _review_comment(item, scope) if kind == "review" else (item, scope)
            )
            if key in {"records", "reviews", "comments"}:
                nested = _object(item.get("code_review")) if kind == "review" else {}
                for field in ("repo", "pr"):
                    if field in row and field not in item and field not in nested:
                        item[field] = row[field]
            rows.append((item, item_scope))
    return rows


def _date(value: object) -> str | None:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


def _count(value: object) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,15}", value):
        value = int(value)
    return value if type(value) is int and value >= 0 else None


def _enum(value: object, options: set[str]) -> str | None:
    return value if isinstance(value, str) and value in options else None


def _bool_facts(row: dict, *keys: str) -> dict:
    return {key: row[key] for key in keys if type(row.get(key)) is bool}


def _counts(row: dict, *keys: str) -> dict:
    return {key: value for key in keys if (value := _count(row.get(key))) is not None}


def _needs_review(part: dict) -> bool:
    blocking = part.get("has_blocking_findings")
    if type(blocking) is bool:
        return blocking
    # Legacy evidence without a severity verdict keeps findings blocking.
    return part.get("has_any_findings") is True


def _evidence(kind: str, row: dict, parent: str | None, path: Path) -> dict:
    scope = _record_scope(row, parent)
    recorded_at = row.get("timestamp") or row.get("ts") or row.get("date")
    if kind == "ledger":
        status = _enum(row.get("stage"), _STAGES)
        repo, goal = row.get("repo"), row.get("goal")
        if status is None or not all(
            isinstance(field, str) and field.strip() not in {"", "-"}
            for field in (repo, goal)
        ):
            raise ValueError("GDD outcome requires repo, goal and a recognized stage")
        source, category = "gdd", "delivery_stage"
        subject = _digest(source, repo.strip(), goal.strip())
        revision = _digest(row.get("base_sha"), row.get("head_sha"))
        facts = {
            "stage": status,
            **_counts(row, "pr", "rounds_simplify", "rounds_review"),
        }
    elif kind == "decision":
        status = _enum(row.get("decision"), _FEEDBACK)
        if (
            status is None
            or not isinstance(row.get("id"), str)
            or not row["id"].strip()
        ):
            raise ValueError("user outcome requires id and a recognized decision")
        source, category = "user-feedback", "user_decision"
        subject = _digest(source, row["id"].strip())
        revision = _digest(row.get("evidence_hash"))
        facts = {"decision": status}
    elif "code_review" not in row and ("verdict" in row or "checks" in row):
        scope = scope or "local_only"
        status = _enum(row.get("verdict"), _VERDICTS)
        source, category = "pr-merge-check", "merge_receipt"
        pr = _count(row.get("pr"))
        if not pr or ("verdict" in row and status is None):
            raise ValueError(
                "PR merge outcome requires a positive PR number and a recognized verdict when present"
            )
        subject = _digest(source, row.get("repo"), pr)
        head = _object(row.get("head"))
        revision = _digest(head.get("remote") or row.get("commit_sha"))
        facts = {"verdict": status, "pr": pr}
        for key in ("checks", "gates", "review", "threads", "head"):
            part = _object(row.get(key))
            if part:
                scope = _record_scope(part, scope)
                normalized = {
                    **_bool_facts(
                        part,
                        "pass",
                        "match",
                        "head_match",
                        "has_any_findings",
                        "has_blocking_findings",
                        "report_valid",
                    ),
                    **_counts(
                        part, "total", "ok", "pending", "failing", "unresolved", "rc"
                    ),
                }
                if normalized:
                    facts[key] = normalized
        if status is None and len(facts) == 2:
            raise ValueError(
                "PR merge outcome requires a verdict or normalized gate facts"
            )
        if not recorded_at:
            recorded_at = _object(row.get("gates")).get("ts")
    else:
        nested = _object(row.get("code_review"))
        if nested:
            scope = _record_scope(nested, scope)
        review = nested or row
        status = _enum(review.get("status"), _REVIEW_STATUSES)
        source, category = "machine-review", "review_receipt"
        commit, report_hash = review.get("commit_sha"), review.get("report_sha256")
        if commit and report_hash:
            subject = _digest(source, commit)
        else:
            repo = next(
                (
                    value.strip()
                    for item in (row, review)
                    if isinstance(value := item.get("repo"), str) and value.strip()
                ),
                None,
            )
            pr = _count(row.get("pr")) or _count(review.get("pr"))
            identity = (repo, pr) if repo and pr else (repo, pr, str(path.resolve()))
            subject = _digest(source, commit, identity)
        revision = _digest(report_hash)
        facts = {"status": status, **_bool_facts(review, *_REVIEW_FACTS)}
        if status is None and len(facts) == 1:
            raise ValueError(
                "machine review outcome requires status or normalized review facts"
            )
    timestamp = _date(recorded_at)
    scope = scope or "local_only"
    origin = _digest(category, subject, revision, facts, timestamp)
    evidence = {
        "id": origin,
        "origin_fingerprint": origin,
        "subject_id": subject,
        "source": source,
        "agent": source,
        "project": "hoa-outcomes",
        "session_id": subject,
        "timestamp": timestamp,
        "dur_min": None,
        "role_or_type": category,
        "text_or_summary": f"{category}: {status or 'unclassified'}",
        "status_or_confidence": "available",
        "privacy_scope": scope,
        "evidence": facts,
        "advisory_only": True,
    }
    sections = (
        facts,
        *(
            _object(facts.get(key))
            for key in ("checks", "gates", "review", "threads", "head")
        ),
    )
    if status in {"blocked", "BLOCKED", "failed", "rolled_back"} or any(
        _needs_review(part)
        or part.get("pass") is False
        or part.get("match") is False
        or (part.get("rc") or 0) > 0
        for part in sections
    ):
        evidence["recommendation"] = {
            "action": "review_evidence",
            "evidence_id": origin,
            "reversible": True,
            "weakens_gate": False,
        }
    return evidence


def _prior_ids(path: Path | None, scope: str) -> set[str]:
    if path is None:
        return set()
    prior = loads_strict_json(path.read_text(encoding="utf-8-sig"))
    previous_scope = None
    if isinstance(prior, dict):
        previous_scope = _record_scope(prior, None)
        prior = prior.get("evidence_ids", prior.get("records"))
    if scope == "cloud_safe" and previous_scope != "cloud_safe":
        raise ValueError("cloud_safe export requires a cloud_safe snapshot for --since")
    if not isinstance(prior, list):
        raise ValueError(
            "since must be a snapshot manifest or a list of outcome identifiers"
        )
    ids = set()
    for entry in prior:
        identifier = (
            entry.get("origin_fingerprint") if isinstance(entry, dict) else entry
        )
        if not isinstance(identifier, str) or not _HASH.fullmatch(identifier):
            raise ValueError("since contains an invalid evidence identifier")
        ids.add(identifier)
    return ids


def _aliases(left: Path, right: Path) -> bool:
    return left.resolve() == right.resolve() or (
        left.exists() and right.exists() and left.samefile(right)
    )


def _located(rows: list[dict], path: Path, first_line: int) -> list[dict]:
    return [
        {**row, "locator": {"file": path.name, "line": number}}
        for number, row in enumerate(rows, first_line)
    ]


def _snapshot(path: Path, rows: list[dict], ids: set[str], scope: str) -> bytes:
    counts = Counter(row["agent"] for row in rows)
    dates = [row["timestamp"][:10] for row in rows if row["timestamp"] is not None]
    manifest = {
        "generated_at": datetime.now(UTC).isoformat(),
        "time_window": {
            "from": min(dates, default=None),
            "to": max(dates, default=None),
        },
        "sources": [
            {
                "agent": source,
                "status": "available",
                "path_probed": path.name,
                "record_count": count,
                "note": "",
            }
            for source, count in sorted(counts.items())
        ],
    }
    header = {
        "schema_version": _OUTCOME_SCHEMA,
        "privacy_scope": scope,
        "advisory_only": True,
        "coverage_manifest": manifest,
        "evidence_ids": sorted(ids),
        "recommendations": [
            row["recommendation"] for row in rows if "recommendation" in row
        ],
    }
    # Each record sits on a known line in the sanitized artifact, where hoa-retro can resolve it.
    return (
        b'{"records":[\n'
        + b",\n".join(canonical_json_bytes(row) for row in _located(rows, path, 2))
        + b"\n],"
        + canonical_json_bytes(header)[1:]
        + b"\n"
    )


def export_outcomes(
    *,
    ledgers: Sequence[Path],
    reviews: Sequence[Path],
    decisions: Sequence[Path],
    output: Path,
    snapshot: Path | None = None,
    since: Path | None = None,
    privacy_scope: str = "local_only",
) -> dict:
    """Export full canonical JSONL and, optionally, a new-evidence-only hoa-retro bundle."""
    scope = _scope(privacy_scope) or "local_only"
    sources = [
        (kind, path)
        for kind, paths in (
            ("ledger", ledgers),
            ("review", reviews),
            ("decision", decisions),
        )
        for path in paths
    ]
    if not sources:
        raise ValueError(
            "supply at least one outcome source: --ledger, --review, or --decisions"
        )
    for target in (output, snapshot):
        if target is not None and any(_aliases(target, path) for _, path in sources):
            raise ValueError(
                "outcome output and snapshot must not alias an input source"
            )
    if snapshot is not None and _aliases(output, snapshot):
        raise ValueError("outcome output and snapshot must be distinct files")
    if since is not None:
        if _aliases(output, since) or (
            snapshot is not None and _aliases(snapshot, since)
        ):
            raise ValueError("outcome destination must not alias the prior snapshot")
        if snapshot is None:
            raise ValueError("since requires a snapshot destination")
    prior = _prior_ids(since, scope)
    evidence: dict[str, dict] = {}
    for kind, path in sources:
        for row, parent in _load_source(kind, path):
            record = _evidence(kind, row, parent, path)
            if record["privacy_scope"] == "local_only":
                evidence[record["id"]] = record
            else:
                evidence.setdefault(record["id"], record)
    if scope == "cloud_safe":
        restricted = {
            key
            for key, record in evidence.items()
            if record["privacy_scope"] == "local_only"
        }
        prior.difference_update(restricted)
    else:
        restricted = set()
    rows = [evidence[key] for key in sorted(evidence.keys() - restricted)]
    incremental = [row for row in rows if row["id"] not in prior]
    output_bytes = b"".join(
        canonical_json_bytes(row) + b"\n" for row in _located(rows, output, 1)
    )
    bundle = (
        _snapshot(snapshot, incremental, prior | {row["id"] for row in rows}, scope)
        if snapshot is not None
        else None
    )
    atomic_write_bytes(output, output_bytes)
    if snapshot is not None and bundle is not None:
        atomic_write_bytes(snapshot, bundle)
    return {
        "schema_version": _OUTCOME_SCHEMA,
        "advisory_only": True,
        "privacy_scope": scope,
        "output": str(output),
        "snapshot": str(snapshot) if snapshot is not None else None,
        "record_count": len(rows),
        "snapshot_record_count": len(incremental) if snapshot is not None else None,
    }
