"""Offline incident triage and the mine-to-retro evidence adapter."""

import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path

from ..decisions.rubric import (
    extract_row_answers,
    normalized_choice_probabilities,
    require_answer_values,
)
from ..history.enrich import (
    _record_field,
    _session_matches_join_key,
    _span_target_rank,
    load_outcomes,
)
from ..history.redact import redact_text
from ..io import atomic_write_bytes, canonical_json_text, sha256_canonical_json

_FEEDBACK = {"accepted", "rejected", "done", "deferred", "rolled_back"}
_GAPS = {"target_gap", "route_to_sibling_repo"}
_OOD = {
    "novel_systemic_lesson",
    "unclassified_novel_lesson",
    "unclassified_novel_friction",
}
_LINE_PREFIX = r"^\[L\d+(?:->\d+|[-–]L?\d+)?(?:[ \t]*:[ \t]*|[ \t]+)"
_LINE = re.compile(_LINE_PREFIX, re.MULTILINE)
_ERROR = re.compile(
    _LINE_PREFIX + r"((?:TOOL_ERR|HOOK_ERROR|SYS:\S+|ASST_STOP)\b.*)$", re.MULTILINE
)
_OUTCOME_BLOCK = re.compile(
    r"^\[EXTERNAL_OUTCOME\]\r?\n.*?^\[/EXTERNAL_OUTCOME\](?:\r?\n|$)",
    re.MULTILINE | re.DOTALL,
)
# Match hoa-retro/scripts/audit.py's object-bundle and line-locator limits.
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
_Session = tuple[str, str, str]


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def incident_id(taxonomy: str, target_or_rule_id: str, error_signature: str) -> str:
    return sha256_canonical_json(
        (_normalize(taxonomy), target_or_rule_id.strip(), _normalize(error_signature))
    )[:24]


def span_fingerprints(text: str) -> tuple[str, str]:
    """Keep failure identity and detect new evidence after L3 drops the span text."""
    body = text.partition("\n")[2] if text.startswith("SPAN ") else text
    body = redact_text(body)
    evidence = sha256_canonical_json(_LINE.sub("[", body))
    identity = _OUTCOME_BLOCK.sub("", body)
    match = _ERROR.search(identity)
    signature = sha256_canonical_json(
        _normalize(match[1] if match else _LINE.sub("[", identity))
    )
    return f"sha256:{signature}", evidence


def _session(row: dict, *, fallback: str = "id") -> _Session:
    session_id = _record_field(row, "session_id") or _record_field(row, fallback)
    if session_id is None:
        raise ValueError(f"expected a non-empty session_id or {fallback}")
    return (
        _text(row.get("agent")) or _text(row.get("runtime")) or "unknown",
        _record_field(row, "project") or "unknown",
        session_id,
    )


class _Origins:
    def __init__(self) -> None:
        self.parents: dict[_Session, set[str]] = defaultdict(set)
        self.conversations: dict[tuple[str, str], set[_Session]] = defaultdict(set)
        self.fingerprints: dict[_Session, str] = {}
        self.resolved: dict[_Session, str] = {}

    def add(self, session: _Session, row: dict) -> None:
        runtime, _, session_id = session
        if session_id.startswith("agy:"):
            self.conversations[runtime, session_id.rsplit(":", 1)[-1]].add(session)
        if fingerprint := _text(row.get("origin_fingerprint")):
            self.fingerprints.setdefault(session, fingerprint)
        if parent := _text(row.get("parent_session")):
            self.parents[session].add(parent)

    def _parent_key(self, session: _Session, parent: str) -> _Session:
        runtime, project, session_id = session
        if session_id.startswith("agy:"):
            if parent.startswith("agy:"):
                parent_project, separator, _ = parent.removeprefix("agy:").rpartition(
                    ":"
                )
                if separator:
                    return runtime, parent_project, parent
            matches = self.conversations.get((runtime, parent))
            if not matches:
                return runtime, project, f"agy:{project}:{parent}"
            if len(matches) != 1:
                raise ValueError(
                    f"ambiguous parent_session {parent!r} for {session_id}"
                )
            return next(iter(matches))

        prefix = f"{session_id.partition(':')[0]}:{project}:"
        if session_id.startswith(prefix) and not parent.startswith(prefix):
            path = parent.replace("\\", "/")
            if path.endswith(".jsonl"):
                _, separator, relative = f"/{path}".rpartition(f"/{project}/")
                parent = (
                    (relative if separator else path)
                    .removesuffix(".jsonl")
                    .replace("/", ":")
                )
            parent = prefix + parent
        return runtime, project, parent

    def get(self, session: _Session) -> str:
        root = session
        chain = set()
        while root not in self.resolved and (references := self.parents.get(root)):
            if root in chain:
                raise ValueError(f"parent_session cycle for {session[2]}")
            chain.add(root)
            refs = iter(references)
            parent = self._parent_key(root, next(refs))
            if any(self._parent_key(root, ref) != parent for ref in refs):
                raise ValueError(f"conflicting parent_session values for {root[2]}")
            root = parent
        origin = (
            self.resolved.get(root)
            or self.fingerprints.get(root)
            or sha256_canonical_json(root)
        )
        self.resolved[root] = origin
        for descendant in chain:
            self.resolved[descendant] = origin
        return origin


