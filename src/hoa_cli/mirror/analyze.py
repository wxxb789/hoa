"""Passive Mirror analysis: input discovery, attribution, coverage, distributions, outcomes."""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..history.usage import (
    _source_stats,
    gdd_roles_for_rows,
    parse_agy_root,
    parse_claude_root,
    parse_codex_root,
    parse_cursor_root,
    parse_omp_root,
    read_gdd_ledger,
    read_gdd_run_states,
)
from .models import ROLES, TOKEN_SCHEMA, UsageRecord, record_from_mapping, sum_tokens
from .outcomes import OutcomeRecord, aggregate_outcomes, load_outcomes, outcome_summary
from .rates import RateTable, price_record, summarize_cost

SEVERITIES = ("critical", "high", "medium", "low")
BOOTSTRAP_RESAMPLES = 200
BOOTSTRAP_MIN_N = 5


@dataclass(slots=True)
class CohortInputs:
    label: str = "cohort"
    manifest: dict = field(default_factory=dict)
    manifest_path: Path | None = None
    omp_roots: list[Path] = field(default_factory=list)
    pi_roots: list[Path] = field(default_factory=list)
    claude_roots: list[Path] = field(default_factory=list)
    codex_roots: list[Path] = field(default_factory=list)
    cursor_roots: list[Path] = field(default_factory=list)
    agy_roots: list[Path] = field(default_factory=list)
    gdd_ledgers: list[Path] = field(default_factory=list)
    gdd_runs: list[Path] = field(default_factory=list)
    outcomes_paths: list[Path] = field(default_factory=list)
    data_origin: str | None = None


def read_manifest(path: Path | None) -> dict:
    if path is None:
        return {}
    if not path.is_file():
        raise FileNotFoundError(f"cohort manifest not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path}: invalid manifest JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: manifest must be a JSON object")
    origin = raw.get("data_origin")
    if origin is not None and origin not in ("measured", "synthetic"):
        raise ValueError(
            f"{path}: data_origin must be 'measured' or 'synthetic', got {origin!r}"
        )
    for key in ("name", "task_scope", "baseline", "model_profile", "quality_bar"):
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(
                f"{path}: '{key}' must be a non-empty string when provided"
            )
    return raw


def discover_cohort(path: Path, *, label: str | None = None) -> CohortInputs:
    root = path.expanduser()
    if not root.is_dir():
        raise ValueError(f"cohort directory not found: {root}")
    manifest_path = root / "mirror-fixture.json"
    manifest = read_manifest(manifest_path if manifest_path.is_file() else None)
    inputs = CohortInputs(
        label=label
        or (
            manifest.get("name") if isinstance(manifest.get("name"), str) else root.name
        ),
        manifest=manifest,
        manifest_path=manifest_path if manifest_path.is_file() else None,
    )

    def find_dir(*names: str) -> Path | None:
        for name in names:
            for base in (root, root / "logs"):
                candidate = base / name
                if candidate.is_dir():
                    return candidate
        return None

    def find_file(*names: str) -> Path | None:
        for name in names:
            for base in (root, root / "logs"):
                candidate = base / name
                if candidate.is_file():
                    return candidate
        return None

    for attr, names in (
        ("omp_roots", ("omp",)),
        ("pi_roots", ("pi",)),
        ("claude_roots", ("claude",)),
        ("codex_roots", ("codex",)),
        ("cursor_roots", ("cursor",)),
        ("agy_roots", ("agy",)),
        ("gdd_runs", ("gdd-runs", "gdd/runs")),
    ):
        found = find_dir(*names)
        if found is not None:
            getattr(inputs, attr).append(found)
    ledger = find_file("ledger.tsv", "gdd/ledger.tsv")
    if ledger is not None:
        inputs.gdd_ledgers.append(ledger)
    outcomes = find_file("outcomes.jsonl", "outcomes/outcomes.jsonl")
    if outcomes is not None:
        inputs.outcomes_paths.append(outcomes)
    return inputs


