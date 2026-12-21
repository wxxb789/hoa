"""Passive Mirror analysis: input discovery, attribution, coverage, distributions, outcomes."""

from __future__ import annotations

import json
import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..history.usage import (
    _parse_claude_roots,
    _parse_codex_roots,
    _usage_files,
    gdd_roles_for_rows,
    parse_agy_root,
    parse_cursor_root,
    parse_omp_root,
    read_gdd_ledger,
    read_gdd_run_states,
)
from .models import (
    ALL_TOKEN_FIELDS,
    ROLES,
    TOKEN_SCHEMA,
    UsageRecord,
    record_from_mapping,
    sum_tokens,
)
from .outcomes import OutcomeRecord, aggregate_outcomes, load_outcomes, outcome_summary
from .rates import RateTable, price_record, summarize_cost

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
    fixture_paths: list[Path] = field(default_factory=list)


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
        fixture_paths=[root],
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


def _claim_usage_files(
    inputs: CohortInputs,
) -> dict[str, dict[Path, list[tuple[Path, Path]]]]:
    sources = {
        "omp": inputs.omp_roots,
        "pi": inputs.pi_roots,
        "cursor": inputs.cursor_roots,
        "agy": inputs.agy_roots,
        "claude": inputs.claude_roots,
        "codex": inputs.codex_roots,
        "gdd-runs": inputs.gdd_runs,
    }
    files: dict[str, dict[Path, list[tuple[Path, Path]]]] = {
        source: {path.expanduser().resolve(): [] for path in roots}
        for source, roots in sources.items()
    }
    roots = [(root, source) for source, by_root in files.items() for root in by_root]
    seen: set[Path] = set()
    merged: set[tuple[str, Path]] = set()
    # The deepest root claims its files first; equal-depth ties keep source order.
    for root, source in sorted(roots, key=lambda entry: -len(entry[0].parts)):
        by_root = files[source]
        # Keep same-source paths relative to their enclosing root so identically
        # named files in different directories remain distinct sessions.
        base = next((p for p in reversed(root.parents) if p in by_root), root)
        by_root[base].extend(_usage_files(root, source, seen))
        if base != root:
            merged.add((source, base))
    for source, base in merged:
        files[source][base].sort()
    return files


def _parse_all_inputs(
    inputs: CohortInputs,
) -> tuple[list[UsageRecord], list[dict], set[str], list[dict]]:
    raw_records: list[dict] = []
    sources: list[dict] = []
    origins: set[str] = set()
    files = _claim_usage_files(inputs)

    def observe(records: list[dict], stats: dict) -> None:
        sources.append(stats)
        origins.update(stats.get("data_origins", ()))
        for record in records:
            if record.get("data_origin"):
                origins.add(str(record["data_origin"]))

    for source, parser, options in (
        ("omp", parse_omp_root, {"source": "omp"}),
        ("pi", parse_omp_root, {"source": "pi"}),
        ("cursor", parse_cursor_root, {}),
        ("agy", parse_agy_root, {}),
    ):
        for root, paths in sorted(files[source].items()):
            records, stats = parser(root, paths, label=root.name, **options)
            observe(records, stats)
            raw_records.extend(records)

    for records, stats in _parse_claude_roots(
        (root, root.name, paths) for root, paths in files["claude"].items()
    ):
        observe(records, stats)
        raw_records.extend(records)

    for records, stats in _parse_codex_roots(
        (root, root.name, paths) for root, paths in files["codex"].items()
    ):
        observe(records, stats)
        raw_records.extend(records)

    run_records: list[dict] = []
    for root, paths in files["gdd-runs"].items():
        records, stats = read_gdd_run_states(root, paths, label=root.name)
        observe(records, stats)
        run_records.extend(records)

    ledgers = list(
        dict.fromkeys(path.expanduser().resolve() for path in inputs.gdd_ledgers)
    )
    linked, ledger_sources, warnings = _combine_gdd(ledgers, run_records)
    sources.extend(ledger_sources)
    raw_records = _reconcile_gdd_sessions(raw_records, linked, warnings)
    return (
        [record_from_mapping(record) for record in raw_records],
        sources,
        origins,
        warnings,
    )


