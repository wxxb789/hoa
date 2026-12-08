"""Join external review, CI, and orchestration outcomes onto extracted history spans and skeletons."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..io import iter_jsonl
from .redact import RegexPatterns, redact_text

ALLOWED_JOIN_KEYS: frozenset[str] = frozenset(
    {"session_id", "branch", "pr", "commit", "task_id", "repo", "project"}
)

CLEAN_OUTCOME_LABELS: frozenset[str] = frozenset(
    {"clean_merged", "clean", "approved", "review_approved", "ci_passed", "passed"}
)

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_NUMERIC_PR_RE = re.compile(r"^#?(\d+)$")
_WS_RUN_RE = re.compile(r"\s+")
_SENSITIVE_QUERY_KEY_RE = re.compile(
    r"(?i)(?:^|[_-])(?:token|sig|signature|secret|key|auth|password|passwd|pwd|credential|jwt|sas|se|sp|sv|sr|st|spr|x-amz-signature|x-amz-credential|x-amz-security-token|x-goog-signature|x-goog-credential)$"
)


@dataclass(frozen=True)
class OutcomeRecord:
    """Validated, redacted external outcome ready to join onto sessions."""

    join_key: dict[str, str]
    outcome: str
    is_negative: bool
    summary: str
    severity: str | None = None
    source: str | None = None
    url: str | None = None
    timestamp: str | None = None

    def to_metadata(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "outcome": self.outcome,
            "is_negative": self.is_negative,
            "summary": self.summary,
        }
        for key, value in (
            ("severity", self.severity),
            ("source", self.source),
            ("url", self.url),
            ("timestamp", self.timestamp),
        ):
            if value is not None:
                payload[key] = value
        return payload

    def format_block(self) -> str:
        polarity = "negative" if self.is_negative else "clean"
        parts = [f"outcome={self.outcome}", f"polarity={polarity}"]
        for key, value in (
            ("severity", self.severity),
            ("source", self.source),
            ("timestamp", self.timestamp),
            ("url", self.url),
        ):
            if value is not None:
                parts.append(f"{key}={value}")
        header = " | ".join(parts)
        if self.summary:
            return f"[EXTERNAL_OUTCOME]\n{header}\n{self.summary}\n[/EXTERNAL_OUTCOME]"
        return f"[EXTERNAL_OUTCOME]\n{header}\n[/EXTERNAL_OUTCOME]"


def _sanitize_header_text(value: str, extra_redact: RegexPatterns | None) -> str:
    """Redact and flatten internal whitespace/newlines for single-line header fields."""
    return _WS_RUN_RE.sub(" ", redact_text(value, extra_redact)).strip()


def _sanitize_url(value: str, extra_redact: RegexPatterns | None) -> str:
    """Scrub embedded URL userinfo and signed/credential query parameters, then apply redaction."""
    collapsed = _WS_RUN_RE.sub(" ", value).strip()
    try:
        parts = urlsplit(collapsed)
    except ValueError:
        return _sanitize_header_text(collapsed, extra_redact)
    if parts.scheme and parts.netloc:
        netloc = parts.netloc
        if "@" in netloc:
            _, hostport = netloc.rsplit("@", 1)
            netloc = f"<REDACTED_AUTH>@{hostport}"
        query = parts.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            scrubbed = [
                (k, "<REDACTED_QUERY>" if _SENSITIVE_QUERY_KEY_RE.search(k) else v)
                for k, v in pairs
            ]
            query = urlencode(scrubbed, safe="<>")
        collapsed = urlunsplit(
            (parts.scheme, netloc, parts.path, query, parts.fragment)
        )
    return _sanitize_header_text(collapsed, extra_redact)


def _normalize_scalar(value: object, *, label: str) -> str:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a non-empty string or integer, got bool")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{label} must be non-empty")
        return stripped
    raise ValueError(
        f"{label} must be a non-empty string or integer, got {type(value).__name__}"
    )


def _optional_header_str(
    row: Mapping[str, object],
    field: str,
    *,
    loc: str,
    extra_redact: RegexPatterns | None,
    is_url: bool = False,
) -> str | None:
    if field not in row or row[field] is None:
        return None
    val = row[field]
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{loc}: '{field}' must be a non-empty string when provided")
    cleaned = (
        _sanitize_url(val, extra_redact)
        if is_url
        else _sanitize_header_text(val, extra_redact)
    )
    return cleaned or None


def _normalize_pr(value: str) -> str:
    match = _NUMERIC_PR_RE.fullmatch(value.strip())
    return match.group(1) if match else value.strip()


def _classify_is_negative(outcome: str, explicit: object, *, loc: str) -> bool:
    if explicit is not None:
        if not isinstance(explicit, bool):
            raise ValueError(f"{loc}: 'is_negative' must be a boolean when provided")
        return explicit
    return outcome.strip().casefold() not in CLEAN_OUTCOME_LABELS


def load_outcomes(
    path: Path, *, extra_redact: RegexPatterns | None = None
) -> list[OutcomeRecord]:
    """Load, validate, and redact external outcome records from JSONL (fail-closed)."""
    outcomes: list[OutcomeRecord] = []
    for index, row in enumerate(iter_jsonl(path), start=1):
        loc = f"{path}:record {index}"
        raw_key = row.get("join_key")
        if not isinstance(raw_key, dict) or not raw_key:
            raise ValueError(f"{loc}: 'join_key' must be a non-empty JSON object")
        join_key: dict[str, str] = {}
        for k, v in raw_key.items():
            if not isinstance(k, str) or k not in ALLOWED_JOIN_KEYS:
                allowed = ", ".join(sorted(ALLOWED_JOIN_KEYS))
                raise ValueError(
                    f"{loc}: unsupported join_key field {k!r} (allowed: {allowed})"
                )
            join_key[k] = _normalize_scalar(v, label=f"{loc}: join_key.{k}")

        raw_outcome = row.get("outcome")
        if not isinstance(raw_outcome, str) or not raw_outcome.strip():
            raise ValueError(f"{loc}: 'outcome' must be a non-empty string")
        is_negative = _classify_is_negative(
            raw_outcome, row.get("is_negative"), loc=loc
        )
        outcome_label = _sanitize_header_text(raw_outcome, extra_redact)
        if not outcome_label:
            raise ValueError(f"{loc}: 'outcome' must be a non-empty string")

        raw_summary = row.get("summary")
        if not isinstance(raw_summary, str):
            raise ValueError(f"{loc}: 'summary' must be a string")
        summary = redact_text(raw_summary, extra_redact).strip()

        severity = _optional_header_str(
            row, "severity", loc=loc, extra_redact=extra_redact
        )
        source = _optional_header_str(row, "source", loc=loc, extra_redact=extra_redact)
        url = _optional_header_str(
            row, "url", loc=loc, extra_redact=extra_redact, is_url=True
        )
        timestamp = _optional_header_str(
            row, "timestamp", loc=loc, extra_redact=extra_redact
        )

        outcomes.append(
            OutcomeRecord(
                join_key=join_key,
                outcome=outcome_label,
                is_negative=is_negative,
                summary=summary,
                severity=severity,
                source=source,
                url=url,
                timestamp=timestamp,
            )
        )
    return outcomes


def _record_field(record: Mapping[str, object], field: str) -> str | None:
    """Resolve a join_key field on a span or skeleton (checking nested metadata fallback)."""
    meta = record.get("metadata")
    meta_dict = meta if isinstance(meta, Mapping) else {}

    def _pick(name: str) -> object:
        if name in record and record[name] is not None:
            return record[name]
        if name in meta_dict and meta_dict[name] is not None:
            return meta_dict[name]
        return None

    val: object
    if field == "session_id":
        val = _pick("session_id")
        if val is None:
            val = _pick("id")
    elif field == "repo":
        val = _pick("repo")
        if val is None:
            val = _pick("project")
    elif field == "project":
        val = _pick("project")
        if val is None:
            val = _pick("repo")
    else:
        val = _pick(field)

    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return str(val)
    if isinstance(val, str):
        stripped = val.strip()
        return stripped or None
    return None


def _values_match(field: str, record_value: str, key_value: str) -> bool:
    if field == "pr":
        return _normalize_pr(record_value) == _normalize_pr(key_value)
    if field == "commit":
        if record_value == key_value:
            return True
        if _HEX_SHA_RE.fullmatch(record_value) and _HEX_SHA_RE.fullmatch(key_value):
            r_low, k_low = record_value.lower(), key_value.lower()
            return r_low.startswith(k_low) or k_low.startswith(r_low)
        return False
    return record_value == key_value


def _session_matches_join_key(
    records: Sequence[Mapping[str, object]],
    join_key: Mapping[str, str],
) -> bool:
    """Match a session's records (spans + optional skeleton) with strict AND and conflict rejection."""
    if not records:
        return False
    for field, expected in join_key.items():
        observed = [
            val for rec in records if (val := _record_field(rec, field)) is not None
        ]
        if not observed:
            return False
        if not all(_values_match(field, val, expected) for val in observed):
            return False
    return True


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _is_settlement_span(span: Mapping[str, object]) -> bool:
    pivot_kinds = span.get("pivot_kinds")
    if isinstance(pivot_kinds, list) and "settlement" in pivot_kinds:
        return True
    return span.get("is_settlement") is True