def _parse_all_inputs(
    inputs: CohortInputs,
) -> tuple[list[UsageRecord], list[dict], set[str]]:
    raw_records: list[dict] = []
    sources: list[dict] = []
    origins: set[str] = set()

    def add_parsed(parsed: tuple[list[dict], dict]) -> None:
        records, stats = parsed
        raw_records.extend(records)
        sources.append(stats)
        for record in records:
            if record.get("data_origin"):
                origins.add(str(record["data_origin"]))

    for root in inputs.omp_roots:
        add_parsed(parse_omp_root(root, source="omp", label=root.name))
    for root in inputs.pi_roots:
        add_parsed(parse_omp_root(root, source="pi", label=root.name))
    for root in inputs.claude_roots:
        add_parsed(parse_claude_root(root, label=root.name))
    for root in inputs.codex_roots:
        add_parsed(parse_codex_root(root, label=root.name))
    for root in inputs.cursor_roots:
        add_parsed(parse_cursor_root(root, label=root.name))
    for root in inputs.agy_roots:
        add_parsed(parse_agy_root(root, label=root.name))
    for ledger in inputs.gdd_ledgers:
        raw_records.extend([])  # validated/linked together with run states below
    run_records: list[dict] = []
    for root in inputs.gdd_runs:
        records, stats = read_gdd_run_states(root, label=root.name)
        run_records.extend(records)
        sources.append(stats)
        for record in records:
            if record.get("data_origin"):
                origins.add(str(record["data_origin"]))
    if inputs.gdd_ledgers:
        linked, ledger_sources = _combine_gdd(inputs.gdd_ledgers, run_records)
        raw_records.extend(linked)
        sources.extend(ledger_sources)
        for record in linked:
            if record.get("data_origin"):
                origins.add(str(record["data_origin"]))
    elif run_records:
        for record in run_records:
            orphan = dict(record)
            orphan["task_id"] = f"gdd-run:{record['session_id']}"
            orphan["role"] = record.get("role") or "stages"
            raw_records.append(orphan)
    else:
        run_records = []
    records = [record_from_mapping(record) for record in raw_records]
    return records, sources, origins


def _combine_gdd(
    ledgers: list[Path], run_records: list[dict]
) -> tuple[list[dict], list[dict]]:
    runs_by_name: dict[str, dict] = {}
    orphan_runs = [dict(record) for record in run_records]
    for record in run_records:
        name = record.get("session_id")
        if isinstance(name, str) and name not in runs_by_name:
            runs_by_name[name] = record
    used_runs: set[str] = set()
    combined: list[dict] = []
    stats_list: list[dict] = []
    for ledger in ledgers:
        rows = read_gdd_ledger(ledger)
        groups: dict[tuple[str, str], list[dict]] = {}
        for row in rows:
            key = (str(row.get("repo") or "-"), str(row.get("goal") or "-"))
            groups.setdefault(key, []).append(row)
        agent_rows = 0
        linked_with_usage = 0
        for (repo, goal), group_rows in groups.items():
            task_id = f"gdd:{repo}:{goal}"
            for row in gdd_roles_for_rows(group_rows):
                agent_rows += 1
                stage = str(row.get("stage") or "")
                role = str(row.get("_role") or "stages")
                attempt = int(row.get("_attempt") or 1)
                note = str(row.get("note") or "")
                run_name = next(
                    (
                        token[4:]
                        for token in note.split()
                        if token.startswith("run=") and len(token) > 4
                    ),
                    None,
                )
                run = runs_by_name.get(run_name) if run_name else None
                if run is not None:
                    used_runs.add(run_name)
                    linked = dict(run)
                    linked.update(
                        task_id=task_id,
                        role=role,
                        stage=stage,
                        attempt=attempt,
                        record_id=f"{run['record_id']}:{stage}:{attempt}",
                    )
                    combined.append(linked)
                    if linked.get("has_usage"):
                        linked_with_usage += 1
                else:
                    combined.append(
                        {
                            "record_id": f"gdd-ledger:{ledger.name}:{repo}:{goal}:{stage}:{attempt}",
                            "source": "gdd-ledger",
                            "source_file": ledger.name,
                            "session_id": run_name or f"{task_id}:{stage}:{attempt}",
                            "task_id": task_id,
                            "parent_session": None,
                            "role": role,
                            "stage": stage,
                            "attempt": attempt,
                            "is_subagent": False,
                            "provider": None,
                            "model": None,
                            "input_tokens": None,
                            "output_tokens": None,
                            "cache_read_tokens": None,
                            "cache_write_tokens": None,
                            "reasoning_tokens": None,
                            "total_tokens": None,
                            "latency_ms": None,
                            "timestamp": str(row.get("ts") or "") or None,
                            "snapshot_mode": "delta",
                            "has_usage": False,
                            "data_origin": None,
                        }
                    )
        stats = _source_stats("gdd-ledger", ledger.name)
        stats["files"] = 1
        stats["sessions"] = len(groups)
        stats["turns_total"] = agent_rows
        stats["turns_with_usage"] = linked_with_usage
        stats["snapshot_modes"]["delta"] = agent_rows
        stats_list.append(stats)
    for record in orphan_runs:
        name = record.get("session_id")
        if isinstance(name, str) and name in used_runs:
            continue
        orphan = dict(record)
        orphan["task_id"] = f"gdd-run:{record['session_id']}"
        orphan["role"] = record.get("role") or "stages"
        combined.append(orphan)
    return combined, stats_list