def _combine_gdd(
    ledgers: list[Path], run_records: list[dict]
) -> tuple[list[dict], list[dict], list[dict]]:
    runs_by_name: dict[str, list[dict]] = {}
    for record in run_records:
        runs_by_name.setdefault(record["run_name"], []).append(record)
    warnings = [
        {
            "code": "ambiguous_gdd_run",
            "run_name": name,
            "reason": f"{len(matches)} GDD state files share this run name; no ledger attribution inferred",
        }
        for name, matches in sorted(runs_by_name.items())
        if len(matches) > 1
    ]
    used_runs: set[int] = set()
    combined: list[dict] = []
    stats_list: list[dict] = []
    for ledger in ledgers:
        rows, stats = read_gdd_ledger(ledger)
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
                matches = runs_by_name.get(run_name, ())
                run = matches[0] if len(matches) == 1 else None
                if run is not None and id(run) in used_runs:
                    warnings.append(
                        {
                            "code": "duplicate_gdd_dispatch",
                            "run_name": run_name,
                            "reason": "multiple GDD dispatches reference the same run state; only the first receives usage",
                        }
                    )
                    run = None
                if run is not None:
                    used_runs.add(id(run))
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
        stats["sessions"] = len(groups)
        stats["turns_total"] = agent_rows
        stats["turns_with_usage"] = linked_with_usage
        stats["snapshot_modes"]["delta"] = agent_rows
        stats_list.append(stats)
    for record in run_records:
        if id(record) not in used_runs:
            orphan = {
                **record,
                "task_id": f"gdd-run:{record['session_id']}",
                "role": "stages",
            }
            if len(runs_by_name[record["run_name"]]) > 1 and not record.get(
                "runner_session_id"
            ):
                # Without a distinct session ID, these could be copies of one run.
                orphan.update(dict.fromkeys(ALL_TOKEN_FIELDS), has_usage=False)
            combined.append(orphan)
    return combined, stats_list, warnings


def _reconcile_gdd_sessions(
    raw_records: list[dict], gdd_records: list[dict], warnings: list[dict]
) -> list[dict]:
    if not any(record.get("runner_session_id") for record in gdd_records):
        raw_records.extend(gdd_records)
        return raw_records

    def raw_source(record: dict) -> str:
        source = record["source"]
        return "codex" if source == "codex-sqlite" else source

    raw_sources: dict[str, set[str]] = {}
    for record in raw_records:
        raw_sources.setdefault(record["session_id"], set()).add(raw_source(record))

    groups: dict[tuple[str | None, str], list[dict]] = {}
    for record in gdd_records:
        sid = record.get("runner_session_id")
        if sid is not None:
            agent = record.get("agent")
            sources = raw_sources.get(sid, ())
            if not agent and len(sources) == 1:
                agent = next(iter(sources))
            groups.setdefault((agent, sid), []).append(record)

    raw_by_session: dict[tuple[str, str], list[dict]] = {}
    combined: list[dict] = []
    for record in raw_records:
        key = (raw_source(record), record["session_id"])
        if key in groups:
            raw_by_session.setdefault(key, []).append(record)
        else:
            combined.append(record)
    reconciled: dict[int, list[dict]] = {}
    for key, states in groups.items():
        executions: dict[tuple[str, str | None, str | None], list[dict]] = {}
        for state in states:
            execution = state["run_dir"], state["started"], state["resumed_from"]
            executions.setdefault(execution, []).append(state)
        raw = raw_by_session.get(key, ())
        kept_raw_missing = False
        for snapshots in executions.values():
            owner = snapshots[0]  # Linked dispatches precede standalone states.
            best = max(
                snapshots, key=lambda state: (state["has_usage"], state["terminal"])
            )
            attribution = {
                field: owner[field] for field in ("task_id", "role", "stage", "attempt")
            }
            if (
                best["terminal"]
                and not best["has_usage"]
                and raw
                and len(executions) == 1
            ):
                # Raw session totals cannot be split across resumed executions.
                reconciled[id(owner)] = [
                    {**raw[0], **attribution},
                    *(
                        {**record, **attribution, "stage": None, "attempt": None}
                        for record in raw[1:]
                    ),
                ]
            else:
                selected = [{**best, **attribution}]
                if best["has_usage"] and not kept_raw_missing:
                    # The run accounts for tokens and duration, not whether every turn reported usage.
                    selected.extend(
                        {
                            **record,
                            **dict.fromkeys(ALL_TOKEN_FIELDS),
                            **attribution,
                            "source": best["source"],
                            "stage": None,
                            "attempt": None,
                            "latency_ms": None,
                        }
                        for record in raw
                        if not record["has_usage"]
                        and not record.get("_coverage_placeholder")
                    )
                    kept_raw_missing = True
                reconciled[id(owner)] = selected
            if len(snapshots) > 1:
                warnings.append(
                    {
                        "code": "duplicate_gdd_execution",
                        "session_id": key[1],
                        "reason": "multiple GDD snapshots describe the same execution; usage attributed once",
                    }
                )
                for duplicate in snapshots[1:]:
                    reconciled[id(duplicate)] = []
    for record in gdd_records:
        if id(record) in reconciled:
            combined.extend(reconciled[id(record)])
        else:
            combined.append(record)
    return combined


