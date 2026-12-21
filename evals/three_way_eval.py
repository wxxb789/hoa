"""Generate offline, observational comparisons of pinned workflow trials.

An exact-head record binds a verification receipt to the candidate commit and
``outcomes_sha256`` to the exact UTF-8 Mirror outcomes JSONL artifact. To credit
a hidden result, the trial task must additionally predeclare oracle_ref
and hidden_spec_sha256; the observation's oracle_ref and oracle_sha256 must match.
The digest identifies the withheld oracle, not the candidate or its CI receipt.
This report checks supplied pins and receipts for consistency; it does not fetch
repositories, inspect withheld oracle contents, or execute verification.

Usage: python -m evals.three_way_eval --spec FILE --runs FILE --rates FILE
       --evidence-kind {synthetic_fixture,measured_public_pinned} [--root DIR]
The runs file maps arm IDs to local cohort directories and observation arrays.
Relative cohort paths are resolved under --root (the current directory by
default). The command writes the JSON report to stdout and never modifies inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections.abc import Iterable, Iterator
from itertools import combinations
from pathlib import Path
from urllib.parse import urlsplit

from hoa_cli.mirror.analyze import CohortInputs, _claim_usage_files, discover_cohort
from hoa_cli.mirror.compare import compare_cohorts
from hoa_cli.mirror.rates import RateTable, load_rate_table

ARMS = ("native_ci", "full_gdd", "frozen_oracle_exact_head")
EVIDENCE_ORIGINS = {
    "synthetic_fixture": "synthetic",
    "measured_public_pinned": "measured",
}
TIMINGS = ("wall_seconds", "human_seconds", "follow_up_edit_seconds")
OUTCOME_METRICS = (
    "accepted_results",
    "verified_outcomes",
    "unique_defects_by_severity",
    "unique_defects_total",
    "regressions",
    "first_pass_rate",
    "rework_count",
    "human_interventions",
    "cost_per_accepted_result_usd",
)
MEASUREMENT_STATES = {"pass", "fail", "not_run"}
RISK_CLASSES = {"low", "medium", "high"}
GIT_OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
PUBLIC_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}\Z")
REPO_COMPONENT = re.compile(r"[A-Za-z0-9_.-]+\Z")

PreparedRun = tuple[CohortInputs, dict[str, dict]]


def _origin(evidence_kind: str) -> str:
    if not isinstance(evidence_kind, str) or evidence_kind not in EVIDENCE_ORIGINS:
        raise ValueError(
            "evidence_kind must be synthetic_fixture or measured_public_pinned"
        )
    return EVIDENCE_ORIGINS[evidence_kind]


def _object(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{where}: expected an object")
    return value


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(
            f"{where}: expected a nonempty string without outer whitespace"
        )
    return value


def _enum(value: object, choices: set[str], where: str) -> str:
    text = _text(value, where)
    if text not in choices:
        raise ValueError(f"{where}: expected one of {', '.join(sorted(choices))}")
    return text


def _sha256(value: object, where: str) -> str:
    text = _text(value, where)
    if not SHA256.fullmatch(text) or not text.strip("0"):
        raise ValueError(f"{where}: expected a lowercase SHA-256 digest")
    return text


def _repository(value: object, measured: bool, where: str) -> str:
    text = _text(value, where)
    if not measured:
        return text
    url = urlsplit(text)
    segments = url.path.split("/")[1:]
    if (
        not PUBLIC_HOST.fullmatch(url.netloc)
        or len(segments) < 2
        or segments[-1].lower().endswith(".git")
        or (
            url.netloc in {"github.com", "codeberg.org", "bitbucket.org"}
            and len(segments) != 2
        )
        or any(
            not REPO_COMPONENT.fullmatch(part) or part in {".", ".."}
            for part in segments
        )
        or text != f"https://{url.netloc}{url.path}"
        or url.netloc.endswith(
            (".internal", ".localhost", ".local", ".test", ".invalid", ".example")
        )
    ):
        raise ValueError(
            f"{where}: expected a canonical HTTPS repository URL on a public host"
        )
    return text


def _commit(value: object, measured: bool, where: str) -> str:
    text = _text(value, where)
    if measured and (not GIT_OBJECT_ID.fullmatch(text) or not text.strip("0")):
        raise ValueError(f"{where}: expected a full lowercase Git commit object ID")
    return text


def _seconds(value: object, where: str) -> int | float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or value < 0:
        raise ValueError(f"{where}: expected finite nonnegative seconds or null")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{where}: expected finite nonnegative seconds or null")
    return value


def task_digest(task: dict) -> str:
    """Hash the entire frozen task row as sorted, compact UTF-8 JSON."""
    canonical = json.dumps(
        task, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_task(task: dict, measured: bool, where: str) -> None:
    for field in ("task_id", "prompt"):
        _text(task.get(field), f"{where}.{field}")
    _enum(task.get("risk"), RISK_CLASSES, f"{where}.risk")
    _repository(task.get("repository"), measured, f"{where}.repository")
    _commit(task.get("baseline_commit"), measured, f"{where}.baseline_commit")
    acceptance = task.get("acceptance")
    if not isinstance(acceptance, list) or not acceptance:
        raise ValueError(f"{where}.acceptance: expected a nonempty list")
    for index, criterion in enumerate(acceptance):
        _text(criterion, f"{where}.acceptance[{index}]")
    if ("hidden_spec_sha256" in task) != ("oracle_ref" in task):
        raise ValueError(f"{where}: declare oracle_ref and hidden_spec_sha256 together")
    if "hidden_spec_sha256" in task:
        _sha256(task["hidden_spec_sha256"], f"{where}.hidden_spec_sha256")
    if "oracle_ref" in task:
        _text(task["oracle_ref"], f"{where}.oracle_ref")


def task_index(spec: dict) -> dict[str, dict]:
    rows = _object(spec, "trial spec").get("tasks")
    if not isinstance(rows, list) or not rows:
        raise ValueError("trial spec.tasks: expected a nonempty list")
    indexed: dict[str, dict] = {}
    for index, row in enumerate(rows):
        where = f"trial spec.tasks[{index}]"
        task = _object(row, where)
        _validate_task(task, False, where)
        task_id = task["task_id"]
        if task_id in indexed:
            raise ValueError(f"{where}: duplicate task_id {task_id!r}")
        indexed[task_id] = task
    return indexed


def _warning(code: str, field: str, reason: str, task_id: str | None = None) -> dict:
    record = {"code": code, "field": field, "reason": reason}
    if task_id is not None:
        record["task_id"] = task_id
    return record


def _prepare_observation(
    row: dict, task: dict, name: str, evidence_kind: str, measured: bool
) -> dict:
    task_id = task["task_id"]
    where = f"{name}/{task_id}"
    if row.get("evidence_kind") != evidence_kind:
        raise ValueError(
            f"{where}: observation evidence_kind must match {evidence_kind!r}"
        )
    digest = _sha256(row.get("task_spec_sha256"), f"{where}.task_spec_sha256")
    repo = _repository(row.get("repository"), measured, f"{where}.repository")
    base = _commit(row.get("baseline_commit"), measured, f"{where}.baseline_commit")
    hidden = _enum(
        row.get("hidden_outcome"), MEASUREMENT_STATES, f"{where}.hidden_outcome"
    )
    shadow = _enum(
        row.get("shadow_status"), MEASUREMENT_STATES, f"{where}.shadow_status"
    )
    frozen_digest = task_digest(task)
    warning_rows = []
    for field, supplied, frozen in (
        ("task_spec_sha256", digest, frozen_digest),
        ("repository", repo, task["repository"]),
        ("baseline_commit", base, task["baseline_commit"]),
    ):
        if supplied != frozen:
            warning_rows.append(
                _warning(
                    "confounded",
                    field,
                    f"{where}: {field} differs from the frozen task",
                    task_id,
                )
            )
    task_bound = not warning_rows

    pins = {}
    for field in ("candidate_head", "verification_head", "verification_ref"):
        if field not in row:
            raise ValueError(f"{where}: missing {field}; use null if not recorded")
        value = row[field]
        if value is not None:
            value = (
                _text(value, f"{where}.{field}")
                if field == "verification_ref"
                else _commit(value, measured, f"{where}.{field}")
            )
        pins[field] = value
    candidate, verified, receipt = (
        pins[key] for key in ("candidate_head", "verification_head", "verification_ref")
    )
    if measured and any(len(pin) != len(base) for pin in (candidate, verified) if pin):
        raise ValueError(
            f"{where}: candidate and verification heads must use the baseline's Git object format"
        )
    outcomes_sha256 = row.get("outcomes_sha256")
    if outcomes_sha256 is not None:
        _sha256(outcomes_sha256, f"{where}.outcomes_sha256")
    if candidate is not None and verified is not None and candidate != verified:
        exact_head = "head_mismatch"
        warning_rows.append(
            _warning(
                "confounded",
                "verification_head",
                f"{where}: verification ran on a different head",
                task_id,
            )
        )
    elif candidate is None or verified is None or receipt is None:
        exact_head = "missing_verification"
        warning_rows.append(
            _warning(
                "uncomparable",
                "verification",
                f"{where}: missing candidate head or exact-head verification receipt",
                task_id,
            )
        )
    else:
        exact_head = "exact_head"

    oracle_ref = row.get("oracle_ref")
    oracle_sha256 = row.get("oracle_sha256")
    if oracle_ref is not None:
        _text(oracle_ref, f"{where}.oracle_ref")
    if oracle_sha256 is not None:
        _sha256(oracle_sha256, f"{where}.oracle_sha256")
    frozen_ref = task.get("oracle_ref")
    frozen_sha256 = task.get("hidden_spec_sha256")
    hidden_status = "not_run"
    if hidden != "not_run":
        if not all((oracle_ref, oracle_sha256, frozen_ref, frozen_sha256)):
            hidden_status = "missing_oracle_pin"
            warning_rows.append(
                _warning(
                    "uncomparable",
                    "oracle",
                    f"{where}: hidden result lacks a frozen task oracle or matching observation pins",
                    task_id,
                )
            )
        elif (
            (oracle_ref, oracle_sha256)
            != (
                frozen_ref,
                frozen_sha256,
            )
            or oracle_ref in {receipt, candidate, verified, base, repo}
            or oracle_sha256 in {outcomes_sha256, digest, candidate, verified, base}
        ):
            hidden_status = "oracle_mismatch"
            warning_rows.append(
                _warning(
                    "confounded",
                    "oracle",
                    f"{where}: hidden oracle differs from the frozen pin or uses the candidate verification receipt as its source",
                    task_id,
                )
            )
        elif exact_head != "exact_head" or not task_bound:
            hidden_status = "unverified"
        else:
            hidden_status = "bound"
    elif name == "frozen_oracle_exact_head":
        warning_rows.append(
            _warning(
                "uncomparable",
                "oracle",
                f"{where}: frozen-oracle run did not record a hidden result",
                task_id,
            )
        )

    return {
        "task_id": task_id,
        "evidence_kind": evidence_kind,
        "risk": task["risk"],
        "repository": repo,
        "baseline_commit": base,
        "task_spec_sha256": digest,
        "expected_task_spec_sha256": frozen_digest,
        **pins,
        "outcomes_sha256": outcomes_sha256,
        "verification_status": exact_head if task_bound else "task_mismatch",
        "oracle_ref": oracle_ref,
        "oracle_sha256": oracle_sha256,
        "expected_oracle_ref": frozen_ref,
        "expected_oracle_sha256": frozen_sha256,
        "hidden_status": hidden_status,
        "hidden_outcome": hidden if hidden_status in {"bound", "not_run"} else None,
        "reported_hidden_outcome": hidden,
        "shadow_status": shadow,
        **{key: _seconds(row.get(key), f"{where}.{key}") for key in TIMINGS},
        "warnings": warning_rows,
    }


def prepare_run(
    name: str, run: dict, tasks: dict, evidence_kind: str, root: Path
) -> PreparedRun:
    """Discover the raw Mirror inputs and verify task/receipt bindings in the run."""
    _text(name, "run name")
    origin = _origin(evidence_kind)
    measured = origin == "measured"
    run = _object(run, name)
    path = Path(_text(run.get("cohort"), f"{name}.cohort")).expanduser()
    rows = run.get("observations")
    if not isinstance(rows, list):
        raise ValueError(f"{name}.observations: expected a list")
    if not _object(tasks, "task index"):
        raise ValueError("trial must provide at least one frozen task")
    for task_id, task in tasks.items():
        _validate_task(_object(task, f"task {task_id}"), measured, f"task {task_id}")
        if task["task_id"] != task_id:
            raise ValueError(f"task index key {task_id!r} does not match its task_id")
    observed: dict[str, dict] = {}
    for index, row in enumerate(rows):
        where = f"{name}.observations[{index}]"
        row = _object(row, where)
        task_id = _text(row.get("task_id"), f"{where}.task_id")
        if task_id in observed:
            raise ValueError(f"{where}: duplicate task_id {task_id!r}")
        if task_id not in tasks:
            raise ValueError(f"{where}: unknown task_id {task_id!r}")
        observed[task_id] = _prepare_observation(
            row, tasks[task_id], name, evidence_kind, measured
        )
    for task_id in tasks.keys() - observed.keys():
        observed[task_id] = {
            "task_id": task_id,
            "evidence_kind": evidence_kind,
            "risk": tasks[task_id]["risk"],
            "expected_task_spec_sha256": task_digest(tasks[task_id]),
            "verification_status": "missing_observation",
            "hidden_status": "missing_observation",
            "hidden_outcome": None,
            "shadow_status": None,
            **dict.fromkeys(TIMINGS),
            "warnings": [
                _warning(
                    "uncomparable",
                    "observation",
                    f"{name}/{task_id}: observation missing",
                    task_id,
                )
            ],
        }
    inputs = discover_cohort(root / path, label=name)
    if measured and inputs.manifest.get("data_origin") != "measured":
        raise ValueError(
            f"{name}: measured evidence requires explicit data_origin='measured' in the Mirror cohort manifest"
        )
    inputs.manifest["name"] = name
    inputs.data_origin = origin
    return inputs, observed


def _run_details(
    prepared: PreparedRun, analysis: dict
) -> tuple[dict, list[dict], bool]:
    inputs, observations = prepared
    rows = {task["task_id"]: task for task in analysis["tasks"]}
    outcome_ids = set(analysis["outcomes"]["task_ids"])
    artifact_digest = None
    if len(inputs.outcomes_paths) > 1:
        raise ValueError(
            f"{inputs.label}: verification must bind a single Mirror outcomes artifact"
        )
    if inputs.outcomes_paths:
        with inputs.outcomes_paths[0].open("rb") as artifact:
            artifact_digest = hashlib.file_digest(artifact, "sha256").hexdigest()
    if unknown := outcome_ids - observations.keys():
        raise ValueError(
            f"{inputs.label}: unknown Mirror outcome task_id(s): {', '.join(sorted(unknown))}"
        )
    warnings = [
        _warning("uncomparable", "mirror_usage", f"{inputs.label}: {warning['reason']}")
        for warning in analysis["warnings"]
        if warning["code"]
        in {
            "missing_usage",
            "incomplete_source",
            "ambiguous_gdd_run",
            "duplicate_gdd_dispatch",
            "duplicate_gdd_execution",
        }
    ]
    if (
        extra_roots := {
            task_id for task_id, task in rows.items() if not task["parent_task_id"]
        }
        - observations.keys()
    ):
        warnings.append(
            _warning(
                "uncomparable",
                "mirror_task_scope",
                f"{inputs.label}: Mirror has root tasks outside the frozen task scope: {', '.join(sorted(extra_roots))}",
            )
        )
    details = {}
    outcomes_bound = True
    for task_id, observation in sorted(observations.items()):
        warnings.extend(observation["warnings"])
        mirror_task = rows.get(task_id, {})
        outcome = mirror_task.get("outcomes")
        hidden_status = observation["hidden_status"]
        hidden_outcome = observation["hidden_outcome"]
        if outcome is None:
            outcome_status = "missing_mirror_outcome"
            warnings.append(
                _warning(
                    "uncomparable",
                    "mirror_outcome",
                    f"{inputs.label}/{task_id}: no Mirror outcome linked to task usage",
                    task_id,
                )
            )
        elif observation["verification_status"] != "exact_head":
            outcome_status = "unverified"
        elif observation["outcomes_sha256"] != artifact_digest:
            outcome_status = "unbound_mirror_outcome"
            warnings.append(
                _warning(
                    "uncomparable",
                    "outcomes_sha256",
                    f"{inputs.label}/{task_id}: verification receipt does not bind the supplied Mirror outcomes artifact",
                    task_id,
                )
            )
        elif inputs.label == "frozen_oracle_exact_head" and hidden_status != "bound":
            outcome_status = "unverified_frozen_oracle"
        else:
            outcome_status = "verified"
        if outcome_status != "verified":
            outcome = None
            hidden_outcome = None
            if hidden_status == "bound":
                hidden_status = "unverified"
        outcomes_bound &= outcome is not None
        rework = mirror_task.get("roles", {}).get("rework")
        details[task_id] = {
            **{key: value for key, value in observation.items() if key != "warnings"},
            "hidden_status": hidden_status,
            "hidden_outcome": hidden_outcome,
            "mirror_outcome_status": outcome_status,
            "accepted": outcome["accepted"] if outcome is not None else None,
            "unique_defects_by_severity": outcome["unique_defects_by_severity"]
            if outcome is not None
            else None,
            "verified_outcomes": outcome["verified_outcomes"]
            if outcome is not None
            else None,
            "rework_usage": rework if rework and rework["records"] else None,
        }
    return details, warnings, outcomes_bound


def _timing_deltas(baseline: list[dict], candidate: list[dict]) -> dict:
    delta = dict.fromkeys(TIMINGS)
    for key in TIMINGS:
        if all(
            row.get(key) is not None for rows in (baseline, candidate) for row in rows
        ):
            try:
                total = math.fsum(
                    right[key] - left[key]
                    for left, right in zip(baseline, candidate, strict=True)
                )
            except (OverflowError, ValueError) as exc:
                raise ValueError(f"{key}: timing delta is out of range") from exc
            if not math.isfinite(total):
                raise ValueError(f"{key}: timing delta is out of range")
            delta[key] = total
    return delta


def _mirror_input_paths(inputs: CohortInputs) -> Iterator[Path]:
    for paths in (inputs.gdd_ledgers, inputs.outcomes_paths):
        for path in paths:
            yield path.expanduser().resolve()
    for roots in _claim_usage_files(inputs).values():
        for files in roots.values():
            for _, realpath in files:
                yield realpath


def _validate_comparison_inputs(
    runs: Iterable[PreparedRun], evidence_kind: str
) -> None:
    cohorts: dict[Path, int] = {}
    files: dict[tuple[int, int] | Path, int] = {}
    receipts: set[str] = set()
    for index, (inputs, observations) in enumerate(runs):
        for path in inputs.fixture_paths:
            cohort = path.expanduser().resolve()
            if cohorts.setdefault(cohort, index) != index:
                raise ValueError(
                    "compared runs must not share a Mirror cohort directory"
                )
        if any(
            row.get("evidence_kind") != evidence_kind for row in observations.values()
        ):
            raise ValueError(
                f"{inputs.label}: prepared evidence_kind disagrees with comparison"
            )
        for task_id, row in observations.items():
            if (receipt := row.get("verification_ref")) is not None:
                if receipt in receipts:
                    raise ValueError(
                        f"{inputs.label}/{task_id}: replayed verification_ref"
                    )
                receipts.add(receipt)
        for path in _mirror_input_paths(inputs):
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino) if stat.st_ino else path
            if files.setdefault(identity, index) != index:
                raise ValueError(
                    f"{inputs.label}: compared runs must not share a Mirror input file: {path}"
                )


def compare_runs(
    baseline: PreparedRun,
    candidates: list[PreparedRun],
    table: RateTable,
    evidence_kind: str,
) -> list[dict]:
    """Return Mirror's pair deltas with explicit trial-integrity limits."""
    _validate_comparison_inputs((baseline, *candidates), evidence_kind)
    return _compare_validated_runs(baseline, candidates, table, evidence_kind)