def _resolve_records(records: list[UsageRecord]) -> list[UsageRecord]:
    session_info: dict[tuple[str, str], dict] = {}
    for record in records:
        key = (record.source, record.session_id)
        info = session_info.setdefault(
            key,
            {"task_id": None, "parent": None, "is_subagent": False},
        )
        if record.task_id and not info["task_id"]:
            info["task_id"] = record.task_id
        if record.parent_session and not info["parent"]:
            info["parent"] = record.parent_session
        info["is_subagent"] = info["is_subagent"] or record.is_subagent

    def parent_key(key: tuple[str, str]) -> tuple[str, str] | None:
        parent = session_info[key]["parent"]
        if not parent:
            return None
        source = key[0]
        candidate = (source, parent)
        if candidate in session_info:
            return candidate
        for existing in session_info:
            if existing[0] == source and existing[1] == parent:
                return existing
        return None

    resolved_tasks: dict[tuple[str, str], str] = {}

    def resolve_task(
        key: tuple[str, str], stack: frozenset[tuple[str, str]] = frozenset()
    ) -> str:
        if key in resolved_tasks:
            return resolved_tasks[key]
        info = session_info[key]
        if info["task_id"]:
            task = str(info["task_id"])
        else:
            pkey = parent_key(key)
            if pkey is not None and pkey != key and pkey not in stack:
                task = resolve_task(pkey, stack | {key})
            else:
                task = f"{key[0]}:{key[1]}"
        resolved_tasks[key] = task
        return task

    for key in session_info:
        resolve_task(key)

    resolved: list[UsageRecord] = []
    for record in records:
        key = (record.source, record.session_id)
        task_id = record.task_id or resolved_tasks[key]
        role = record.role if record.role in ROLES else None
        if role is None:
            if (
                record.is_subagent
                or session_info[key]["is_subagent"]
                or record.parent_session
            ):
                role = "worker"
            elif task_id.startswith("gdd:") and record.stage:
                if record.stage == "review":
                    role = "review"
                elif record.stage in ("simplify", "apply", "fix"):
                    role = "rework"
                else:
                    role = "stages"
            elif task_id.startswith("gdd-run:"):
                role = "stages"
            else:
                role = "parent"
        resolved.append(record.with_resolution(task_id, role))
    return resolved