def _resolve_records(records: list[UsageRecord]) -> list[UsageRecord]:
    session_info: dict[tuple[str, str], dict] = {}
    gdd_sessions: set[str] = set()
    for record in records:
        key = (record.source, record.session_id)
        if record.source == "gdd-run":
            gdd_sessions.add(record.session_id)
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
        candidate = (key[0], parent)
        if candidate in session_info:
            return candidate
        if parent in gdd_sessions:
            return ("gdd-run", parent)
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


def _coverage(records: list[UsageRecord], *, source_incomplete: bool) -> dict:
    total = len(records)
    with_usage = sum(1 for record in records if record.has_usage)
    return {
        "turns_total": total,
        "turns_with_usage": with_usage,
        "turns_with_token_breakdown": sum(
            1
            for record in records
            if record.has_usage
            and record.input_tokens is not None
            and record.output_tokens is not None
        ),
        "pct": round(100.0 * with_usage / total, 4)
        if total and not source_incomplete
        else None,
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


def distribution(
    values: list[float], *, excluded_unknown: int = 0, digits: int = 6
) -> dict:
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
        ci_low = round(_nearest_rank(medians, 0.025), digits)
        ci_high = round(_nearest_rank(medians, 0.975), digits)
        ci_method = f"bootstrap-median-95 (resamples={BOOTSTRAP_RESAMPLES}, seed=0)"
    else:
        warning = f"small sample (n={n}): bootstrap CI unavailable"
    return {
        "n": n,
        "median": round(median, digits),
        "q1": round(q1, digits),
        "q3": round(q3, digits),
        "iqr": round(q3 - q1, digits),
        "p90": round(p90, digits),
        "min": round(ordered[0], digits),
        "max": round(ordered[-1], digits),
        "ci_low": ci_low,
        "ci_high": ci_high,
        "ci_method": ci_method,
        "uncertainty_warning": warning,
        "excluded_unknown": excluded_unknown,
    }


def _cost_per_accepted_result(
    outcomes: dict,
    tasks: list[dict],
    coverage: dict,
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
    missing_tasks = set(outcomes["task_ids"]) - {task["task_id"] for task in tasks}
    turns_total = coverage["turns_total"]
    turns_with = coverage["turns_with_usage"]
    result = dict(base)
    result["provenance"] = cost["provenance"]
    if coverage["pct"] is None or turns_with != turns_total or missing_tasks:
        result.update(
            status="incomplete_usage",
            provenance="unknown" if missing_tasks else result["provenance"],
            reason=f"usage coverage incomplete ({turns_with}/{turns_total} observed turns with usage; {len(missing_tasks)} outcome task(s) without usage records)",
        )
        return result
    if summary_tokens.get("total_tokens") is not None:
        result["value_tokens"] = round(summary_tokens["total_tokens"] / accepted, 6)
    if not cost["complete"]:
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


def _count_provider_model(
    counts: dict[str, dict[str, int]], record: UsageRecord
) -> None:
    models = counts.setdefault(record.provider or "unknown", {})
    model = record.model or "unknown"
    models[model] = models.get(model, 0) + 1


def _provider_breakdown(
    records: list[UsageRecord], cost_for: Callable[[list[UsageRecord]], dict]
) -> tuple[dict, dict, dict]:
    by_provider: dict[str, list[UsageRecord]] = {}
    by_model: dict[str, list[UsageRecord]] = {}
    provider_models: dict[str, dict[str, int]] = {}
    for record in records:
        provider = record.provider or "unknown"
        model = record.model or "unknown"
        by_provider.setdefault(provider, []).append(record)
        by_model.setdefault(model, []).append(record)
        _count_provider_model(provider_models, record)

    def describe(group: list[UsageRecord]) -> dict:
        return {
            "records": len(group),
            "tokens": sum_tokens(group),
            "cost": cost_for(group),
        }

    return (
        {key: describe(value) for key, value in sorted(by_provider.items())},
        {key: describe(value) for key, value in sorted(by_model.items())},
        provider_models,
    )


def _fixture_path(inputs: CohortInputs) -> Path | None:
    for paths in (
        inputs.fixture_paths,
        inputs.omp_roots,
        inputs.pi_roots,
        inputs.claude_roots,
        inputs.codex_roots,
        inputs.cursor_roots,
        inputs.agy_roots,
        inputs.gdd_runs,
        inputs.gdd_ledgers,
        inputs.outcomes_paths,
        (inputs.manifest_path,) if inputs.manifest_path is not None else (),
    ):
        for path in paths:
            for candidate in (
                path.expanduser().absolute(),
                path.expanduser().resolve(),
            ):
                parts = tuple(part.casefold() for part in candidate.parts)
                if any(
                    one == "tests" and two == "fixtures"
                    for one, two in zip(parts, parts[1:])
                ):
                    return path
    return None


def build_analysis(inputs: CohortInputs, table: RateTable) -> dict:
    records, sources, origins, warnings = _parse_all_inputs(inputs)
    source_incomplete = False
    for source in sources:
        if (
            source["skipped_lines"]
            or source["errors"]
            or source["status"] == "not-found"
        ):
            source_incomplete = True
            warnings.append(
                {
                    "code": "incomplete_source",
                    "reason": f"{source['source']} source {source['root']!r} could not be read completely",
                }
            )

    def covered_cost(group: list[UsageRecord]) -> dict:
        cost = summarize_cost(group, table)
        if source_incomplete:
            cost.update(complete=False, total_usd=None, provenance="unknown")
        return cost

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
    if origins - {"measured", "synthetic"}:
        raise ValueError(
            f"invalid data_origin values in cohort inputs: {', '.join(sorted(origins))}"
        )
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
        origin = detected_origin
    if origin != "synthetic" and (fixture := _fixture_path(inputs)) is not None:
        raise ValueError(
            f"{fixture}: test fixture requires explicit data_origin='synthetic'"
        )
    origin = origin or "measured"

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
    task_token_totals: list[float] = []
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
                "cost": covered_cost(role_records),
                "latency_ms": _latency_summary(role_records),
                "coverage": _coverage(
                    role_records, source_incomplete=source_incomplete
                ),
            }
        tokens = sum_tokens(rollup)
        cost = covered_cost(rollup)
        coverage = _coverage(rollup, source_incomplete=source_incomplete)
        latency = _latency_summary(rollup)
        provider_models: dict[str, dict[str, int]] = {}
        stage_meta: dict[str, dict] = {}
        for record in rollup:
            _count_provider_model(provider_models, record)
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
            "latency_ms": latency,
            "provider_models": provider_models,
            "coverage": coverage,
            "stages": stage_meta,
            "retry_attempts": sum(
                entry["roles"].count("retries") for entry in stage_meta.values()
            ),
            "outcomes": outcome,
        }
        if outcome is not None:
            outcome["task_id"] = task_id
        tasks.append(task)
        usage_complete = (
            not source_incomplete
            and coverage["turns_with_usage"] == coverage["turns_total"]
        )
        if usage_complete and tokens["total_tokens"] is not None:
            task_token_totals.append(float(tokens["total_tokens"]))
        if usage_complete and cost["total_usd"] is not None:
            task_cost_totals.append(cost["total_usd"])
        else:
            excluded_cost += 1
        if usage_complete and latency["records_with_latency"] == len(rollup):
            task_latency_totals.append(latency["total_ms"])
        else:
            excluded_latency += 1

    summary_tokens = sum_tokens(resolved)
    summary_cost = covered_cost(resolved)
    coverage = _coverage(resolved, source_incomplete=source_incomplete)
    turns_total = coverage["turns_total"]
    turns_with = coverage["turns_with_usage"]
    session_flags: dict[tuple[str, str], bool] = {}
    for record in resolved:
        key = (record.source, record.session_id)
        session_flags[key] = session_flags.get(key, False) or record.has_usage
    sessions_total = len(session_flags)
    sessions_with = sum(1 for value in session_flags.values() if value)
    providers, models, provider_models = _provider_breakdown(resolved, covered_cost)
    outcomes_payload = aggregate_outcomes(list(outcomes.values()))
    outcomes_payload["task_ids"] = sorted(outcomes)
    outcomes_payload["cost_per_accepted_result"] = _cost_per_accepted_result(
        outcomes_payload, tasks, coverage, summary_tokens, summary_cost
    )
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
    if source_incomplete:
        limitations.append(
            "One or more sources could not be read completely. Coverage percentages and complete totals are unavailable; usage and spend subtotals describe readable records only."
        )
    elif turns_with < turns_total:
        limitations.append(
            f"Usage coverage is {turns_with}/{turns_total} turns; ratios requiring complete usage are null with status incomplete_usage."
        )
    if origin == "synthetic":
        limitations.append(
            "This report is a labeled synthetic fixture and must not be reported as personal measured evidence."
        )

    distributions = {
        "task_total_tokens": distribution(
            task_token_totals,
            excluded_unknown=len(tasks) - len(task_token_totals),
        ),
        "task_cost_usd": distribution(
            task_cost_totals, excluded_unknown=excluded_cost, digits=12
        ),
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
            "turns_with_token_breakdown": coverage["turns_with_token_breakdown"],
            "coverage": {
                "turns_pct": coverage["pct"],
                "sessions_pct": round(100.0 * sessions_with / sessions_total, 4)
                if sessions_total and not source_incomplete
                else None,
            },
            "tokens": summary_tokens,
            "providers": providers,
            "models": models,
            "provider_models": provider_models,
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