def _span_target_rank(
    orig_idx: int, span: Mapping[str, object]
) -> tuple[int, int, int, int]:
    is_settlement = 1 if _is_settlement_span(span) else 0
    end_pos = _optional_int(span.get("l_end"))
    if end_pos is None:
        end_pos = _optional_int(span.get("turn_end"))
    start_pos = _optional_int(span.get("l_start"))
    if start_pos is None:
        start_pos = _optional_int(span.get("turn_start"))
    return (
        is_settlement,
        end_pos if end_pos is not None else -1,
        start_pos if start_pos is not None else -1,
        orig_idx,
    )


def _validate_history_record(
    record: Mapping[str, object], *, loc: str, is_skeleton: bool
) -> str:
    text = record.get("text")
    if not isinstance(text, str):
        raise ValueError(f"{loc}: record missing string 'text' field")
    existing = record.get("external_outcomes")
    if existing is not None:
        if not isinstance(existing, list) or not all(
            isinstance(item, dict) for item in existing
        ):
            raise ValueError(
                f"{loc}: 'external_outcomes' must be a list of JSON objects when present"
            )
    if is_skeleton:
        sid = _record_field(record, "session_id")
        if not sid:
            raise ValueError(
                f"{loc}: skeleton record missing non-empty 'id' or 'session_id'"
            )
        return sid
    raw_kinds = record.get("pivot_kinds")
    if raw_kinds is not None and not isinstance(raw_kinds, list):
        raise ValueError(f"{loc}: 'pivot_kinds' must be a list when present")
    raw_sid = record.get("session_id")
    if raw_sid is None:
        raise ValueError(f"{loc}: span record missing top-level 'session_id'")
    return _normalize_scalar(raw_sid, label=f"{loc}: session_id")