def _compare_validated_runs(
    baseline: PreparedRun,
    candidates: list[PreparedRun],
    table: RateTable,
    evidence_kind: str,
) -> list[dict]:
    mirror = compare_cohorts(
        baseline[0],
        [run[0] for run in candidates],
        table,
        data_origin=_origin(evidence_kind),
    )
    analyses = mirror["cohorts"]
    before_after = mirror["before_after"]
    base_rows, base_warnings, base_bound = _run_details(baseline, analyses["baseline"])
    base_metrics = before_after["baseline"]
    if not base_bound:
        base_metrics = {**base_metrics, **dict.fromkeys(OUTCOME_METRICS)}
    result = []
    for run, analysis, comparison in zip(
        candidates, analyses["candidates"], before_after["candidates"], strict=True
    ):
        cand_rows, cand_warnings, cand_bound = _run_details(run, analysis)
        extra = [*base_warnings, *cand_warnings]
        tasks_matched = base_rows.keys() == cand_rows.keys()
        if not tasks_matched:
            extra.append(
                _warning(
                    "confounded",
                    "task_scope",
                    "the runs were prepared with different frozen task sets",
                )
            )
        tasks = []
        for task_id in sorted(base_rows.keys() | cand_rows.keys()):
            left = base_rows.get(task_id)
            right = cand_rows.get(task_id)
            if (
                left
                and right
                and left["expected_task_spec_sha256"]
                != right["expected_task_spec_sha256"]
            ):
                tasks_matched = False
                extra.append(
                    _warning(
                        "confounded",
                        "task_spec_sha256",
                        f"{task_id}: the arms were prepared against different frozen task specifications",
                        task_id,
                    )
                )
            tasks.append(
                {
                    "task_id": task_id,
                    "risk": (left or right)["risk"],
                    "baseline": left,
                    "candidate": right,
                    "delta": _timing_deltas([left or {}], [right or {}]),
                }
            )
        warnings = [*comparison["warnings"], *extra]
        codes = {warning["code"] for warning in warnings}
        comparability = (
            "confounded"
            if "confounded" in codes
            else "uncomparable"
            if "uncomparable" in codes
            else "comparable"
        )
        claims = {**comparison["claims"], "causal_claims_allowed": False}
        if comparability != "comparable":
            claims["savings_claim"] = None
            claims["reason"] = next(
                warning["reason"]
                for warning in warnings
                if warning["code"] == comparability
            )
        delta = {
            **comparison["delta"],
            **_timing_deltas(
                [task["baseline"] or {} for task in tasks],
                [task["candidate"] or {} for task in tasks],
            ),
        }
        if not (base_bound and cand_bound and tasks_matched):
            delta.update(dict.fromkeys(OUTCOME_METRICS))
        candidate_metrics = {
            key: value
            for key, value in comparison.items()
            if key
            not in {
                "matched",
                "confounded",
                "uncomparable",
                "warnings",
                "delta",
                "marginal",
                "claims",
            }
        }
        if not cand_bound:
            candidate_metrics.update(dict.fromkeys(OUTCOME_METRICS))
        result.append(
            {
                "baseline": baseline[0].label,
                "candidate": run[0].label,
                "comparability": comparability,
                "claims": claims,
                "warnings": warnings,
                "delta": delta,
                "baseline_metrics": base_metrics,
                "candidate_metrics": candidate_metrics,
                "baseline_distributions": analyses["baseline"]["distributions"],
                "candidate_distributions": analysis["distributions"],
                "tasks": tasks,
            }
        )
    return result


