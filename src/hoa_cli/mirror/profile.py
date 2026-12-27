"""Derive profile proof and advisory triage from the available local evidence."""

from __future__ import annotations

from collections import defaultdict

from .profile_sources import REVIEW_FIELDS, TIME_FIELDS, TRIAGE_STATES, Evidence
from .rates import RateTable

_NON_ESTIMATED_SPEND = {"priced", "recorded", "runtime-reported"}


def _metric(rows: list[dict], key: str) -> dict:
    values = [row[key] for row in rows if row.get(key) is not None]
    observed = sum(values) if values else None
    if isinstance(observed, float):
        observed = round(observed, 12)
    return {
        "total": observed if len(values) == len(rows) else None,
        "observed_total": observed,
        "observed": len(values),
        "eligible": len(rows),
    }


def _paired_tax(rows: list[dict], key: str) -> dict:
    pairs = [
        row
        for row in rows
        if row.get(key) is not None and row.get("input_tokens", 0) > 0
    ]
    numerator = sum(row[key] for row in pairs) if pairs else None
    denominator = sum(row["input_tokens"] for row in pairs) if pairs else None
    return {
        key: numerator,
        "input_tokens": denominator,
        "ratio": numerator / denominator if denominator else None,
        "paired_sessions": len(pairs),
        "eligible_sessions": len(rows),
    }


def _review_yield(rows: list[dict], denominator: str, scale: int) -> dict:
    findings = cost = pairs = 0
    for row in rows:
        count, value = row.get("independent_findings"), row.get(denominator)
        if count is None or value is None:
            continue
        if (
            denominator == "spend_usd"
            and row.get("spend_provenance") not in _NON_ESTIMATED_SPEND
        ):
            continue
        findings += count
        cost += value
        pairs += 1
    return {"value": findings * scale / cost if cost else None, "paired_rounds": pairs}


def _reviews(evidence: Evidence) -> dict:
    grouped: dict[str, list[dict]] = {key: [] for key in ("1", "2", "3+", "unknown")}
    for row in evidence.reviews.values():
        number = row["round"]
        grouped[
            "unknown" if number is None else str(number) if number < 3 else "3+"
        ].append(row)
    return {
        group: {
            "rounds": len(rows),
            **{key: _metric(rows, key) for key in REVIEW_FIELDS},
            "findings_per_1000_tokens": _review_yield(rows, "tokens", 1000),
            "findings_per_usd": _review_yield(rows, "spend_usd", 1),
            "observations": sorted(
                rows, key=lambda row: (row["session_id"], row["round"] or 0)
            ),
        }
        for group, rows in grouped.items()
    }


def _rework(rows: list[dict]) -> dict:
    groups: dict[str, list[dict]] = {
        "first_pass_accepted": [],
        "not_first_pass_accepted": [],
        "unknown_first_pass": [],
    }
    outcomes = {
        True: "first_pass_accepted",
        False: "not_first_pass_accepted",
        None: "unknown_first_pass",
    }
    for row in rows:
        groups[outcomes[row.get("first_pass_accepted")]].append(row)
    summary = {
        key: {
            "sessions": len(group),
            "turns": _metric(group, "rework_turns"),
            "tokens": _metric(group, "rework_tokens"),
        }
        for key, group in groups.items()
    }
    accepted = groups["first_pass_accepted"]
    first_pass = {key: _metric(accepted, key) for key in ("total_tokens", "turns")}
    for group in summary.values():
        relative = {}
        for rework, reference in (("tokens", "total_tokens"), ("turns", "turns")):
            numerator = group[rework]["total"]
            denominator = first_pass[reference]["total"]
            relative[rework] = (
                (numerator / group["sessions"]) / (denominator / len(accepted))
                if numerator is not None and denominator
                else None
            )
        group["relative_to_first_pass_per_session"] = relative
    return {**summary, "first_pass_reference": first_pass}


def _dominates(left: dict, right: dict) -> bool:
    a = (left["tokens"], left["spend_usd"], -left["quality"])
    b = (right["tokens"], right["spend_usd"], -right["quality"])
    return a != b and all(x <= y for x, y in zip(a, b, strict=True))


