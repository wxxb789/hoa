"""Offline incident triage and the mine-to-retro evidence adapter."""

import hashlib
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path

from ..decisions.rubric import extract_row_answers, normalized_choice_probabilities
from ..history.enrich import _record_field, _session_matches_join_key, _span_target_rank, load_outcomes
from ..history.redact import redact_text

_FEEDBACK = {"accepted", "rejected", "done", "deferred", "rolled_back"}
_GAPS = {"target_gap", "route_to_sibling_repo"}
_OOD = {"novel_systemic_lesson", "unclassified_novel_lesson", "unclassified_novel_friction"}
_LINE_PREFIX = r"^\[L\d+(?:->\d+|-L\d+)?\s+"
_LINE = re.compile(_LINE_PREFIX, re.MULTILINE)
_ERROR = re.compile(_LINE_PREFIX + r"((?:TOOL_ERR|HOOK_ERROR|SYS:\S+|ASST_STOP)\b.*)$", re.MULTILINE)


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _hash(value: object) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def incident_id(taxonomy: str, target_or_rule_id: str, error_signature: str) -> str:
    return _hash((_normalize(taxonomy), target_or_rule_id.strip(), _normalize(error_signature)))[:24]


def span_fingerprints(text: str) -> tuple[str, str]:
    """Keep failure identity and detect new evidence after L3 drops the span text."""
    body = text.partition("\n")[2] if text.startswith("SPAN ") else text
    body = redact_text(body)
    match = _ERROR.search(body)
    evidence = _hash(body)
    signature = _hash(_normalize(match[1] if match else _LINE.sub("[", body)))
    return f"sha256:{signature}", evidence


def _session(row: dict) -> tuple[str, str, str]:
    return (
        _text(row.get("agent")) or _text(row.get("runtime")) or "unknown",
        _record_field(row, "project") or "unknown",
        _record_field(row, "session_id") or row["id"],
    )


def _origin(row: dict) -> str:
    if fingerprint := _text(row.get("origin_fingerprint")):
        return fingerprint
    agent, project, session_id = _session(row)
    parent = _text(row.get("parent_session"))
    if parent and agent in {"omp", "pi"} and session_id.startswith(prefix := f"{agent}:{project}:"):
        relative_path = parent.replace("\\", "/").rpartition(f"/{project}/")[2]
        if relative_path.endswith(".jsonl"):
            parent = prefix + relative_path.removesuffix(".jsonl").replace("/", ":")
        elif "/" not in parent and "\\" not in parent and not parent.startswith(prefix):
            parent = prefix + parent
    return _hash((agent, project, parent or session_id))


def _decision_states(rows: Iterable[dict]) -> dict[str, str]:
    latest: dict[str, tuple[date, str, str]] = {}
    for number, row in enumerate(rows, 1):
        if not all(isinstance(row.get(key), str) and row[key].strip()
                   for key in ("id", "decision", "reason", "date", "evidence_hash")):
            raise ValueError(f"decisions record {number}: expected id, decision, reason, date and evidence_hash strings")
        if row["decision"] not in _FEEDBACK:
            raise ValueError(f"decisions record {number}: invalid decision {row['decision']!r}")
        try:
            when = date.fromisoformat(row["date"].strip())
        except ValueError as exc:
            raise ValueError(f"decisions record {number}: invalid date {row['date']!r}") from exc
        key = row["id"].strip()
        if key not in latest or when >= latest[key][0]:
            latest[key] = when, row["decision"], row["evidence_hash"].strip()
    return {key: evidence for key, (_, decision, evidence) in latest.items() if decision in {"rejected", "done"}}


def _linked_outcomes(rows: list[dict], path: Path) -> dict[tuple[tuple[str, str, str], str], list[dict]]:
    sessions = defaultdict(list)
    for row in rows:
        sessions[_session(row)].append(row)
    by_session_id = defaultdict(list)
    for key in sessions:
        by_session_id[key[2]].append(key)
    linked = defaultdict(list)
    for outcome in load_outcomes(path):
        session_id = outcome.join_key.get("session_id")
        keys = sessions if session_id is None else by_session_id.get(session_id, ())
        for key in keys:
            records = sessions[key]
            if _session_matches_join_key(records, outcome.join_key):
                row = max(records, key=lambda record: (*_span_target_rank(0, record), record["id"]))
                linked[key, row["id"]].append(outcome.to_metadata())
    return linked


def _choice(answer: dict) -> str | None:
    return answer.get("choice") or answer.get("value")