def _apply_outcomes(
    record: Mapping[str, object],
    outcomes: Sequence[OutcomeRecord],
    *,
    promote_pivot: bool,
) -> tuple[dict[str, object], bool]:
    """Attach external outcomes idempotently to a shallow copy; return (updated, promoted)."""
    updated = dict(record)
    raw_existing = updated.get("external_outcomes")
    existing_outcomes: list[object] = (
        list(raw_existing) if isinstance(raw_existing, list) else []
    )
    existing_fingerprints = {
        json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False)
        for item in existing_outcomes
        if isinstance(item, dict)
    }

    new_outcomes: list[OutcomeRecord] = []
    for item in outcomes:
        meta = item.to_metadata()
        fp = json.dumps(meta, sort_keys=True, ensure_ascii=False, allow_nan=False)
        if fp in existing_fingerprints:
            continue
        existing_fingerprints.add(fp)
        existing_outcomes.append(meta)
        new_outcomes.append(item)

    if new_outcomes:
        blocks = "\n".join(item.format_block() for item in new_outcomes)
        base_text = str(updated["text"])
        if base_text:
            sep = "" if base_text.endswith("\n") else "\n"
            updated["text"] = f"{base_text}{sep}{blocks}"
        else:
            updated["text"] = blocks
        updated["external_outcomes"] = existing_outcomes

    promoted = False
    has_negative = any(item.is_negative for item in outcomes)
    if promote_pivot and has_negative:
        was_pivot = bool(updated.get("has_pivot"))
        updated["has_pivot"] = True
        if not was_pivot:
            promoted = True
        raw_kinds = updated.get("pivot_kinds")
        existing_kinds = (
            [str(k) for k in raw_kinds] if isinstance(raw_kinds, list) else []
        )
        updated["pivot_kinds"] = sorted({*existing_kinds, "external_outcome"})
    return updated, promoted