def _task_parent_map(records: list[UsageRecord]) -> dict[str, str]:
    session_task: dict[tuple[str, str], str] = {}
    for record in records:
        key = (record.source, record.session_id)
        session_task.setdefault(key, record.resolved_task_id or record.session_id)
    parents: dict[str, str] = {}
    for record in records:
        if not record.parent_session or not record.resolved_task_id:
            continue
        parent_session_key = (record.source, record.parent_session)
        if parent_session_key not in session_task:
            # Match across sources by session id if unique.
            matches = [
                task
                for (source, sid), task in session_task.items()
                if sid == record.parent_session
            ]
            if len(matches) == 1:
                parent_task = matches[0]
            else:
                continue
        else:
            parent_task = session_task[parent_session_key]
        if (
            parent_task != record.resolved_task_id
            and record.resolved_task_id not in parents
        ):
            parents[record.resolved_task_id] = parent_task
    return parents


def _coverage(records: list[UsageRecord]) -> dict:
    total = len(records)
    with_usage = sum(1 for record in records if record.has_usage)
    return {
        "turns_total": total,
        "turns_with_usage": with_usage,
        "pct": round(100.0 * with_usage / total, 4) if total else None,
    }


def _latency_summary(records: list[UsageRecord]) -> dict:
    values = [record.latency_ms for record in records if record.latency_ms is not None]
    if not values:
        return {
            "records_with_latency": 0,
            "total_ms": None,
            "median_ms": None,
            "p90_ms": None,
        }
    ordered = sorted(values)
    return {
        "records_with_latency": len(values),
        "total_ms": round(sum(values), 6),
        "median_ms": round(_median(ordered), 6),
        "p90_ms": round(_nearest_rank(ordered, 0.9), 6),
    }


def _median(values: list[float]) -> float:
    n = len(values)
    mid = n // 2
    if n % 2:
        return values[mid]
    return (values[mid - 1] + values[mid]) / 2.0