def _decision_states(rows: Iterable[dict]) -> dict[str, str]:
    latest: dict[str, tuple[date, str, str]] = {}
    for number, row in enumerate(rows, 1):
        if not all(
            isinstance(row.get(key), str) and row[key].strip()
            for key in ("id", "decision", "reason", "date", "evidence_hash")
        ):
            raise ValueError(
                f"decisions record {number}: expected id, decision, reason, date and evidence_hash strings"
            )
        if row["decision"] not in _FEEDBACK:
            raise ValueError(
                f"decisions record {number}: invalid decision {row['decision']!r}"
            )
        try:
            when = date.fromisoformat(row["date"].strip())
        except ValueError as exc:
            raise ValueError(
                f"decisions record {number}: invalid date {row['date']!r}"
            ) from exc
        key = row["id"].strip()
        if key not in latest or when >= latest[key][0]:
            latest[key] = when, row["decision"], row["evidence_hash"].strip()
    return {
        key: evidence
        for key, (_, decision, evidence) in latest.items()
        if decision in {"rejected", "done"}
    }


def _linked_outcomes(
    rows: Iterable[tuple[_Session, dict]], path: Path
) -> dict[tuple[_Session, str], list[dict]]:
    sessions = defaultdict(list)
    for session, row in rows:
        sessions[session].append(row)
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
                row = max(
                    records,
                    key=lambda record: (*_span_target_rank(0, record), record["id"]),
                )
                linked[key, row["id"]].append(outcome.to_metadata())
    return linked


def _target(
    row: dict, status: str | None, grounding: str | None
) -> tuple[str, str | None]:
    rule_id = _text(row.get("rule_id"))
    if (
        not rule_id
        and status == "already_covered"
        and grounding == "explicit_chunk_match"
    ):
        candidates = (row.get("retrieval") or {}).get("top_chunks") or ()
        if len(candidates) == 1:
            rule_id = _text(candidates[0].get("locator"))
    target = (
        rule_id
        or _text(row.get("target_or_rule_id"))
        or _text(row.get("target"))
        or _session(row)[1]
    )
    return target, rule_id or None


def _retro_metadata(row: dict, session: _Session) -> dict:
    agent, project, session_id = session
    return {
        "source": row.get("source") or "hoa-mine",
        "agent": agent,
        "project": project,
        "session_id": session_id,
        "timestamp": row.get("timestamp"),
        "dur_min": row.get("dur_min"),
    }


