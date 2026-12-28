"""Read local profile evidence without treating source gaps as zero observations."""

from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..history import agy_log
from ..history.gdd_artifacts import MACHINE_REVIEW_MARKER
from ..history.redact import redact_text
from ..history.usage import (
    parse_agy_root,
    parse_claude_roots,
    parse_codex_roots,
    parse_omp_root,
    read_gdd_ledger,
    read_gdd_run_states,
)
from ..io import loads_quoted_strict_json
from .cohort import CohortInputs, fixture_path
from .models import ROLES, record_from_mapping
from .profile_transcripts import observe_transcript
from .rates import RateTable, price_record, summarize_cost

ORIGINS = ("measured", "synthetic")
SIGNAL_KINDS = ("correction", "waste", "automation")
TRIAGE_STATES = ("needs-owner", "delegable", "progressing", "missing-evidence")
USAGE_FIELDS = (
    "input_tokens",
    "injected_tokens",
    "catalog_tokens",
    "output_tokens",
    "total_tokens",
    "turns",
    "spend_usd",
)
TIME_FIELDS = ("human_seconds", "autonomous_seconds", "wall_seconds")
REVIEW_FIELDS = ("independent_findings", "recorded_findings", "tokens", "spend_usd")
REWORK_FIELDS = ("turns", "tokens")
_INCOMPLETE_ROUTING = (
    "Complete routing evidence has not been recorded; reconcile it before proceeding."
)


def text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _text(value: object, name: str) -> str:
    if (result := text(value)) is None:
        raise ValueError(f"{name}: expected a nonempty string")
    return result