def _target(row: dict, status: str | None, grounding: str | None) -> tuple[str, str | None]:
    rule_id = _text(row.get("rule_id"))
    if not rule_id and status == "already_covered" and grounding == "explicit_chunk_match":
        candidates = (row.get("retrieval") or {}).get("top_chunks") or ()
        if len(candidates) == 1:
            rule_id = _text(candidates[0].get("locator"))
    target = rule_id or _text(row.get("target_or_rule_id")) or _text(row.get("target")) or _session(row)[1]
    return target, rule_id or None


def _retro_metadata(row: dict) -> dict:
    agent, project, session_id = _session(row)
    return {"source": row.get("source") or "hoa-mine", "agent": agent, "project": project, "session_id": session_id,
            "timestamp": row.get("timestamp"), "dur_min": row.get("dur_min"), "origin_fingerprint": _origin(row)}


def digest_signals(
    scored: Iterable[dict], *, spans: Iterable[dict] | None = None, outcomes_path: Path | None = None,
    decisions: Iterable[dict] = (),
) -> Iterator[dict]:
    """Emit active incidents and unsuppressed guard breaches per 100 scored sessions."""
    suppressed = _decision_states(decisions)
    if spans is not None or outcomes_path is not None:
        scored = list(scored)
    span_text = {}
    if spans is not None:
        missing = {row["id"] for row in scored if not (row.get("span_evidence_hash") or row.get("text"))}
        if missing:
            span_text = {row["id"]: row["text"] for row in spans if row["id"] in missing}
    linked = _linked_outcomes(scored, outcomes_path) if outcomes_path is not None else {}
    sessions = set()
    incidents = {}
    for row in scored:
        session = _session(row)
        sessions.add(session)
        answers, _ = extract_row_answers(row)
        answers = answers or {}
        novelty = answers.get("novelty_status") or {}
        status = _choice(novelty)
        grounding = _choice(answers.get("coverage_grounding") or {})
        taxonomy = _normalize(_text(row.get("l1_taxonomy")) or _text(row.get("taxonomy")) or "unclassified")
        target, rule = _target(row, status, grounding)
        outcomes = (*(row.get("external_outcomes") or ()), *linked.get((session, row["id"]), ()))
        kinds = set()
        if status in _GAPS:
            kinds.add("novel_gap")
        if status == "already_covered":
            kinds.add("guard_breach")
        if taxonomy in _OOD:
            kinds.add("ood")
        probabilities = sorted((normalized_choice_probabilities(novelty) or {}).values(), reverse=True)
        if (len(probabilities) >= 2 and probabilities[0] - probabilities[1] <= 0.15) or (
            status == "already_covered" and grounding != "explicit_chunk_match" and not rule
        ):
            kinds.add("gray_zone")
        if any(outcome.get("is_negative") is True for outcome in outcomes):
            kinds.add("negative_outcome")
        if not kinds:
            continue
        signature = _text(row.get("error_signature"))
        span_hash = row.get("span_evidence_hash")
        if not span_hash and (text := row.get("text") or span_text.get(row["id"])):
            inferred_signature, span_hash = span_fingerprints(text)
            signature = signature or inferred_signature
        # Legacy scores without failure evidence must not merge by category alone.
        signature = _normalize(signature or row["id"])
        key = incident_id(taxonomy, target, signature)
        incident = incidents.setdefault(key, {
            "id": key, "incident_id": key, "taxonomy": taxonomy, "target_or_rule_id": target,
            "error_signature": signature, "kinds": set(), "evidence": {}, "breach_origins": set(),
        })
        incident["kinds"].update(kinds)
        meta = _retro_metadata(row)
        origin = meta["origin_fingerprint"]
        evidence = {**meta, "span_id": row["id"], "novelty_status": status, "coverage_grounding": grounding}
        evidence_key = _hash((origin, status, grounding, span_hash))
        existing = incident["evidence"].get(evidence_key)
        if existing is None:
            incident["evidence"][evidence_key] = evidence, set(map(_json, outcomes))
        else:
            prior, all_outcomes = existing
            all_outcomes.update(map(_json, outcomes))
            if _json(evidence) < _json(prior):
                incident["evidence"][evidence_key] = evidence, all_outcomes
        if status == "already_covered":
            incident["breach_origins"].add(origin)

    guard_counts = Counter()
    active = []
    for key, incident in sorted(incidents.items()):
        kinds = incident.pop("kinds")
        evidence = incident.pop("evidence")
        breaches = incident.pop("breach_origins")
        evidence_hash = _hash(sorted((ref, sorted(outcomes)) for ref, (_, outcomes) in evidence.items()))
        if suppressed.get(key) == evidence_hash:
            continue
        if breaches:
            guard_counts[incident["target_or_rule_id"], incident["taxonomy"]] += len(breaches)
        origins = sorted({item["origin_fingerprint"] for item, _ in evidence.values()})
        if len(origins) > 1:
            kinds.add("repeat_friction")
        refs = []
        for item, outcomes in (evidence[ref] for ref in sorted(evidence)):
            if outcomes:
                item["outcomes"] = [json.loads(outcome) for outcome in sorted(outcomes)]
            refs.append(item)
        signal = {**incident, "kinds": sorted(kinds), "recurrence_count": len(origins),
                  "origin_fingerprints": origins, "evidence_hash": evidence_hash,
                  "evidence": refs}
        active.append(signal)
    for signal in active:
        if "guard_breach" in signal["kinds"]:
            count = guard_counts[signal["target_or_rule_id"], signal["taxonomy"]]
            signal["guard_breach_rate"] = {"breaches": count, "scored_sessions": len(sessions),
                                           "per_100_scored_sessions": round(100 * count / len(sessions), 4)}
        yield signal