def _nearest_rank(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    rank = max(1, math.ceil(percentile * len(values)))
    return values[min(rank, len(values)) - 1]


def distribution(values: list[float], *, excluded_unknown: int = 0) -> dict:
    n = len(values)
    if n == 0:
        return {
            "n": 0,
            "median": None,
            "q1": None,
            "q3": None,
            "iqr": None,
            "p90": None,
            "min": None,
            "max": None,
            "ci_low": None,
            "ci_high": None,
            "ci_method": None,
            "uncertainty_warning": "n=0: no samples",
            "excluded_unknown": excluded_unknown,
        }
    ordered = sorted(values)
    median = _median(ordered)
    q1 = _nearest_rank(ordered, 0.25)
    q3 = _nearest_rank(ordered, 0.75)
    p90 = _nearest_rank(ordered, 0.9)
    ci_low = ci_high = None
    ci_method = None
    warning = None
    if n >= BOOTSTRAP_MIN_N:
        rng = random.Random(0)
        medians = []
        for _ in range(BOOTSTRAP_RESAMPLES):
            sample = sorted(rng.choice(ordered) for _ in range(n))
            medians.append(_median(sample))
        medians.sort()
        ci_low = round(_nearest_rank(medians, 0.025), 6)
        ci_high = round(_nearest_rank(medians, 0.975), 6)
        ci_method = f"bootstrap-median-95 (resamples={BOOTSTRAP_RESAMPLES}, seed=0)"
    else:
        warning = f"small sample (n={n}): bootstrap CI unavailable"
    return {
        "n": n,
        "median": round(median, 6),
        "q1": round(q1, 6),
        "q3": round(q3, 6),
        "iqr": round(q3 - q1, 6),
        "p90": round(p90, 6),
        "min": round(ordered[0], 6),
        "max": round(ordered[-1], 6),
        "ci_low": ci_low,
        "ci_high": ci_high,
        "ci_method": ci_method,
        "uncertainty_warning": warning,
        "excluded_unknown": excluded_unknown,
    }


def _cost_per_accepted_result(
    outcomes: dict,
    tasks: list[dict],
    all_records: list[UsageRecord],
    summary_tokens: dict,
    cost: dict,
) -> dict:
    base = {
        "value_usd": None,
        "value_tokens": None,
        "status": "no_outcomes",
        "provenance": "unknown",
        "reason": None,
    }
    if not outcomes.get("present"):
        base["reason"] = "no outcome records"
        return base
    accepted = outcomes.get("accepted_results")
    if not accepted:
        base.update(status="undefined", reason="zero accepted results")
        return base
    task_map = {task["task_id"]: task for task in tasks}
    missing_tasks = [
        task_id for task_id in outcomes.get("_task_ids", []) if task_id not in task_map
    ]
    turns_total = sum(1 for _ in all_records)
    turns_with = sum(1 for record in all_records if record.has_usage)
    usage_complete = turns_total > 0 and turns_with == turns_total and not missing_tasks
    cost_ok = bool(cost["complete"])
    result = dict(base)
    result["provenance"] = cost["provenance"]
    if not usage_complete:
        result.update(
            status="incomplete_usage",
            provenance="unknown" if missing_tasks else result["provenance"],
            reason=f"usage coverage incomplete ({turns_with}/{turns_total} turns; {len(missing_tasks)} outcome task(s) without usage records)",
        )
        return result
    if summary_tokens.get("total_tokens") is not None:
        result["value_tokens"] = round(summary_tokens["total_tokens"] / accepted, 6)
    if not cost_ok:
        reasons = sorted(cost["unknown"]["reasons"].keys())
        result.update(
            status="unknown_cost",
            provenance="unknown",
            reason="; ".join(reasons)
            if reasons
            else "cost unknown for one or more records",
        )
        return result
    result.update(
        status="computed",
        value_usd=round(cost["total_usd"] / accepted, 12),
        provenance=cost["provenance"],
        reason=None,
    )
    return result


def _provider_breakdown(
    records: list[UsageRecord], table: RateTable
) -> tuple[dict, dict]:
    by_provider: dict[str, list[UsageRecord]] = {}
    by_model: dict[str, list[UsageRecord]] = {}
    for record in records:
        by_provider.setdefault(record.provider or "unknown", []).append(record)
        by_model.setdefault(record.model or "unknown", []).append(record)

    def describe(group: list[UsageRecord]) -> dict:
        return {
            "records": len(group),
            "tokens": sum_tokens(group),
            "cost": summarize_cost(group, table),
        }

    return (
        {key: describe(value) for key, value in sorted(by_provider.items())},
        {key: describe(value) for key, value in sorted(by_model.items())},
    )


def build_analysis(inputs: CohortInputs, table: RateTable) -> dict:
    records, sources, origins = _parse_all_inputs(inputs)
    outcomes: dict[str, OutcomeRecord] = {}
    for path in inputs.outcomes_paths:
        loaded, origin = load_outcomes(path)
        duplicate = set(outcomes) & set(loaded)
        if duplicate:
            raise ValueError(
                f"{path}: duplicate outcome task_id(s): {', '.join(sorted(duplicate))}"
            )
        outcomes.update(loaded)
        if origin:
            origins.add(origin)
    manifest_origin = inputs.manifest.get("data_origin")
    if isinstance(manifest_origin, str) and manifest_origin:
        origins.add(manifest_origin)
    if len(origins) > 1:
        raise ValueError(
            f"conflicting data_origin values in cohort inputs: {', '.join(sorted(origins))}"
        )
    detected_origin = next(iter(origins)) if origins else None
    if inputs.data_origin is not None:
        if detected_origin is not None and inputs.data_origin != detected_origin:
            if detected_origin == "synthetic":
                raise ValueError(
                    "synthetic fixture cannot be emitted as measured personal evidence "
                    "(input declares data_origin='synthetic')"
                )
            raise ValueError(
                f"input declares data_origin={detected_origin!r} but output was labeled {inputs.data_origin!r}"
            )
        origin = inputs.data_origin
    else:
        origin = detected_origin or "measured"

    priced_records = [price_record(record, table) for record in records]
    resolved = _resolve_records(priced_records)
    task_parents = _task_parent_map(resolved)

    own_records: dict[str, list[UsageRecord]] = {}
    for record in resolved:
        assert record.resolved_task_id is not None
        own_records.setdefault(record.resolved_task_id, []).append(record)

    children: dict[str, list[str]] = {task_id: [] for task_id in own_records}
    for child, parent in sorted(task_parents.items()):
        if parent in children and child in children:
            children[parent].append(child)

    def descendants(task_id: str) -> list[str]:
        found: list[str] = []
        stack = list(children.get(task_id, ()))
        while stack:
            current = stack.pop()
            if current in found:
                continue
            found.append(current)
            stack.extend(children.get(current, ()))
        return sorted(found)

    tasks: list[dict] = []
    task_token_totals: list[int] = []
    task_cost_totals: list[float] = []
    task_latency_totals: list[float] = []
    excluded_cost = 0
    excluded_latency = 0
    for task_id in sorted(own_records):
        own = own_records[task_id]
        child_ids = descendants(task_id)
        rollup = list(own)
        for child in child_ids:
            for record in own_records.get(child, ()):
                rollup.append(
                    replace(record, resolved_role="worker", resolved_task_id=task_id)
                )
        role_payloads: dict[str, dict] = {}
        for role in ROLES:
            role_records = [record for record in rollup if record.resolved_role == role]
            role_payloads[role] = {
                "records": len(role_records),
                "tokens": sum_tokens(role_records),
                "cost": summarize_cost(role_records, table),
                "latency_ms": _latency_summary(role_records),
                "coverage": _coverage(role_records),
            }
        tokens = sum_tokens(rollup)
        cost = summarize_cost(rollup, table)
        stage_meta: dict[str, dict] = {}
        for record in rollup:
            if record.stage:
                entry = stage_meta.setdefault(
                    record.stage, {"attempts": 0, "roles": []}
                )
                entry["attempts"] = max(
                    entry["attempts"], record.attempt or 0, len(entry["roles"]) + 1
                )
                entry["roles"].append(record.resolved_role or "")
        outcome = outcome_summary(outcomes[task_id]) if task_id in outcomes else None
        task = {
            "task_id": task_id,
            "origin": "gdd"
            if task_id.startswith("gdd:")
            else ("gdd-run" if task_id.startswith("gdd-run:") else "session"),
            "parent_task_id": task_parents.get(task_id),
            "children": child_ids,
            "sessions": sorted({record.session_id for record in rollup}),
            "roles": role_payloads,
            "tokens": tokens,
            "cost": cost,
            "latency_ms": _latency_summary(rollup),
            "coverage": _coverage(rollup),
            "stages": stage_meta,
            "retry_attempts": sum(
                1 for record in rollup if record.resolved_role == "retries"
            ),
            "outcomes": outcome,
        }
        if outcome is not None:
            outcome["task_id"] = task_id
        tasks.append(task)
        if tokens["total_tokens"] is not None:
            task_token_totals.append(tokens["total_tokens"])
        if cost["total_usd"] is not None:
            task_cost_totals.append(cost["total_usd"])
        else:
            excluded_cost += 1
        latency_total = task["latency_ms"]["total_ms"]
        if latency_total is not None:
            task_latency_totals.append(latency_total)
        else:
            excluded_latency += 1

    summary_tokens = sum_tokens(resolved)
    summary_cost = summarize_cost(resolved, table)
    turns_total = len(resolved)
    turns_with = sum(1 for record in resolved if record.has_usage)
    session_flags: dict[tuple[str, str], bool] = {}
    for record in resolved:
        key = (record.source, record.session_id)
        session_flags[key] = session_flags.get(key, False) or record.has_usage
    sessions_total = len(session_flags)
    sessions_with = sum(1 for value in session_flags.values() if value)
    providers, models = _provider_breakdown(resolved, table)
    outcomes_payload = aggregate_outcomes(list(outcomes.values()))
    if outcomes:
        outcomes_payload["_task_ids"] = sorted(outcomes)
        ratio = _cost_per_accepted_result(
            outcomes_payload, tasks, resolved, summary_tokens, summary_cost
        )
        outcomes_payload.pop("_task_ids", None)
        outcomes_payload["cost_per_accepted_result"] = ratio
    else:
        outcomes_payload["cost_per_accepted_result"] = _cost_per_accepted_result(
            {**outcomes_payload, "_task_ids": []},
            tasks,
            resolved,
            summary_tokens,
            summary_cost,
        )

    warnings: list[dict] = []
    if turns_with < turns_total:
        warnings.append(
            {
                "code": "missing_usage",
                "reason": f"{turns_total - turns_with} of {turns_total} turns have no usage",
                "turns_missing": turns_total - turns_with,
            }
        )
    if summary_cost["unknown"]["records"]:
        warnings.append(
            {
                "code": "unknown_cost",
                "reason": f"{summary_cost['unknown']['records']} record(s) have unknown cost provenance",
                "records": summary_cost["unknown"]["records"],
                "reasons": summary_cost["unknown"]["reasons"],
            }
        )
    if origin == "synthetic":
        warnings.append(
            {
                "code": "synthetic_data",
                "reason": "synthetic labeled scenario data; not personal measured evidence",
            }
        )

    limitations = [
        "Passive local read-only analysis of supplied logs/ledgers/outcomes only; no hooks, model requests, background services, or default network calls.",
        "Canonical token rule: input_tokens includes cache read/write subsets and output_tokens includes reasoning; total_tokens = input_tokens + output_tokens, and subsets are never added again.",
        "Cost provenance is limited to the supplied local rate table: priced = exact model entry, estimated = heuristic/prefix entry, unknown = missing usage, model rate, or token breakdown (null, never 0).",
    ]
    if turns_with < turns_total:
        limitations.append(
            f"Usage coverage is {turns_with}/{turns_total} turns; ratios requiring complete usage are null with status incomplete_usage."
        )
    if origin == "synthetic":
        limitations.append(
            "This report is a labeled synthetic fixture and must not be reported as personal measured evidence."
        )

    distributions = {
        "task_total_tokens": distribution(
            [float(value) for value in task_token_totals],
            excluded_unknown=len(tasks) - len(task_token_totals),
        ),
        "task_cost_usd": distribution(task_cost_totals, excluded_unknown=excluded_cost),
        "task_latency_ms": distribution(
            task_latency_totals, excluded_unknown=excluded_latency
        ),
    }

    manifest = dict(inputs.manifest)
    manifest.setdefault("name", inputs.label)
    manifest["data_origin"] = origin
    return {
        "schema_version": "hoa.mirror.analyze.v1",
        "data_origin": origin,
        "cohort": manifest,
        "token_schema": TOKEN_SCHEMA,
        "summary": {
            "tasks": len(tasks),
            "sessions": sessions_total,
            "turns_total": turns_total,
            "turns_with_usage": turns_with,
            "coverage": {
                "turns_pct": round(100.0 * turns_with / turns_total, 4)
                if turns_total
                else None,
                "sessions_pct": round(100.0 * sessions_with / sessions_total, 4)
                if sessions_total
                else None,
            },
            "tokens": summary_tokens,
            "providers": providers,
            "models": models,
            "latency_ms": _latency_summary(resolved),
            "cost": summary_cost,
        },
        "tasks": tasks,
        "sources": sources,
        "outcomes": outcomes_payload,
        "distributions": distributions,
        "limitations": limitations,
        "warnings": warnings,
    }