def digest_signals(
    scored: Iterable[dict],
    *,
    spans: Iterable[dict] | None = None,
    outcomes_path: Path | None = None,
    decisions: Iterable[dict] = (),
) -> Iterator[dict]:
    """Emit active incidents and unsuppressed guard breaches per 100 scored sessions."""
    suppressed = _decision_states(decisions)
    origins = _Origins()
    successful = []
    for row in scored:
        session = _session(row)
        origins.add(session, row)
        answers, _ = extract_row_answers(row)
        if answers:
            successful.append((session, row, answers))
    span_text = {}
    if spans is not None:
        missing = {
            row["id"]
            for _, row, _ in successful
            if not (row.get("span_evidence_hash") or row.get("text"))
        }
        for row in spans:
            origins.add(_session(row), row)
            if row["id"] in missing:
                span_text[row["id"]] = row["text"]
    linked = (
        _linked_outcomes(
            ((session, row) for session, row, _ in successful), outcomes_path
        )
        if outcomes_path is not None
        else {}
    )
    sessions = {session for session, _, _ in successful}
    incidents = {}
    for session, row, answers in successful:
        novelty = answers.get("novelty_status") or {}
        status = novelty.get("value")
        grounding = (answers.get("coverage_grounding") or {}).get("value")
        taxonomy = _normalize(
            _text(row.get("l1_taxonomy"))
            or _text(row.get("taxonomy"))
            or "unclassified"
        )
        target, rule = _target(row, status, grounding)
        outcomes = (
            *(row.get("external_outcomes") or ()),
            *linked.get((session, row["id"]), ()),
        )
        kinds = set()
        if status in _GAPS:
            kinds.add("novel_gap")
        if status == "already_covered":
            kinds.add("guard_breach")
        if taxonomy in _OOD:
            kinds.add("ood")
        probabilities = sorted(
            (normalized_choice_probabilities(novelty) or {}).values(), reverse=True
        )
        if (
            len(probabilities) >= 2 and probabilities[0] - probabilities[1] <= 0.15
        ) or (
            status == "already_covered"
            and grounding != "explicit_chunk_match"
            and not rule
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
        incident = incidents.setdefault(
            key,
            {
                "id": key,
                "incident_id": key,
                "taxonomy": taxonomy,
                "target_or_rule_id": target,
                "error_signature": signature,
                "kinds": set(),
                "evidence": {},
                "breach_origins": set(),
            },
        )
        incident["kinds"].update(kinds)
        origin = origins.get(session)
        evidence = {
            **_retro_metadata(row, session),
            "origin_fingerprint": origin,
            "span_id": row["id"],
            "novelty_status": status,
            "coverage_grounding": grounding,
        }
        evidence_key = sha256_canonical_json((origin, status, grounding, span_hash))
        existing = incident["evidence"].get(evidence_key)
        if existing is None:
            incident["evidence"][evidence_key] = (
                evidence,
                set(map(canonical_json_text, outcomes)),
            )
        else:
            prior, all_outcomes = existing
            all_outcomes.update(map(canonical_json_text, outcomes))
            if canonical_json_text(evidence) < canonical_json_text(prior):
                incident["evidence"][evidence_key] = evidence, all_outcomes
        if status == "already_covered":
            incident["breach_origins"].add(origin)

    guard_counts = Counter()
    active = []
    for key, incident in sorted(incidents.items()):
        kinds = incident.pop("kinds")
        evidence = incident.pop("evidence")
        breaches = incident.pop("breach_origins")
        evidence_hash = sha256_canonical_json(
            sorted((ref, sorted(outcomes)) for ref, (_, outcomes) in evidence.items())
        )
        if suppressed.get(key) == evidence_hash:
            continue
        if breaches:
            guard_counts[incident["target_or_rule_id"], incident["taxonomy"]] += len(
                breaches
            )
        incident_origins = sorted(
            {item["origin_fingerprint"] for item, _ in evidence.values()}
        )
        if len(incident_origins) > 1:
            kinds.add("repeat_friction")
        refs = []
        for item, outcomes in (evidence[ref] for ref in sorted(evidence)):
            if outcomes:
                item["outcomes"] = [json.loads(outcome) for outcome in sorted(outcomes)]
            refs.append(item)
        signal = {
            **incident,
            "kinds": sorted(kinds),
            "recurrence_count": len(incident_origins),
            "origin_fingerprints": incident_origins,
            "evidence_hash": evidence_hash,
            "evidence": refs,
        }
        active.append(signal)
    for signal in active:
        if "guard_breach" in signal["kinds"]:
            count = guard_counts[signal["target_or_rule_id"], signal["taxonomy"]]
            signal["guard_breach_rate"] = {
                "breaches": count,
                "scored_sessions": len(sessions),
                "per_100_scored_sessions": round(100 * count / len(sessions), 4),
            }
        yield signal


def _validate_locator(locator: object) -> None:
    if (
        not isinstance(locator, dict)
        or locator.keys() != {"file", "line"}
        or not isinstance(locator["file"], str)
        or not locator["file"].strip()
        or type(locator["line"]) is not int
        or locator["line"] < 1
    ):
        raise ValueError(
            'retro locator requires exactly {"file": <path>, "line": <positive integer>}'
        )


def _located_rows(path: Path, root: Path) -> Iterator[tuple[dict, dict]]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise ValueError(f"{path}: expected a JSONL source file")
    if resolved.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(
            f"{path}: source exceeds maximum file size of {MAX_FILE_BYTES} bytes"
        )
    try:
        reference = Path(os.path.relpath(resolved, root)).as_posix()
    except (
        ValueError
    ):  # Different Windows drives cannot be expressed as a relative path.
        reference = resolved.as_posix()
    with resolved.open(encoding="utf-8") as source:
        for number, line in enumerate(
            iter(lambda: source.readline(MAX_LINE_BYTES + 1), ""), 1
        ):
            if len(line) > MAX_LINE_BYTES or (
                not line.isascii() and len(line.encode("utf-8")) > MAX_LINE_BYTES
            ):
                raise ValueError(
                    f"{path}:{number}: source line exceeds maximum size of {MAX_LINE_BYTES} bytes"
                )
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("expected a JSON object")
                require_answer_values(row)
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            if "locator" in row:
                _validate_locator(row["locator"])
            yield row, {"file": reference, "line": number}


def retrieval_bundle(
    root: Path,
    *,
    spans: Path | None = None,
    scored: Path | None = None,
    signals: Path | None = None,
) -> dict:
    """Cite artifact rows, never the raw history ranges cited inside those rows."""
    if spans is None and scored is None and signals is None:
        raise ValueError(
            "bridge-retro needs at least one of --spans, --scored or --signals"
        )
    records = {}
    eligible = {}
    if signals is not None:
        for row, locator in _located_rows(signals, root):
            for item in row["evidence"]:
                if "locator" in item:
                    _validate_locator(item["locator"])
                session = _session(item, fallback="span_id")
                origin = _text(item.get("origin_fingerprint")) or sha256_canonical_json(
                    session
                )
                eligible[session, item["span_id"]] = origin
                if origin in records:
                    continue
                summary = f"{row['taxonomy']}: {', '.join(row['kinds'])} ({row['incident_id']})"
                outcomes = [
                    outcome["summary"]
                    for outcome in item.get("outcomes", ())
                    if outcome.get("summary")
                ]
                records[origin] = {
                    **_retro_metadata(item, session),
                    "origin_fingerprint": origin,
                    "role_or_type": "mined_signal",
                    "text_or_summary": redact_text("; ".join([summary, *outcomes])),
                    "locator": locator,
                    "status_or_confidence": "available",
                }

    origins = _Origins()
    candidates = {}
    for role, path in (("mined_span", spans), ("mined_score", scored)):
        if path is None:
            continue
        for row, locator in _located_rows(path, root):
            session = _session(row)
            if signals is not None:
                origin = eligible.get((session, row["id"]))
                if origin is None or records[origin]["role_or_type"] != "mined_signal":
                    continue
            else:
                origins.add(session, row)
                if session in candidates:
                    continue
            summary = row.get("text")
            if not summary:
                answers, _ = extract_row_answers(row)
                status = ((answers or {}).get("novelty_status") or {}).get("value")
                summary = f"{row.get('l1_taxonomy') or 'Unclassified span'}: {status or 'unscored'}"
            record = {
                **_retro_metadata(row, session),
                "role_or_type": role,
                "text_or_summary": redact_text(summary),
                "locator": locator,
                "status_or_confidence": "available",
            }
            if signals is not None:
                records[origin].update(record)
            else:
                candidates[session] = record

    for session, record in candidates.items():
        origin = origins.get(session)
        if origin not in records:
            record["origin_fingerprint"] = origin
            records[origin] = record

    sources = defaultdict(Counter)
    dates = []
    for record in records.values():
        sources[record["agent"]][record["locator"]["file"]] += 1
        if record["timestamp"]:
            dates.append(datetime.fromisoformat(record["timestamp"]).date().isoformat())
    manifest = {
        "generated_at": datetime.now(UTC).isoformat(),
        "time_window": {
            "from": min(dates, default=None),
            "to": max(dates, default=None),
        },
        "sources": [
            {
                "agent": agent,
                "status": "available",
                "path_probed": path,
                "record_count": count,
                "note": "",
            }
            for agent, paths in sorted(sources.items())
            for path, count in sorted(paths.items())
        ],
    }
    return {"coverage_manifest": manifest, "records": list(records.values())}


def write_retrieval_bundle(path: Path, bundle: dict) -> None:
    """Publish an object bundle only if the retro auditor can load its serialized size."""
    data = (
        json.dumps(bundle, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(
            f"{path}: bundle exceeds maximum file size of {MAX_FILE_BYTES} bytes"
        )
    atomic_write_bytes(path, data)