def _validate_locator(locator: object) -> None:
    if (not isinstance(locator, dict) or locator.keys() != {"file", "line"}
            or not isinstance(locator["file"], str) or not locator["file"].strip()
            or type(locator["line"]) is not int or locator["line"] < 1):
        raise ValueError('retro locator requires exactly {"file": <path>, "line": <positive integer>}')


def _located_rows(path: Path, root: Path) -> Iterator[tuple[dict, dict]]:
    resolved = path.resolve()
    try:
        reference = Path(os.path.relpath(resolved, root)).as_posix()
    except ValueError:  # Different Windows drives cannot be expressed as a relative path.
        reference = resolved.as_posix()
    with resolved.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            yield row, {"file": reference, "line": number}


def retrieval_bundle(
    root: Path, *, spans: Path | None = None, scored: Path | None = None, signals: Path | None = None,
) -> dict:
    """Cite artifact rows, never the raw history ranges cited inside those rows."""
    if spans is None and scored is None and signals is None:
        raise ValueError("bridge-retro needs at least one of --spans, --scored or --signals")
    records = {}
    preferred_spans = defaultdict(set)
    for role, path in (("mined_signal", signals), ("mined_span", spans), ("mined_score", scored)):
        if path is None:
            continue
        for row, locator in _located_rows(path, root):
            if "locator" in row:
                _validate_locator(row["locator"])
            is_signal = role == "mined_signal"
            evidence = row["evidence"] if is_signal else (row,)
            for item in evidence:
                if is_signal and "locator" in item:
                    _validate_locator(item["locator"])
                meta = _retro_metadata({"id": item["span_id"], **item} if is_signal else item)
                origin = meta["origin_fingerprint"]
                if is_signal:
                    preferred_spans[origin].add(item["span_id"])
                preferred_span = role == "mined_span" and row["id"] in preferred_spans.get(origin, ())
                if origin in records and not (preferred_span and records[origin]["role_or_type"] == "mined_signal"):
                    continue
                if is_signal:
                    summary = f"{row['taxonomy']}: {', '.join(row['kinds'])} ({row['incident_id']})"
                    summaries = [outcome["summary"] for outcome in item.get("outcomes", ()) if outcome.get("summary")]
                    summary = "; ".join([summary, *summaries])
                else:
                    answers, _ = extract_row_answers(row)
                    status = _choice((answers or {}).get("novelty_status") or {})
                    summary = row.get("text") or f"{row.get('l1_taxonomy') or 'Unclassified span'}: {status or 'unscored'}"
                records[origin] = {**meta, "role_or_type": role, "text_or_summary": redact_text(summary),
                                   "locator": locator, "status_or_confidence": "available"}

    sources = defaultdict(Counter)
    dates = []
    for record in records.values():
        sources[record["agent"]][record["locator"]["file"]] += 1
        if record["timestamp"]:
            dates.append(datetime.fromisoformat(record["timestamp"]).date().isoformat())
    manifest = {
        "generated_at": datetime.now(UTC).isoformat(),
        "time_window": {"from": min(dates, default=None), "to": max(dates, default=None)},
        "sources": [{"agent": agent, "status": "available", "path_probed": path, "record_count": count, "note": ""}
                    for agent, paths in sorted(sources.items()) for path, count in sorted(paths.items())],
    }
    return {"coverage_manifest": manifest, "records": list(records.values())}
