"""Report invariants: fail closed on double counting, missing-as-zero, and bad claims."""

from __future__ import annotations

from ..proposal_record import comparison_evidence_ref, validate_proposal_list
from .models import ALL_TOKEN_FIELDS

SEVERITIES = ("critical", "high", "medium", "low")
MARGINAL_COMPUTED = "computed"
MARGINAL_NULL_STATUSES = {
    "undefined",
    "dominated",
    "confounded",
    "uncomparable",
    "incomplete_usage",
    "unknown_cost",
    "no_outcomes",
    "not_applicable",
}


def _check_tokens(tokens: object, loc: str, *, require_sum: bool) -> None:
    if not isinstance(tokens, dict):
        raise ValueError(f"{loc}: tokens must be an object")
    for field in ALL_TOKEN_FIELDS:
        if field not in tokens:
            raise ValueError(f"{loc}: missing token field {field!r}")
        value = tokens[field]
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise ValueError(
                f"{loc}.{field}: must be null or a non-negative integer, got {value!r}"
            )
    input_tokens = tokens["input_tokens"]
    output_tokens = tokens["output_tokens"]
    total = tokens["total_tokens"]
    if require_sum:
        if input_tokens is None or output_tokens is None or total is None:
            raise ValueError(
                f"{loc}: complete token breakdown requires input, output, and total tokens"
            )
        if total != input_tokens + output_tokens:
            raise ValueError(
                f"{loc}.total_tokens={total} must equal input_tokens+output_tokens="
                f"{input_tokens + output_tokens} (cache/reasoning subsets are never added again)"
            )


def _check_cost(cost: object, loc: str) -> None:
    if not isinstance(cost, dict):
        raise ValueError(f"{loc}: cost must be an object")
    for key in ("priced", "estimated", "unknown"):
        if not isinstance(cost.get(key), dict):
            raise ValueError(f"{loc}: cost.{key} must be an object")
    unknown = cost["unknown"]
    if unknown.get("usd") is not None:
        raise ValueError(
            f"{loc}: unknown cost usd must be null (missing price is never coerced to zero)"
        )
    for key in ("priced", "estimated"):
        part = cost[key]
        usd = part.get("usd")
        records = part.get("records")
        if isinstance(records, bool) or not isinstance(records, int) or records < 0:
            raise ValueError(
                f"{loc}: cost.{key}.records must be a non-negative integer"
            )
        if records == 0 and usd is not None:
            raise ValueError(f"{loc}: cost.{key}.usd must be null when records == 0")
        if records > 0 and usd is None:
            raise ValueError(f"{loc}: cost.{key}.usd must be numeric when records > 0")
        if usd is not None and (
            isinstance(usd, bool) or not isinstance(usd, (int, float)) or usd < 0
        ):
            raise ValueError(
                f"{loc}: cost.{key}.usd must be a non-negative number or null"
            )
    complete = cost.get("complete")
    if not isinstance(complete, bool):
        raise ValueError(f"{loc}: cost.complete must be a boolean")
    if not complete:
        if cost.get("total_usd") is not None:
            raise ValueError(
                f"{loc}: cost.total_usd must be null when cost is incomplete"
            )
    else:
        if unknown.get("records"):
            raise ValueError(f"{loc}: complete cost must have zero unknown records")
        if cost.get("total_usd") is None:
            raise ValueError(f"{loc}: complete cost must have numeric total_usd")


def _check_coverage(
    counts: dict, loc: str, *, pct: object, source_incomplete: bool
) -> bool:
    keys = ("turns_total", "turns_with_usage", "turns_with_token_breakdown")
    for key in keys:
        value = counts.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{loc}: {key} must be a non-negative integer")
    total, with_usage, with_breakdown = (counts[key] for key in keys)
    if not with_breakdown <= with_usage <= total:
        raise ValueError(
            f"{loc}: coverage invalid: expected 0 <= turns_with_token_breakdown <= turns_with_usage <= turns_total"
        )
    if total == 0 or source_incomplete:
        if pct is not None:
            raise ValueError(
                f"{loc}: coverage percentage must be null when sources are incomplete or turns_total == 0"
            )
    else:
        expected = round(100.0 * with_usage / total, 4)
        if (
            not isinstance(pct, (int, float))
            or isinstance(pct, bool)
            or not abs(pct - expected) <= 0.01
        ):
            raise ValueError(
                f"{loc}: coverage percentage={pct!r} inconsistent with {with_usage}/{total} (expected {expected})"
            )
    return total > 0 and with_breakdown == total