def _serialize_jsonl(rows: Iterable[Mapping[str, object]], *, label: str) -> str:
    """Serialize all rows up front so NaN/type errors fail before touching any destination."""
    try:
        return "".join(
            json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"failed to serialize {label}: {exc}") from exc


def _atomic_write_text(path: Path, payload: str) -> None:
    """Atomically write serialized text to ``path`` via sibling temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as dest:
            dest.write(payload)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _check_output_aliases(
    spans_path: Path,
    outcomes_path: Path,
    out_path: Path,
    skeletons_path: Path | None,
    skeletons_out_path: Path | None,
) -> None:
    """Reject unsafe output path collisions while allowing intentional in-place spans/skeletons update."""
    res_spans = spans_path.resolve()
    res_outcomes = outcomes_path.resolve()
    res_out = out_path.resolve()
    if res_out == res_outcomes:
        raise ValueError("--out must not point to the same file as --outcomes")
    if skeletons_path is not None and skeletons_out_path is not None:
        res_skel = skeletons_path.resolve()
        res_skel_out = skeletons_out_path.resolve()
        if res_skel_out == res_outcomes:
            raise ValueError(
                "--skeletons-out must not point to the same file as --outcomes"
            )
        if res_skel_out == res_out:
            raise ValueError(
                "--out and --skeletons-out must not point to the same file"
            )
        if res_out == res_skel:
            raise ValueError("--out must not overwrite --skeletons")
        if res_skel_out == res_spans:
            raise ValueError("--skeletons-out must not overwrite --spans")


def enrich_history(
    spans_path: Path,
    outcomes_path: Path,
    out_path: Path,
    *,
    skeletons_path: Path | None = None,
    skeletons_out_path: Path | None = None,
    redact_regexes: Iterable[str] = (),
) -> dict[str, int]:
    """Enrich extracted spans (and optional skeletons) with external outcomes."""
    if (skeletons_path is None) != (skeletons_out_path is None):
        raise ValueError("--skeletons and --skeletons-out must be provided together")
    _check_output_aliases(
        spans_path, outcomes_path, out_path, skeletons_path, skeletons_out_path
    )
    try:
        extra_redact = tuple(re.compile(pattern) for pattern in redact_regexes)
    except re.PatternError as exc:
        raise ValueError(f"invalid --redact-regex: {exc}") from exc

    outcomes = load_outcomes(outcomes_path, extra_redact=extra_redact)

    spans: list[dict[str, object]] = list(iter_jsonl(spans_path))
    sessions: dict[str, list[tuple[int, dict[str, object]]]] = {}
    for idx, span in enumerate(spans):
        sid = _validate_history_record(
            span, loc=f"{spans_path}:record {idx + 1}", is_skeleton=False
        )
        sessions.setdefault(sid, []).append((idx, span))

    skeletons: list[dict[str, object]] = []
    skeleton_sids: list[str] = []
    skeletons_by_sid: dict[str, list[dict[str, object]]] = {}
    if skeletons_path is not None:
        skeletons = list(iter_jsonl(skeletons_path))
        for idx, skel in enumerate(skeletons):
            sid = _validate_history_record(
                skel, loc=f"{skeletons_path}:record {idx + 1}", is_skeleton=True
            )
            skeleton_sids.append(sid)
            skeletons_by_sid.setdefault(sid, []).append(skel)

    all_sids: list[str] = list(sessions.keys())
    for sid in skeletons_by_sid:
        if sid not in sessions:
            all_sids.append(sid)

    session_records: dict[str, list[dict[str, object]]] = {
        sid: [sp for _, sp in sessions.get(sid, ())] + skeletons_by_sid.get(sid, [])
        for sid in all_sids
    }

    session_outcome_indices: dict[str, list[int]] = {}
    matched_outcome_indices: set[int] = set()

    for out_idx, outcome in enumerate(outcomes):
        key_sid = outcome.join_key.get("session_id")
        if key_sid is not None:
            candidate_sids = [key_sid] if key_sid in session_records else []
        else:
            candidate_sids = all_sids
        for sid in candidate_sids:
            if _session_matches_join_key(session_records[sid], outcome.join_key):
                session_outcome_indices.setdefault(sid, []).append(out_idx)
                matched_outcome_indices.add(out_idx)

    enriched_spans: list[dict[str, object]] = list(spans)
    span_sessions_enriched = 0
    pivots_promoted = 0
    for sid, matched_ids in session_outcome_indices.items():
        if sid not in sessions:
            continue
        span_sessions_enriched += 1
        target_idx, target_span = max(
            sessions[sid], key=lambda item: _span_target_rank(item[0], item[1])
        )
        updated, promoted = _apply_outcomes(
            target_span, [outcomes[i] for i in matched_ids], promote_pivot=True
        )
        enriched_spans[target_idx] = updated
        if promoted:
            pivots_promoted += 1

    enriched_skeletons: list[dict[str, object]] = []
    skeletons_enriched = 0
    if skeletons_path is not None:
        for skel, sid in zip(skeletons, skeleton_sids, strict=True):
            matched_ids = session_outcome_indices.get(sid, ())
            if matched_ids:
                updated_skel, _ = _apply_outcomes(
                    skel, [outcomes[i] for i in matched_ids], promote_pivot=False
                )
                enriched_skeletons.append(updated_skel)
                skeletons_enriched += 1
            else:
                enriched_skeletons.append(skel)

    # Serialize all outputs before replacing any destination file (all-or-nothing validation).
    spans_payload = _serialize_jsonl(enriched_spans, label=str(out_path))
    skeletons_payload = (
        _serialize_jsonl(enriched_skeletons, label=str(skeletons_out_path))
        if skeletons_path is not None and skeletons_out_path is not None
        else None
    )
    _atomic_write_text(out_path, spans_payload)
    if skeletons_out_path is not None and skeletons_payload is not None:
        _atomic_write_text(skeletons_out_path, skeletons_payload)

    summary: dict[str, int] = {
        "spans_in": len(spans),
        "spans_out": len(enriched_spans),
        "sessions_enriched": span_sessions_enriched,
        "outcomes_loaded": len(outcomes),
        "outcomes_matched": len(matched_outcome_indices),
        "outcomes_unmatched": len(outcomes) - len(matched_outcome_indices),
        "pivots_promoted": pivots_promoted,
    }
    if skeletons_path is not None:
        summary["skeletons_in"] = len(skeletons)
        summary["skeletons_out"] = len(enriched_skeletons)
        summary["skeletons_enriched"] = skeletons_enriched

    return summary