def _pareto(evidence: Evidence) -> dict:
    keys = ("task", "baseline", "model", "quality_metric")
    comparable = defaultdict(list)
    excluded = []
    for sid, session in sorted(evidence.sessions.items()):
        row = session.metrics
        cohort = row.get("cohort")
        if cohort is None:
            continue
        point = {"session_id": sid, "evidence_refs": session.refs}
        missing = [key for key in keys if not cohort[key]]
        if not cohort["verified"] or cohort["quality"] is None:
            missing.append("verified quality")
        if row.get("total_tokens") is None:
            missing.append("total tokens")
        if (
            row.get("spend_usd") is None
            or row.get("spend_provenance") not in _NON_ESTIMATED_SPEND
        ):
            missing.append("non-estimated spend")
        if missing:
            excluded.append({**point, "missing": missing})
            continue
        comparable[tuple(cohort[key] for key in keys)].append(
            {
                **point,
                "tokens": row["total_tokens"],
                "spend_usd": row["spend_usd"],
                "spend_provenance": row["spend_provenance"],
                "quality": cohort["quality"],
            }
        )
    cohorts = []
    for group, points in sorted(comparable.items()):
        if len(points) < 2:
            excluded.append(
                {
                    "session_id": points[0]["session_id"],
                    "evidence_refs": points[0]["evidence_refs"],
                    "missing": ["a matched verified comparison point"],
                }
            )
            continue
        cohorts.append(
            {
                **dict(zip(keys, group, strict=True)),
                "points": points,
                "frontier": [
                    point["session_id"]
                    for point in points
                    if not any(_dominates(other, point) for other in points)
                ],
            }
        )
    return {
        "objectives": {
            "tokens": "minimize",
            "spend_usd": "minimize",
            "quality": "maximize",
        },
        "cohorts": cohorts,
        "excluded": excluded,
    }


def _refs(entries: list[dict]) -> list[dict]:
    keys = ("source", "ref", "summary")
    values = {tuple(entry["evidence_ref"][key] for key in keys) for entry in entries}
    return [dict(zip(keys, value, strict=True)) for value in sorted(values)]


def _recurrence(evidence: Evidence) -> dict:
    population = {sid for sid, session in evidence.sessions.items() if session.complete}
    incomplete_detectors = {
        detector: covered
        for detector, sessions in sorted(evidence.incomplete_detectors.items())
        if (covered := sessions & population)
    }
    signals = {}
    for (signal_id, signal_kind), entries in sorted(evidence.signals.items()):
        hits, gray, detectors, digest_coverage = [], [], set(), set()
        for entry in entries:
            sid = entry["session_id"]
            if sid not in population:
                continue
            detector = entry["detector"]
            if detector == "digest":
                # The digest does not name every scored session; its aggregate count
                # cannot be joined to the population to supply missing negatives.
                if not (entry["gray"] or entry["gap"] or entry["breach"]):
                    continue
                digest_coverage.add(sid)
                if entry["gray"]:
                    gray.append(entry)
                    detectors.add(detector)
                    continue
            hits.append(entry)
            detectors.add(detector)
        if detectors:
            affected = {entry["session_id"] for entry in hits}
            signals.setdefault(signal_id, {})[signal_kind] = {
                "sessions": sorted(affected),
                "evidence_refs": _refs(hits),
                "detection_sources": sorted(detectors),
                "digest_coverage": sorted(digest_coverage),
                "uncertain_sessions": sorted(
                    {entry["session_id"] for entry in gray} - affected
                ),
                "uncertain_evidence_refs": _refs(gray),
            }
    return {
        "unit": "session",
        "population": sorted(population),
        "signals": signals,
        "coverage": {
            "structured": {
                source: sorted(covered)
                for source, sessions in sorted(evidence.structured_coverage.items())
                if (covered := sessions & population)
            },
            "native": {
                detector: {
                    source: sorted(covered)
                    for source, sessions in sorted(sources.items())
                    if (
                        covered := (sessions & population).difference(
                            incomplete_detectors.get(detector, ())
                        )
                    )
                }
                for detector, sources in sorted(evidence.native_coverage.items())
            },
            **(
                {
                    "incomplete_detectors": {
                        detector: sorted(sessions)
                        for detector, sessions in incomplete_detectors.items()
                    }
                }
                if incomplete_detectors
                else {}
            ),
        },
    }


def _distinct_origins(entries: list[dict]) -> int:
    fingerprints, identified, sessions = set(), set(), set()
    for entry in entries:
        sid = entry["session_id"]
        sessions.add(sid)
        if fingerprint := entry.get("origin_fingerprint"):
            fingerprints.add(fingerprint)
            identified.add(sid)
    return len(fingerprints) + len(sessions - identified)


def _signals(evidence: Evidence) -> tuple[list[dict], list[dict]]:
    facts, recommendations = [], []
    for (signal_id, signal_kind), entries in sorted(evidence.signals.items()):
        distinct = _distinct_origins(entries)
        refs = _refs(entries)
        facts.append(
            {
                "id": signal_id,
                "kind": signal_kind,
                "kinds": [signal_kind],
                "distinct_observed_origins": distinct,
                "sessions": sorted({entry["session_id"] for entry in entries}),
                "evidence_refs": refs,
            }
        )
        if signal_kind == "mined_friction":
            gaps = [entry for entry in entries if entry["gap"] and not entry["gray"]]
            distinct = _distinct_origins(gaps)
            if distinct < 2:
                continue
            refs = _refs(gaps)
        if signal_kind == "correction" and distinct > 1:
            kind = "repeat-correction"
            rationale = "Review the repeated correction and check whether a scoped rule would prevent it."
        elif signal_kind == "waste":
            kind = "waste"
            rationale = "Inspect the observed waste and measure the effect before changing the workflow."
        elif signal_kind in {"automation", "mined_friction"}:
            kind = "automation-candidate"
            rationale = "Check whether a mechanical rule, lint, or test can prevent this evidence-backed friction."
        else:
            continue
        recommendations.append(
            {
                "signal_id": signal_id,
                "signal_kind": signal_kind,
                "kind": kind,
                "distinct_observed_origins": distinct,
                "rationale": rationale,
                "evidence_refs": refs,
            }
        )
    return facts, recommendations


