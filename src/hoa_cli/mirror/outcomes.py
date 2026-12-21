"""Verified outcome records: validation, deduplication, and aggregation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

SEVERITIES = ("critical", "high", "medium", "low")
SEVERITY_RANK = {severity: index for index, severity in enumerate(SEVERITIES)}


@dataclass(frozen=True, slots=True)
class OutcomeRecord:
    task_id: str
    accepted: bool
    findings: tuple[dict, ...]
    regressions: int
    first_pass: bool
    rework_count: int
    human_interventions: int
    data_origin: str | None = None


def _require_int(row: dict, field: str, loc: str) -> int:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{loc}: '{field}' must be a non-negative integer")
    return value


def _normalize_findings(raw: object, loc: str) -> tuple[dict, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"{loc}: 'findings' must be a list")
    unique: dict[str, dict] = {}
    for index, item in enumerate(raw):
        floc = f"{loc}: findings[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{floc}: must be an object")
        defect_id = item.get("defect_id")
        if not isinstance(defect_id, str) or not defect_id.strip():
            raise ValueError(f"{floc}: 'defect_id' must be a non-empty string")
        severity = item.get("severity")
        if severity not in SEVERITIES:
            raise ValueError(
                f"{floc}: 'severity' must be one of {', '.join(SEVERITIES)}, got {severity!r}"
            )
        confirmed = item.get("confirmed")
        if not isinstance(confirmed, bool):
            raise ValueError(f"{floc}: 'confirmed' must be a boolean")
        key = defect_id.strip()
        existing = unique.get(key)
        # Deduplicate by defect_id, retaining the highest severity; unconfirmed reports never count.
        if (
            existing is None
            or (confirmed and not existing["confirmed"])
            or (
                confirmed == existing["confirmed"]
                and SEVERITY_RANK[severity] < SEVERITY_RANK[existing["severity"]]
            )
        ):
            unique[key] = {
                "defect_id": key,
                "severity": severity,
                "confirmed": confirmed,
            }
    return tuple(unique[key] for key in sorted(unique))


def _regressions(raw: object, loc: str) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"{loc}: 'regressions' must be an integer or list")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError(f"{loc}: 'regressions' must be non-negative")
        return raw
    if isinstance(raw, list):
        normalized: set[str] = set()
        for index, item in enumerate(raw):
            if not isinstance(item, (str, int)) or isinstance(item, bool):
                raise ValueError(
                    f"{loc}: regressions[{index}] must be a non-empty string or integer"
                )
            text = str(item).strip()
            if not text:
                raise ValueError(f"{loc}: regressions[{index}] must be non-empty")
            normalized.add(text)
        return len(normalized)
    raise ValueError(f"{loc}: 'regressions' must be an integer or list")


def outcome_from_row(row: dict, loc: str) -> OutcomeRecord:
    task_id = row.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError(f"{loc}: 'task_id' must be a non-empty string")
    required = (
        "accepted",
        "findings",
        "regressions",
        "first_pass",
        "rework_count",
        "human_interventions",
    )
    missing = [field for field in required if field not in row]
    if missing:
        raise ValueError(f"{loc}: missing required field(s): {', '.join(missing)}")
    if not isinstance(row["accepted"], bool):
        raise ValueError(f"{loc}: 'accepted' must be a boolean")
    if not isinstance(row["first_pass"], bool):
        raise ValueError(f"{loc}: 'first_pass' must be a boolean")
    origin = row.get("data_origin")
    if origin is not None and origin not in ("measured", "synthetic"):
        raise ValueError(f"{loc}: 'data_origin' must be 'measured' or 'synthetic'")
    return OutcomeRecord(
        task_id=task_id.strip(),
        accepted=row["accepted"],
        findings=_normalize_findings(row["findings"], loc),
        regressions=_regressions(row["regressions"], loc),
        first_pass=row["first_pass"],
        rework_count=_require_int(row, "rework_count", loc),
        human_interventions=_require_int(row, "human_interventions", loc),
        data_origin=origin,
    )


def load_outcomes(path: Path) -> tuple[dict[str, OutcomeRecord], str | None]:
    if not path.is_file():
        raise FileNotFoundError(f"outcomes file not found: {path}")
    outcomes: dict[str, OutcomeRecord] = {}
    origins: set[str] = set()
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            loc = f"{path}:{line_number}"
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{loc}: invalid JSON: {exc.msg}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{loc}: expected a JSON object")
            record = outcome_from_row(row, loc)
            if record.task_id in outcomes:
                raise ValueError(f"{loc}: duplicate outcome task_id {record.task_id!r}")
            if record.data_origin:
                origins.add(record.data_origin)
            outcomes[record.task_id] = record
    if len(origins) > 1:
        raise ValueError(
            f"{path}: conflicting data_origin values: {', '.join(sorted(origins))}"
        )
    return outcomes, next(iter(origins)) if origins else None


def outcome_summary(record: OutcomeRecord) -> dict:
    by_severity = {severity: 0 for severity in SEVERITIES}
    for finding in record.findings:
        if finding["confirmed"]:
            by_severity[finding["severity"]] += 1
    total_defects = sum(by_severity.values())
    return {
        "task_id": record.task_id,
        "accepted": record.accepted,
        "accepted_results": 1 if record.accepted else 0,
        "unique_defects_by_severity": by_severity,
        "unique_defects_total": total_defects,
        "regressions": record.regressions,
        "first_pass": record.first_pass,
        "rework_count": record.rework_count,
        "human_interventions": record.human_interventions,
        "verified_outcomes": (1 if record.accepted else 0) + total_defects,
        "verified_outcomes_breakdown": {
            "accepted_results": 1 if record.accepted else 0,
            "unique_defects_total": total_defects,
        },
    }


def aggregate_outcomes(records: list[OutcomeRecord]) -> dict:
    present = bool(records)
    if not present:
        return {
            "present": False,
            "tasks_with_outcomes": 0,
            "accepted_results": None,
            "unique_defects_by_severity": {severity: None for severity in SEVERITIES},
            "unique_defects_total": None,
            "regressions": None,
            "first_pass": {"known": 0, "passed": 0, "rate": None},
            "rework_count": None,
            "human_interventions": None,
            "verified_outcomes": None,
            "verified_outcomes_breakdown": {
                "accepted_results": None,
                "unique_defects_total": None,
            },
        }
    confirmed_severity: dict[str, str] = {}
    accepted = passed_first = 0
    for record in records:
        accepted += record.accepted
        passed_first += record.first_pass
        for finding in record.findings:
            if not finding["confirmed"]:
                continue
            defect_id, severity = finding["defect_id"], finding["severity"]
            previous = confirmed_severity.get(defect_id)
            if previous is None or SEVERITY_RANK[severity] < SEVERITY_RANK[previous]:
                confirmed_severity[defect_id] = severity
    by_severity = {severity: 0 for severity in SEVERITIES}
    for severity in confirmed_severity.values():
        by_severity[severity] += 1
    defects_total = len(confirmed_severity)
    known_first = len(records)
    return {
        "present": True,
        "tasks_with_outcomes": len(records),
        "accepted_results": accepted,
        "unique_defects_by_severity": by_severity,
        "unique_defects_total": defects_total,
        "regressions": sum(record.regressions for record in records),
        "first_pass": {
            "known": known_first,
            "passed": passed_first,
            "rate": round(passed_first / known_first, 6) if known_first else None,
        },
        "rework_count": sum(record.rework_count for record in records),
        "human_interventions": sum(record.human_interventions for record in records),
        "verified_outcomes": accepted + defects_total,
        "verified_outcomes_breakdown": {
            "accepted_results": accepted,
            "unique_defects_total": defects_total,
        },
    }