def evaluate_three_way(
    spec: dict,
    runs: dict,
    table: RateTable,
    *,
    evidence_kind: str,
    root: Path = Path("."),
) -> dict:
    """Compare native+CI, full GDD, and exact-head frozen oracle pairwise."""
    origin = _origin(evidence_kind)
    tasks = task_index(spec)
    runs = _object(runs, "runs")
    arms = _object(spec.get("arms"), "trial spec.arms")
    if arms.keys() != set(ARMS) or runs.keys() != set(ARMS):
        raise ValueError(
            f"trial spec.arms and runs must contain exactly {', '.join(ARMS)}"
        )
    prepared = [
        prepare_run(name, runs[name], tasks, evidence_kind, root) for name in ARMS
    ]
    comparisons = compare_runs(prepared[0], prepared[1:], table, evidence_kind)
    comparisons.extend(
        _compare_validated_runs(prepared[1], prepared[2:], table, evidence_kind)
    )
    return {
        "schema_version": "hoa.eval.three-way.v1",
        "evidence_kind": evidence_kind,
        "data_origin": origin,
        "arm_pairs": [list(pair) for pair in combinations(ARMS, 2)],
        "task_count": len(tasks),
        "shadow_validation_blocking": False,
        "comparisons": comparisons,
        "limitations": [
            "Observational comparisons never imply causation.",
            "Frozen task, head, and oracle checks validate supplied records, not repository visibility, remote contents, or receipts.",
            "Shadow status is advisory; it is neither an acceptance result nor a merge gate.",
            "Null means unavailable or unverified, not zero or a passing result.",
        ],
    }


def _json_pairs(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value!r}")


def _json_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"out-of-range JSON number {value!r}")
    return result


def load_json_object(path: Path) -> dict:
    """Read a local JSON object with unique keys and finite numbers."""
    try:
        result = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_json_constant,
            parse_float=_json_float,
        )
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return _object(result, str(path))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument("--rates", required=True, type=Path)
    parser.add_argument(
        "--evidence-kind", required=True, choices=tuple(EVIDENCE_ORIGINS)
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="base directory for relative cohort paths",
    )
    args = parser.parse_args()
    try:
        report = evaluate_three_way(
            load_json_object(args.spec),
            load_json_object(args.runs),
            load_rate_table(args.rates),
            evidence_kind=args.evidence_kind,
            root=args.root,
        )
        output = json.dumps(report, indent=2, allow_nan=False)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(output)


if __name__ == "__main__":
    main()