def _validate_analysis_core(report: dict, loc: str = "report") -> None:
    if report.get("schema_version") != "hoa.mirror.analyze.v1":
        raise ValueError(
            f"{loc}: unexpected schema_version {report.get('schema_version')!r}"
        )
    origin = report.get("data_origin")
    if origin not in ("measured", "synthetic"):
        raise ValueError(f"{loc}: invalid data_origin {origin!r}")
    cohort = report.get("cohort")
    if not isinstance(cohort, dict) or cohort.get("data_origin") != origin:
        raise ValueError(
            f"{loc}.cohort.data_origin must match {loc}.data_origin={origin!r}"
        )
    summary = report.get("summary")
    if not isinstance(summary, dict):
        raise ValueError(f"{loc}: summary must be an object")
    # Summary coverage uses turns_total/turns_with_usage at summary level, pct in coverage.
    coverage = summary.get("coverage")
    if not isinstance(coverage, dict):
        raise ValueError(f"{loc}.summary: coverage must be an object")
    source_incomplete = any(
        source.get("skipped_lines")
        or source.get("errors")
        or source.get("status") == "not-found"
        for source in report.get("sources", ())
    )
    require_sum = _check_coverage(
        summary,
        f"{loc}.summary",
        pct=coverage.get("turns_pct"),
        source_incomplete=source_incomplete,
    )
    _check_tokens(summary.get("tokens"), f"{loc}.summary", require_sum=require_sum)
    _check_cost(summary.get("cost"), f"{loc}.summary")
    sessions_pct = coverage.get("sessions_pct")
    if source_incomplete and (sessions_pct is not None or summary["cost"]["complete"]):
        raise ValueError(
            f"{loc}.summary: incomplete sources cannot report complete coverage or cost"
        )
    if sessions_pct is not None and not (0 <= float(sessions_pct) <= 100):
        raise ValueError(
            f"{loc}.summary: coverage sessions_pct out of range: {sessions_pct!r}"
        )

    tasks = report.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError(f"{loc}: tasks must be a list")
    for index, task in enumerate(tasks):
        tloc = f"{loc}.tasks[{index}]"
        if not isinstance(task, dict):
            raise ValueError(f"{tloc}: must be an object")
        coverage = task.get("coverage")
        if not isinstance(coverage, dict):
            raise ValueError(f"{tloc}: coverage must be an object")
        require_sum = _check_coverage(
            coverage, tloc, pct=coverage.get("pct"), source_incomplete=source_incomplete
        )
        _check_tokens(task.get("tokens"), tloc, require_sum=require_sum)
        _check_cost(task.get("cost"), tloc)
        roles = task.get("roles")
        if not isinstance(roles, dict):
            raise ValueError(f"{tloc}: roles must be an object")
        for field in ALL_TOKEN_FIELDS:
            task_value = task["tokens"][field]
            role_values = []
            for role in ("parent", "worker", "stages", "retries", "review", "rework"):
                role_obj = roles.get(role)
                if not isinstance(role_obj, dict) or not isinstance(
                    role_obj.get("tokens"), dict
                ):
                    raise ValueError(f"{tloc}: roles.{role} must carry tokens")
                role_values.append(role_obj["tokens"].get(field))
            known = [value for value in role_values if value is not None]
            expected = sum(known) if known else None
            if expected != task_value:
                raise ValueError(
                    f"{tloc}: role token sum mismatch for {field}: roles sum to {expected!r}, "
                    f"task total is {task_value!r}"
                )
        for role, role_obj in roles.items():
            rloc = f"{tloc}.roles.{role}"
            coverage = role_obj.get("coverage")
            if not isinstance(coverage, dict):
                raise ValueError(f"{rloc}: coverage must be an object")
            require_sum = _check_coverage(
                coverage,
                rloc,
                pct=coverage.get("pct"),
                source_incomplete=source_incomplete,
            )
            _check_tokens(role_obj.get("tokens"), rloc, require_sum=require_sum)
            _check_cost(role_obj.get("cost"), rloc)
    outcomes = report.get("outcomes")
    if isinstance(outcomes, dict):
        if outcomes.get("present"):
            by_severity = outcomes.get("unique_defects_by_severity")
            if not isinstance(by_severity, dict) or any(
                severity not in by_severity for severity in SEVERITIES
            ):
                raise ValueError(
                    f"{loc}.outcomes: unique_defects_by_severity must contain every severity"
                )
            severity_total = sum(
                int(by_severity[severity] or 0) for severity in SEVERITIES
            )
            if outcomes.get("unique_defects_total") != severity_total:
                raise ValueError(
                    f"{loc}.outcomes: unique_defects_total={outcomes.get('unique_defects_total')!r} "
                    f"does not equal severity sum {severity_total}"
                )
            accepted = outcomes.get("accepted_results")
            verified = outcomes.get("verified_outcomes")
            if (
                accepted is not None
                and verified is not None
                and verified != accepted + severity_total
            ):
                raise ValueError(
                    f"{loc}.outcomes: verified_outcomes={verified} must equal accepted_results={accepted} "
                    f"+ unique_defects_total={severity_total}"
                )
        ratio = outcomes.get("cost_per_accepted_result")
        if isinstance(ratio, dict):
            status = ratio.get("status")
            if status == "computed":
                if ratio.get("value_usd") is None:
                    raise ValueError(
                        f"{loc}.outcomes.cost_per_accepted_result: computed requires value_usd"
                    )
                if ratio.get("provenance") not in ("priced", "estimated"):
                    raise ValueError(
                        f"{loc}.outcomes.cost_per_accepted_result: computed requires priced/estimated provenance, "
                        f"got {ratio.get('provenance')!r}"
                    )
            elif status in {
                "undefined",
                "unknown_cost",
                "incomplete_usage",
                "no_outcomes",
            }:
                if ratio.get("value_usd") is not None:
                    raise ValueError(
                        f"{loc}.outcomes.cost_per_accepted_result: status {status} requires value_usd null"
                    )