def _triage(evidence: Evidence) -> dict:
    routing = dict(evidence.triage)
    for sid, session in evidence.sessions.items():
        routing.setdefault(
            sid,
            {
                "id": sid,
                "state": "missing-evidence",
                "rationale": "No recorded routing decision, owner handoff, or dispatched next action.",
                "evidence_refs": session.refs,
            },
        )
    for source in evidence.sources:
        if source["status"] == "incomplete":
            sid = f"{source['source']}:{source['path']}"
            summary = "This source could not be read completely; investigate before proceeding."
            routing[sid] = {
                "id": sid,
                "state": "missing-evidence",
                "rationale": summary,
                "evidence_refs": [
                    {
                        "source": source["source"],
                        "ref": source["path"],
                        "summary": summary,
                    }
                ],
            }
    for receipt in evidence.review_receipts:
        ref = receipt["evidence_ref"]
        if receipt["kind"] == "posted-review":
            blocking = receipt["has_blocking_findings"]
            state = "needs-owner" if blocking else "missing-evidence"
            rationale = (
                "Recorded review has blocking findings; an owner must reconcile them."
                if blocking
                else "The review receipt alone does not verify the current head or gate state."
            )
        else:
            state = "missing-evidence"
            rationale = receipt.get(
                "limitation",
                "Runtime identity alone does not establish findings or next action.",
            )
        sid = f"review-receipt:{ref['ref']}"
        routing[sid] = {
            "id": sid,
            "state": state,
            "rationale": rationale,
            "evidence_refs": [ref],
        }
    if not routing:
        for (signal_id, signal_kind), entries in evidence.signals.items():
            sid = f"signal:{signal_kind}:{signal_id}"
            routing[sid] = {
                "id": sid,
                "state": "missing-evidence",
                "rationale": "This signal records friction, not a verified owner handoff or permission to proceed.",
                "evidence_refs": _refs(entries),
            }
    counts = dict.fromkeys(TRIAGE_STATES, 0)
    items = []
    for item in sorted(routing.values(), key=lambda row: row["id"]):
        counts[item["state"]] += 1
        items.append({**item, "can_proceed": item["state"] == "delegable"})
    return {"counts": counts, "items": items}


def build_profile(
    evidence: Evidence, origin: str, table: RateTable, *, triage: bool = False
) -> dict:
    rows = [session.metrics for session in evidence.sessions.values()]
    recurrence = _recurrence(evidence)
    facts, recommendations = _signals(evidence)
    limitations = [
        "Context tax uses only paired explicitly recorded tokens. Injected and catalog context may overlap; they are not added.",
        "Review round and independent finding counts are not inferred from ledger counters, verdict booleans, or requested model identities.",
        "Human time, autonomous time, and wall time are independent observations; no time is computed from idle gaps or model latency.",
        "A matched frontier is descriptive, not a causal recommendation, and excludes missing or estimated costs.",
        "Digest rates describe scored sessions only. Neither digest incidents nor usage-only logs establish absence in a complete scan.",
        "Digest incidents do not distinguish user corrections from other friction; repeat-correction recommendations require explicit correction observations.",
    ]
    if not recurrence["population"]:
        limitations.append(
            "No complete session population was supplied; recurrence rates are unknown."
        )
    if any(source["status"] == "incomplete" for source in evidence.sources):
        limitations.append(
            "Incomplete sources are identified in sources and triage; do not interpret missing records as zero."
        )
    return {
        "schema_version": "hoa.mirror.triage.v1" if triage else "hoa.mirror.profile.v1",
        "data_origin": origin,
        "sources": [{**source, "data_origin": origin} for source in evidence.sources],
        "limitations": limitations,
        "proof": {
            "session_observations": [
                {
                    "session_id": sid,
                    "complete": session.complete,
                    "evidence_refs": session.refs,
                    "metrics": session.metrics,
                }
                for sid, session in sorted(evidence.sessions.items())
            ],
            "context_tax": {
                "injected": _paired_tax(rows, "injected_tokens"),
                "catalog": _paired_tax(rows, "catalog_tokens"),
            },
            "review_rounds": _reviews(evidence),
            "review_receipts": evidence.review_receipts,
            "rework": _rework(rows),
            "time": {key: _metric(rows, key) for key in TIME_FIELDS},
            "spend": {
                **_metric(rows, "spend_usd"),
                "unit": "USD",
                "rate_table": {
                    "source": table.source,
                    "effective_date": table.effective_date,
                    "unit": table.unit,
                    "path": table.path,
                },
            },
            "pareto": _pareto(evidence),
            "recurrence": recurrence,
            "signals": facts,
            "guard_breach_rates": evidence.guard_rates,
        },
        "triage": _triage(evidence),
        "recommendations": recommendations,
    }