def _number(value: object, name: str, *, count: bool = False) -> int | float | None:
    if value is None:
        return None
    if (
        type(value) not in (int, float)
        or (count and type(value) is not int)
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(
            f"{name}: expected a finite nonnegative {'integer' if count else 'number'}"
        )
    return value


def _record(value: object, name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name}: expected an object")
    return value


def _list(value: object, name: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{name}: expected an array")
    return value


def _metrics(row: object, fields: tuple[str, ...], name: str) -> dict:
    row = _record(row, name)
    return {
        key: _number(
            row.get(key), f"{name}.{key}", count=not key.endswith(("_usd", "_seconds"))
        )
        for key in fields
    }


def _spend_provenance(row: dict, spend: int | float | None) -> str | None:
    if "spend_provenance" not in row:
        return "recorded" if spend is not None else None
    value = row["spend_provenance"]
    return "unknown" if value is None else _text(value, "spend_provenance")


def _boolean(value: object, name: str) -> bool | None:
    if value is not None and type(value) is not bool:
        raise ValueError(f"{name}: expected a boolean")
    return value


def _ref(source: str, ref: str, summary: str) -> dict:
    return {"source": source, "ref": ref, "summary": redact_text(summary)}


@dataclass(slots=True)
class Session:
    metrics: dict = field(default_factory=dict)
    complete: bool = False
    structured_complete: bool = False
    refs: list[dict] = field(default_factory=list)

    def update(self, values: dict, ref: dict) -> None:
        for key, value in values.items():
            if value is None:
                continue
            if key in self.metrics and self.metrics[key] != value:
                raise ValueError(
                    f"conflicting session {key} observations at {ref['ref']}"
                )
            self.metrics[key] = value
        if ref not in self.refs:
            self.refs.append(ref)


@dataclass(slots=True)
class Evidence:
    sessions: dict[str, Session] = field(default_factory=dict)
    reviews: dict[tuple[str, int | None], dict] = field(default_factory=dict)
    signals: dict[tuple[str, str], list[dict]] = field(
        default_factory=lambda: defaultdict(list)
    )
    structured_coverage: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    native_coverage: dict[str, dict[str, set[str]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(set))
    )
    incomplete_detectors: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    triage: dict[str, dict] = field(default_factory=dict)
    _routes: dict[str, list[tuple[str, str, dict]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    routing_complete: set[str] = field(default_factory=set)
    incomplete: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    guard_rates: list[dict] = field(default_factory=list)
    review_receipts: list[dict] = field(default_factory=list)
    ledger_runs: dict[str, set[tuple[str, str, int | None]]] = field(
        default_factory=lambda: defaultdict(set)
    )
    gdd_states: dict[str, list[tuple[str, int | None, dict]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    sources: list[dict] = field(default_factory=list)
    origins: set[str] = field(default_factory=set)
    paths: set[Path] = field(default_factory=set)

    def origin(self, value: object) -> None:
        if value is not None:
            if value not in ORIGINS:
                raise ValueError(f"invalid input data_origin: {value!r}")
            self.origins.add(value)

    def source(
        self, kind: str, path: Path, records: int, *, errors: list[str] | None = None
    ) -> None:
        self.sources.append(
            {
                "source": kind,
                "path": path.as_posix(),
                "records": records,
                "status": "incomplete" if errors else "read",
                "errors": errors or [],
            }
        )

    def signal(self, signal_id: str, kind: str, sid: str, ref: dict, **details) -> None:
        entry = {"session_id": sid, "evidence_ref": ref, **details}
        entries = self.signals[signal_id, kind]
        if entry not in entries:
            entries.append(entry)

    def review(self, sid: str, number: int | None, metrics: dict, ref: dict) -> None:
        row = self.reviews.setdefault(
            (sid, number),
            {
                "session_id": sid,
                "round": number,
                "evidence_refs": [],
                **dict.fromkeys(REVIEW_FIELDS),
                "spend_provenance": None,
            },
        )
        for key, value in metrics.items():
            if value is not None:
                if row.get(key) is not None and row[key] != value:
                    raise ValueError(
                        f"conflicting review {key} observations at {ref['ref']}"
                    )
                row[key] = value
        if ref not in row["evidence_refs"]:
            row["evidence_refs"].append(ref)

    def route(
        self, sid: str, state: str, rationale: str, ref: dict, *, complete: bool | None
    ) -> None:
        if complete is False or state == "missing-evidence":
            self.incomplete[sid].append(ref)
        elif complete:
            self.routing_complete.add(sid)
        self._routes[sid].append((state, rationale, ref))

    def resolve_completeness(self) -> None:
        for sid, observations in self._routes.items():
            state, rationale = min(
                (status, reason) for status, reason, _ in observations
            )
            refs = [ref for _, _, ref in observations]
            if any(observed != state for observed, _, _ in observations):
                self.incomplete[sid].extend(refs)
                state = "missing-evidence"
                rationale = "Recorded routing evidence conflicts; reconcile it before proceeding."
            else:
                session = self.sessions.get(sid)
                routing_complete = sid in self.routing_complete or (
                    session is not None and session.structured_complete
                )
                if state in {"delegable", "progressing"} and (
                    sid in self.incomplete or not routing_complete
                ):
                    state, rationale = "missing-evidence", _INCOMPLETE_ROUTING
            refs.extend(self.incomplete.get(sid, ()))
            distinct_refs = {
                (ref["source"], ref["ref"], ref["summary"]): ref for ref in refs
            }
            self.triage[sid] = {
                "id": sid,
                "state": state,
                "rationale": rationale,
                "evidence_refs": [distinct_refs[key] for key in sorted(distinct_refs)],
            }
        self._routes.clear()
        for sid, refs in self.incomplete.items():
            if (session := self.sessions.get(sid)) is not None:
                session.complete = False
                for ref in refs:
                    session.update({}, ref)


def _json_rows(path: Path, *, receipt: bool = False) -> list[tuple[dict, str]]:
    """JSON object/array, JSONL, or a GDD machine review marker when requested."""
    if path.suffix.casefold() in (".jsonl", ".ndjson"):
        with path.open(encoding="utf-8-sig") as handle:
            return [
                (
                    _record(loads_quoted_strict_json(line), f"{path}:{number}"),
                    f"{path.as_posix()}:{number}",
                )
                for number, line in enumerate(handle, 1)
                if line.strip()
            ]
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return []
    value = (
        _posted_review(raw)
        if receipt and raw.startswith((f"{MACHINE_REVIEW_MARKER} ", "<!--"))
        else loads_quoted_strict_json(raw)
    )
    if isinstance(value, list):
        return [
            (_record(row, f"{path}#{i}"), f"{path.as_posix()}#{i}")
            for i, row in enumerate(value, 1)
        ]
    return [(_record(value, str(path)), path.as_posix())]


def _posted_review(body: str) -> object:
    if body.startswith("<!--") and body.endswith("-->"):
        body = body[4:-3].strip()
    marker, separator, content = body.partition(" ")
    if marker != MACHINE_REVIEW_MARKER or not separator:
        raise ValueError(f"missing {MACHINE_REVIEW_MARKER} marker")
    return loads_quoted_strict_json(content)


def _structured_rows(rows: list[tuple[dict, str]], evidence: Evidence):
    for row, ref in rows:
        evidence.origin(row.get("data_origin"))
        if "observations" not in row:
            yield row, ref
            continue
        for index, item in enumerate(_list(row["observations"], "observations"), 1):
            locator = f"{ref}#observations/{index}"
            observation = _record(item, locator)
            evidence.origin(observation.get("data_origin"))
            yield observation, locator


def _structured_review(evidence: Evidence, sid: str, row: dict, ref: dict) -> None:
    number = _number(row.get("round"), "review round", count=True)
    if not number:
        raise ValueError("expected a positive review round")
    metrics = _metrics(row, REVIEW_FIELDS, "review_rounds")
    metrics["spend_provenance"] = _spend_provenance(row, metrics["spend_usd"])
    evidence.review(sid, number, metrics, ref)


def _observation(evidence: Evidence, source: str, row: dict, locator: str) -> None:
    sid = _text(row.get("session_id"), f"{locator}: session_id")
    ref = _ref(source, locator, f"Structured observation for {sid}")
    session = evidence.sessions.setdefault(sid, Session())
    complete = _boolean(row.get("complete"), "complete")
    session.complete |= complete is True
    session.structured_complete |= complete is True
    if complete is False:
        evidence.incomplete[sid].append(ref)
    values = {}
    if "usage" in row:
        raw_usage = _record(row["usage"], "usage")
        usage = _metrics(raw_usage, USAGE_FIELDS, "usage")
        input_tokens, output_tokens = usage["input_tokens"], usage["output_tokens"]
        if input_tokens is not None and output_tokens is not None:
            total = input_tokens + output_tokens
            if usage["total_tokens"] not in (None, total):
                raise ValueError(
                    "usage.total_tokens differs from input_tokens + output_tokens"
                )
            usage["total_tokens"] = total
        for key in ("injected_tokens", "catalog_tokens"):
            if (
                input_tokens is not None
                and usage[key] is not None
                and usage[key] > input_tokens
            ):
                raise ValueError(f"usage.{key} exceeds input_tokens")
        values.update(usage)
        values["spend_provenance"] = _spend_provenance(raw_usage, usage["spend_usd"])
    if "time" in row:
        values.update(_metrics(row["time"], TIME_FIELDS, "time"))
    if "rework" in row:
        values.update(
            {
                f"rework_{key}": value
                for key, value in _metrics(
                    row["rework"], REWORK_FIELDS, "rework"
                ).items()
            }
        )
    values["first_pass_accepted"] = _boolean(
        row.get("first_pass_accepted"), "first_pass_accepted"
    )
    if "cohort" in row:
        cohort = _record(row["cohort"], "cohort")
        values["cohort"] = {
            **{key: text(cohort.get(key)) for key in ("task", "baseline", "model")},
            "quality": _number(cohort.get("quality"), "cohort.quality"),
            "quality_metric": text(cohort.get("quality_metric")),
            "verified": _boolean(cohort.get("verified"), "cohort.verified") is True,
        }
    session.update(values, ref)
    for item in _list(row.get("review_rounds", []), "review_rounds"):
        _structured_review(evidence, sid, _record(item, "review round"), ref)
    if "round" in row and source == "review-receipt":
        _structured_review(evidence, sid, row, ref)
    if "signals" in row:
        detector = "digest-observations" if source == "digest" else source
        evidence.structured_coverage[detector].add(sid)
        for index, signal in enumerate(_list(row["signals"], "signals")):
            signal = _record(signal, "signal")
            kind = _text(signal.get("kind"), "signal.kind")
            if kind not in SIGNAL_KINDS:
                raise ValueError(f"unknown signal kind: {kind!r}")
            signal_ref = _ref(
                source,
                f"{locator}/signals/{index}",
                _text(signal.get("summary"), "signal.summary"),
            )
            evidence.signal(
                _text(signal.get("id"), "signal.id"),
                kind,
                sid,
                signal_ref,
                detector=detector,
                origin_fingerprint=text(signal.get("origin_fingerprint")),
            )
    if "triage" in row:
        triage = _record(row["triage"], "triage")
        state = _text(triage.get("state"), "triage.state")
        if state not in TRIAGE_STATES:
            raise ValueError(f"unknown triage state: {state!r}")
        rationale = _text(
            triage.get("rationale", f"Recorded routing state: {state}."),
            "triage.rationale",
        )
        ref = _ref(source, locator, rationale)
        routing_complete = _boolean(
            triage.get("evidence_complete"), "triage.evidence_complete"
        )
        evidence.route(
            sid, state, redact_text(rationale), ref, complete=routing_complete
        )


def _complete_sum(records: list, key: str) -> int | float | None:
    values = [getattr(record, key) for record in records]
    return sum(values) if values and None not in values else None


def _runtime(rows: list[tuple[dict, str]]) -> str | None:
    types = {row.get("type") for row, _ in rows if isinstance(row.get("type"), str)}
    if types & {
        "session_meta",
        "token_usage_record",
        "thread.started",
        "turn.started",
        "turn.completed",
        "turn_context",
        "event_msg",
        "response_item",
        "item.completed",
        "item.started",
        "turn.failed",
    }:
        return "codex"
    if types & {"session", "model_change", "message", "message_end"}:
        return "omp/pi"
    if types & {"assistant", "result"} or any(
        row.get("type") == "user" and isinstance(row.get("message"), dict)
        for row, _ in rows
    ):
        return "claude"
    return None


def _native_sessions(
    evidence: Evidence,
    path: Path,
    kind: str,
    table: RateTable,
    rows: list[tuple[dict, str]],
    row_errors: Sequence[str] = (),
) -> dict[str, dict]:
    evidence.paths.add(path)
    files = [(path, path)]
    if kind == "omp/pi":
        raw, stats = parse_omp_root(path.parent, files)
    elif kind == "claude":
        [(raw, stats)] = parse_claude_roots([(path.parent, path.name, files)])
    elif kind == "codex":
        [(raw, stats)] = parse_codex_roots([(path.parent, path.name, files)])
    elif kind == "agy":
        raw, stats = parse_agy_root(path.parent, files)
    else:
        raw, stats = read_gdd_run_states(path.parent, files)
    errors = [*stats["errors"], *row_errors]
    evidence.source(kind, path, len(raw), errors=errors)
    by_session = defaultdict(list)
    for row in raw:
        evidence.origin(row.get("data_origin"))
        # Some adapters fall back to the bare filename. It is not a cross-file identity.
        sid = row["session_id"]
        if sid == path.name:
            sid = path.as_posix()
        by_session[sid].append(price_record(record_from_mapping(row), table))
    usage = {}
    for sid, records in by_session.items():
        state = rows[0][0] if kind == "gdd-run" else None
        partial = state is not None and state.get("turns_partial") is True
        values = (
            {}
            if errors or partial
            else {
                field: _complete_sum(records, field)
                for field in ("input_tokens", "output_tokens", "total_tokens")
            }
        )
        if not errors:
            if not partial and (state is None or state.get("cost_partial") is not True):
                cost = summarize_cost(records, table)
                if cost["total_usd"] is not None:
                    values.update(
                        spend_usd=cost["total_usd"], spend_provenance=cost["provenance"]
                    )
            if (
                state is not None
                and state.get("state") in {"done", "failed", "killed"}
                and not state.get("stale_recovered")
            ):
                # Dispatch-to-exit elapsed time is not operator time or summed model latency.
                if records[0].latency_ms is not None:
                    values["wall_seconds"] = records[0].latency_ms / 1_000
                turns = (
                    _number(state.get("turns"), "GDD run turns", count=True)
                    if not partial
                    else None
                )
                evidence.gdd_states[path.parent.name].append(
                    (sid, turns, _ref(kind, path.as_posix(), "Terminal GDD run state."))
                )
            if kind == "claude" and len(by_session) == 1:
                _claude_result_metrics(rows, values)
            if kind in ("agy", "omp/pi") and len(by_session) == 1:
                values.update(stats["session_facts"])
            if kind in ("omp/pi", "claude") and all(
                record.snapshot_mode == "delta"
                and record.has_usage
                and record.total_tokens is not None
                for record in records
            ):
                values["turns"] = len(records)
            if all(record.role in ROLES for record in records):
                rework = [record for record in records if record.role == "rework"]
                if all(record.snapshot_mode == "delta" for record in rework):
                    values["rework_turns"] = len(rework)
                values["rework_tokens"] = (
                    _complete_sum(rework, "total_tokens") if rework else 0
                )
        ref = _ref(kind, path.as_posix(), f"Usage for {sid}")
        evidence.sessions.setdefault(sid, Session()).update(values, ref)
        if errors:
            evidence.incomplete[sid].append(ref)
        usage[sid] = values
    transcript = observe_transcript(
        kind, rows, path.as_posix(), usage, clean=not errors
    )
    if transcript:
        for detector in transcript.incomplete_detectors:
            evidence.incomplete_detectors[detector].add(transcript.session_id)
    if transcript and (
        transcript.complete or transcript.incomplete or transcript.observations
    ):
        sid = transcript.session_id
        session = evidence.sessions.setdefault(sid, Session())
        session.complete |= transcript.complete
        if transcript.incomplete:
            evidence.incomplete[sid].append(
                _ref(kind, path.as_posix(), "Native transcript evidence is incomplete.")
            )
        if transcript.complete:
            for detector in transcript.observable:
                evidence.native_coverage[detector][kind].add(sid)
            session.update(
                {},
                _ref(
                    kind,
                    path.as_posix(),
                    "Native transcript scanned with explicit session coverage.",
                ),
            )
        for signal_id, signal_kind, locator, summary in sorted(transcript.observations):
            ref = _ref(kind, locator, summary)
            evidence.signal(signal_id, signal_kind, sid, ref, detector=kind)
            session.update({}, ref)
    return usage


def _claude_result_metrics(rows: list[tuple[dict, str]], values: dict) -> None:
    results = [row for row, _ in rows if row.get("type") == "result"]
    if len(results) != 1:
        return
    result = results[0]
    duration = _number(result.get("duration_ms"), "Claude duration_ms")
    if duration is not None:
        values["wall_seconds"] = duration / 1_000
    cost = _number(result.get("total_cost_usd"), "Claude total_cost_usd")
    if cost is not None:
        values.update(spend_usd=cost, spend_provenance="runtime-reported")


def _session_file(evidence: Evidence, path: Path, table: RateTable) -> dict[str, dict]:
    if path.suffix.casefold() == ".sqlite":
        return _native_sessions(evidence, path, "codex", table, [])
    errors = []
    first_error = None
    if path.suffix.casefold() in (".jsonl", ".ndjson"):
        rows = []
        with path.open(encoding="utf-8-sig") as handle:
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                locator = f"{path.as_posix()}:{number}"
                try:
                    rows.append(
                        (_record(loads_quoted_strict_json(line), locator), locator)
                    )
                except ValueError as exc:
                    if first_error is None:
                        first_error = exc
                    errors.append(f"{locator}: invalid JSONL object")
                    # Positive observations before a gap are usable; a loop must not cross it.
                    rows.append(({}, locator))
    else:
        rows = _json_rows(path)
    if agy_log.is_transcript(path):
        return _native_sessions(evidence, path, "agy", table, rows, errors)
    if (
        path.name == "state.json"
        and len(rows) == 1
        and {"agent", "state"} <= rows[0][0].keys()
    ):
        return _native_sessions(evidence, path, "gdd-run", table, rows)
    if kind := _runtime(rows):
        for row, _ in rows:
            evidence.origin(row.get("data_origin"))
            if row.get("type") == "session_meta" and isinstance(
                payload := row.get("payload"), dict
            ):
                evidence.origin(payload.get("data_origin"))
        return _native_sessions(evidence, path, kind, table, rows, errors)
    if first_error is not None:
        raise first_error
    for row, locator in _structured_rows(rows, evidence):
        _observation(evidence, "session", row, locator)
    evidence.source("session", path, len(rows))
    return {}


def _ledger_route(row: dict, incomplete: bool) -> tuple[str, str]:
    stage, next_step, note = row["stage"], row["next_action"], row["note"]
    if incomplete:
        return (
            "missing-evidence",
            "The ledger is incomplete; reconcile the missing rows before proceeding.",
        )
    if stage == "done":
        return (
            "progressing",
            "Ledger records completed delivery; no next execution step is implied.",
        )
    if stage == "blocked" or next_step in {
        "commit",
        "pr",
        "gates",
        "babysit",
        "merge",
        "done",
    }:
        return (
            "needs-owner",
            f"Ledger records {stage}; next action is {next_step or 'not recorded'}. Verify current gates and ownership.",
        )
    if any(part.startswith("run=") and len(part) > 4 for part in note.split()):
        return (
            "progressing",
            f"Ledger records a {stage} dispatch, not a live runner or permission to advance.",
        )
    if (
        next_step in {"verify", "review", "fix", "simplify", "apply"}
        and re.fullmatch(r"[0-9a-f]{40}", row["head_sha"])
        and re.match(r"exit=(0|not-run skipped:)(?:\s|$)", note)
    ):
        return (
            "delegable",
            f"Ledger pins the completed stage head for {next_step}; normal workflow gates still apply.",
        )
    return (
        "missing-evidence",
        "No pinned successful handoff or dispatch is recorded for the next action.",
    )


def _ledger(evidence: Evidence, path: Path) -> None:
    rows, stats = read_gdd_ledger(path)
    errors = stats["errors"]
    if stats["status"] == "not-found":
        errors.append("ledger not found")
    evidence.source("gdd-ledger", path, len(rows), errors=errors)
    latest = {}
    review_rows = {}
    for row in rows:
        repo, goal = text(row["repo"]), text(row["goal"])
        if repo in (None, "-") or goal in (None, "-"):
            continue
        sid = f"gdd:{repo}:{goal}"
        latest[sid] = row
        raw_round = row["rounds_review"]
        number = int(raw_round) if re.fullmatch(r"[1-9][0-9]*", raw_round) else None
        run = next(
            (
                part[4:]
                for part in row["note"].split()
                if part.startswith("run=") and len(part) > 4
            ),
            None,
        )
        if not errors and run:
            evidence.ledger_runs[run].add((sid, row["stage"], number))
        if row["stage"] != "review" or number is None:
            continue
        # The ledger documents real=N / rej=N, not reviewer independence.
        findings = re.search(r"(?:^|\s)real=([0-9]+)(?:\s|$)", row["findings"])
        key = sid, number
        if key not in review_rows or findings:
            review_rows[key] = row, int(findings[1]) if findings else None
    for (sid, number), (row, findings) in review_rows.items():
        locator = f"{path.as_posix()}#{row['ts']}/{sid}/review/{number}"
        evidence.review(
            sid,
            number,
            {"recorded_findings": findings},
            _ref(
                "gdd-ledger",
                locator,
                "Recorded review round; reviewer independence is not established by TSV.",
            ),
        )
    for sid, row in latest.items():
        state, rationale = _ledger_route(row, bool(errors))
        locator = f"{path.as_posix()}#{row['ts']}/{sid}/{row['stage']}"
        evidence.route(
            sid,
            state,
            rationale,
            _ref("gdd-ledger", locator, rationale),
            complete=not errors,
        )


def _link_gdd(evidence: Evidence) -> None:
    for run, states in evidence.gdd_states.items():
        links = evidence.ledger_runs.get(run, ())
        if len(states) != 1 or len(links) != 1:
            continue
        ((sid, turns, ref),) = states
        ((task, stage, number),) = links
        session = evidence.sessions[sid]
        usage = session.metrics
        if stage == "review" and number is not None:
            evidence.review(
                task,
                number,
                {
                    "tokens": usage.get("total_tokens"),
                    "spend_usd": usage.get("spend_usd"),
                    "spend_provenance": usage.get("spend_provenance"),
                },
                ref,
            )
        elif stage in {"simplify", "apply", "fix"}:
            session.update(
                {"rework_turns": turns, "rework_tokens": usage.get("total_tokens")}, ref
            )


def _digest(evidence: Evidence, row: dict, locator: str) -> None:
    signal_id = _text(row.get("incident_id"), "incident_id")
    taxonomy = _text(row.get("taxonomy"), "taxonomy")
    kinds = [_text(kind, "kind") for kind in _list(row.get("kinds"), "kinds")]
    summary = f"Mined incident {taxonomy}: {', '.join(kinds)}"
    for index, item in enumerate(_list(row.get("evidence"), "evidence"), 1):
        item = _record(item, "digest evidence")
        sid = _text(item.get("session_id"), "digest evidence session_id")
        span = text(item.get("span_id")) or str(index)
        ref = _ref("digest", f"{locator}#span/{span}", summary)
        status = item.get("novelty_status")
        gap = "novel_gap" in kinds and (
            "novelty_status" not in item
            or status in ("target_gap", "route_to_sibling_repo")
        )
        breach = "guard_breach" in kinds and (
            "novelty_status" not in item or status == "already_covered"
        )
        evidence.signal(
            signal_id,
            "mined_friction",
            sid,
            ref,
            detector="digest",
            gray="gray_zone" in kinds,
            gap=gap,
            breach=breach,
            origin_fingerprint=text(item.get("origin_fingerprint")),
        )
    if "guard_breach" in kinds and "guard_breach_rate" in row:
        rate = _metrics(
            row["guard_breach_rate"],
            ("breaches", "scored_sessions"),
            "guard_breach_rate",
        )
        if rate["breaches"] is not None and rate["scored_sessions"]:
            evidence.guard_rates.append(
                {
                    "signal_id": signal_id,
                    **rate,
                    "per_100_scored_sessions": round(
                        100 * rate["breaches"] / rate["scored_sessions"], 4
                    ),
                    "evidence_ref": _ref(
                        "digest",
                        locator,
                        "Digest rate over scored sessions, not full-population recurrence.",
                    ),
                }
            )


def _machine_review(evidence: Evidence, payload: object, locator: str) -> None:
    row = _record(_record(payload, "review payload").get("code_review"), "code_review")
    provider, model = text(row.get("provider")), text(row.get("model"))
    commit, report = text(row.get("commit_sha")), row.get("report")
    findings = _boolean(row.get("has_any_findings"), "code_review.has_any_findings")
    explicit_blocking = _boolean(
        row.get("has_blocking_findings"), "code_review.has_blocking_findings"
    )
    # Legacy receipts predate severity; keep findings blocking until re-reviewed.
    blocking = findings if explicit_blocking is None else explicit_blocking
    if not (
        row.get("status") == "completed"
        and provider
        and model
        and findings is not None
        and blocking is not None
        and (findings or not blocking)
        and commit
        and re.fullmatch(r"[0-9a-f]{40}", commit)
        and text(report)
        and hashlib.sha256(report.encode("utf-8")).hexdigest()
        == row.get("report_sha256")
    ):
        raise ValueError(f"{locator}: invalid completed machine-review evidence")
    evidence.review_receipts.append(
        {
            "kind": "posted-review",
            "provider": provider,
            "model": model,
            "commit_sha": commit,
            "has_any_findings": findings,
            "has_blocking_findings": blocking,
            "report_sha256": row["report_sha256"],
            "evidence_ref": _ref(
                "review-receipt",
                locator,
                "Hash-bound completed report; current head and reviewer independence are not established here.",
            ),
        }
    )


def _receipt(
    evidence: Evidence,
    row: dict,
    locator: str,
    path: Path,
    table: RateTable,
    session_cache: dict[Path, dict[str, dict]],
) -> None:
    if "code_review" in row or "body" in row:
        payload = (
            _posted_review(_text(row["body"], "receipt body")) if "body" in row else row
        )
        _machine_review(evidence, payload, locator)
    elif (
        text(row.get("session_file"))
        and text(row.get("provider"))
        and text(row.get("model"))
    ):
        provider, model = row["provider"], row["model"]
        ref = _ref(
            "review-receipt",
            locator,
            "Persisted runtime identity receipt; no round, independence, or finding count is assumed.",
        )
        target = (path.parent / Path(row["session_file"]).expanduser()).resolve()
        receipt = {
            "kind": "runtime-identity",
            "provider": provider,
            "model": model,
            "session_file": target.as_posix(),
            "evidence_ref": ref,
        }
        evidence.review_receipts.append(receipt)
        evidence.paths.add(target)
        if target.is_file():
            if target not in session_cache:
                session_cache[target] = _session_file(evidence, target, table)
            for sid, usage in session_cache[target].items():
                evidence.review(
                    sid,
                    None,
                    {
                        "tokens": usage.get("total_tokens"),
                        "spend_usd": usage.get("spend_usd"),
                        "spend_provenance": usage.get("spend_provenance"),
                    },
                    ref,
                )
            if not session_cache[target]:
                receipt["limitation"] = (
                    "Referenced session contains no recognized native usage observations."
                )
        else:
            receipt["limitation"] = "Referenced session file is unavailable."
    else:
        _observation(evidence, "review-receipt", row, locator)


def read_evidence(
    inputs: dict[str, list[Path]], requested_origin: str | None, table: RateTable
) -> tuple[Evidence, str]:
    evidence = Evidence()
    session_cache = {}
    for kind, paths in inputs.items():
        seen = set()
        for supplied_path in paths:
            path = supplied_path.expanduser().resolve()
            if path in seen:
                continue
            seen.add(path)
            evidence.paths.update((supplied_path, path))
            try:
                if kind == "session":
                    if path not in session_cache:
                        session_cache[path] = _session_file(evidence, path, table)
                elif kind == "gdd-ledger":
                    _ledger(evidence, path)
                else:
                    rows = _json_rows(path, receipt=kind == "review-receipt")
                    for row, locator in _structured_rows(rows, evidence):
                        if kind == "review-receipt":
                            _receipt(evidence, row, locator, path, table, session_cache)
                        elif "incident_id" in row:
                            _digest(evidence, row, locator)
                        else:
                            _observation(evidence, kind, row, locator)
                    evidence.source(kind, path, len(rows))
            except (OSError, ValueError) as exc:
                raise ValueError(f"{path}: {exc}") from exc
    if requested_origin:
        evidence.origin(requested_origin)
    if len(evidence.origins) > 1:
        raise ValueError(
            "conflicting data_origin values; synthetic inputs cannot be presented as measured evidence"
        )
    origin = next(iter(evidence.origins), "measured")
    if origin != "synthetic" and (
        fixture := fixture_path(CohortInputs(fixture_paths=list(evidence.paths)))
    ):
        raise ValueError(
            f"{fixture}: test fixture requires explicit data_origin='synthetic'"
        )
    _link_gdd(evidence)
    evidence.resolve_completeness()
    return evidence, origin