def validate_analysis_report(report: object) -> dict:
    if not isinstance(report, dict):
        raise ValueError("report must be a JSON object")
    _validate_analysis_core(report, "report")
    return report


def _check_marginal_metric(metric: object, loc: str, *, value_key: str) -> None:
    if not isinstance(metric, dict):
        raise ValueError(f"{loc}: must be an object")
    status = metric.get("status")
    value = metric.get(value_key)
    if status == MARGINAL_COMPUTED:
        if (
            value is None
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
        ):
            raise ValueError(f"{loc}: computed status requires numeric {value_key}")
    elif status in MARGINAL_NULL_STATUSES:
        if value is not None:
            raise ValueError(f"{loc}: status {status} requires {value_key} null")
    else:
        raise ValueError(f"{loc}: unsupported status {status!r}")


def validate_compare_report(report: object) -> dict:
    from .compare import _usage_complete

    if not isinstance(report, dict):
        raise ValueError("report must be a JSON object")
    if report.get("schema_version") != "hoa.mirror.compare.v1":
        raise ValueError(
            f"report: unexpected schema_version {report.get('schema_version')!r}"
        )
    origin = report.get("data_origin")
    if origin not in ("measured", "synthetic"):
        raise ValueError(f"report: invalid data_origin {origin!r}")
    cohorts = report.get("cohorts")
    if not isinstance(cohorts, dict) or not isinstance(cohorts.get("baseline"), dict):
        raise ValueError("report.cohorts.baseline must be an analysis object")
    candidates = cohorts.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("report.cohorts.candidates must be a non-empty list")
    baseline = cohorts["baseline"]
    for loc, cohort in (
        ("report.cohorts.baseline", baseline),
        *(
            (f"report.cohorts.candidates[{index}]", cohort)
            for index, cohort in enumerate(candidates)
        ),
    ):
        if not isinstance(cohort, dict):
            raise ValueError(f"{loc}: must be an object")
        if cohort.get("data_origin") != origin:
            raise ValueError(
                f"{loc}.data_origin must match report.data_origin={origin!r}"
            )
        _validate_analysis_core(cohort, loc)
    after = report.get("before_after")
    if not isinstance(after, dict) or not isinstance(after.get("candidates"), list):
        raise ValueError("report.before_after.candidates must be a list")
    if len(after["candidates"]) != len(candidates):
        raise ValueError("report.before_after.candidates length mismatch")
    before = after.get("baseline")
    if (
        not isinstance(before, dict)
        or not isinstance(before.get("name"), str)
        or not before["name"]
    ):
        raise ValueError("report.before_after.baseline must carry a comparison name")
    names = {before["name"]}
    eligible_refs: set[str] = set()
    restricted_refs: set[str] = set()
    baseline_complete = _usage_complete(baseline)
    for index, (comparison, candidate) in enumerate(
        zip(after["candidates"], candidates)
    ):
        loc = f"report.before_after.candidates[{index}]"
        if not isinstance(comparison, dict):
            raise ValueError(f"{loc}: must be an object")
        name = comparison.get("name")
        if not isinstance(name, str) or not name or name in names:
            raise ValueError(f"{loc}.name must be unique and non-empty, got {name!r}")
        names.add(name)
        warnings = comparison.get("warnings")
        if not isinstance(warnings, list):
            raise ValueError(f"{loc}.warnings must be a list")
        codes = {
            str(warning.get("code"))
            for warning in warnings
            if isinstance(warning, dict)
        }
        restricted = bool(codes & {"confounded", "uncomparable"})
        for flag, expected in (
            ("confounded", "confounded" in codes),
            ("uncomparable", "uncomparable" in codes),
            ("matched", not restricted),
        ):
            if comparison.get(flag) is not expected:
                raise ValueError(
                    f"{loc}.{flag} is inconsistent with comparison warnings"
                )
        if ("synthetic_data" in codes) != (origin == "synthetic"):
            raise ValueError(
                f"{loc}.warnings has a synthetic_data label inconsistent with report.data_origin"
            )
        complete = baseline_complete and _usage_complete(candidate)
        ref = comparison_evidence_ref(before["name"], name)
        (restricted_refs if restricted or not complete else eligible_refs).add(ref)
        comparison_delta = comparison.get("delta")
        if not isinstance(comparison_delta, dict):
            raise ValueError(f"{loc}.delta must be an object")
        if not complete and any(
            comparison_delta.get(key) is not None
            for key in ("total_tokens", "tokens_ratio")
        ):
            raise ValueError(
                f"{loc}.delta: token delta and ratio require complete usage"
            )
        claims = comparison.get("claims")
        if not isinstance(claims, dict):
            raise ValueError(f"{loc}.claims must be an object")
        if claims.get("causal_claims_allowed") is not False:
            raise ValueError(
                f"{loc}: observational comparisons must not emit causal claims"
            )
        savings = claims.get("savings_claim")
        if savings is not None:
            if restricted or not complete or origin == "synthetic":
                raise ValueError(
                    f"{loc}: savings_claim requires complete, matched measured cohorts"
                )
            if not isinstance(savings, dict) or savings.get("causal") is not False:
                raise ValueError(f"{loc}.savings_claim must be descriptive, not causal")
        marginal = comparison.get("marginal")
        if not isinstance(marginal, dict):
            raise ValueError(f"{loc}.marginal must be an object")
        delta = marginal.get("delta_verified_outcomes")
        if delta is not None and (
            isinstance(delta, bool) or not isinstance(delta, int)
        ):
            raise ValueError(
                f"{loc}.marginal.delta_verified_outcomes must be null or an integer"
            )
        tokens_metric = marginal.get("tokens_per_additional_verified_outcome")
        _check_marginal_metric(
            tokens_metric,
            f"{loc}.marginal.tokens_per_additional_verified_outcome",
            value_key="value",
        )
        spend_metric = marginal.get("spend_usd_per_additional_verified_outcome")
        _check_marginal_metric(
            spend_metric,
            f"{loc}.marginal.spend_usd_per_additional_verified_outcome",
            value_key="value_usd",
        )
        for name, metric in (("tokens", tokens_metric), ("spend", spend_metric)):
            if metric.get("status") == MARGINAL_COMPUTED:
                if not complete:
                    raise ValueError(
                        f"{loc}.marginal.{name}: computed status requires complete usage"
                    )
                if delta is None or delta <= 0:
                    raise ValueError(
                        f"{loc}.marginal.{name}: computed status requires positive delta_verified_outcomes"
                    )
            if restricted:
                expected_status = (
                    "confounded" if "confounded" in codes else "uncomparable"
                )
                if metric.get("status") != expected_status:
                    raise ValueError(
                        f"{loc}.marginal.{name}: expected status {expected_status!r} for {expected_status} comparison"
                    )
    for proposal in validate_proposal_list(
        report.get("proposals"), expected_origin=origin
    ):
        refs = {
            ref["ref"] for ref in proposal["evidence_refs"] if ref["source"] == "mirror"
        }
        if refs & restricted_refs or not refs & eligible_refs:
            raise ValueError(
                f"proposal {proposal['proposal_id']!r}: evidence_refs must cite a matched candidate with complete usage"
            )
    return report
