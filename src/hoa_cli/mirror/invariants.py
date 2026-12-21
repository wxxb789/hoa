"""Report invariants: fail closed on double counting, missing-as-zero, and bad claims."""

from __future__ import annotations

from .models import ALL_TOKEN_FIELDS
from .proposals import validate_proposal_list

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


def _check_tokens(tokens: object, loc: str, *, require_sum: bool = True) -> None:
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
    if (
        require_sum
        and input_tokens is not None
        and output_tokens is not None
        and total is not None
    ):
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
    coverage: object, loc: str, *, total_key: str, with_key: str, pct_key: str
) -> None:
    if not isinstance(coverage, dict):
        raise ValueError(f"{loc}: coverage must be an object")
    total = coverage.get(total_key)
    with_usage = coverage.get(with_key)
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise ValueError(f"{loc}: {total_key} must be a non-negative integer")
    if (
        isinstance(with_usage, bool)
        or not isinstance(with_usage, int)
        or with_usage < 0
    ):
        raise ValueError(f"{loc}: {with_key} must be a non-negative integer")
    if with_usage > total:
        raise ValueError(
            f"{loc}: coverage invalid: {with_key}={with_usage} exceeds {total_key}={total}"
        )
    pct = coverage.get(pct_key)
    if total == 0:
        if pct is not None:
            raise ValueError(f"{loc}: {pct_key} must be null when {total_key} == 0")
    else:
        expected = round(100.0 * with_usage / total, 4)
        if pct is None or abs(float(pct) - expected) > 0.01:
            raise ValueError(
                f"{loc}: coverage {pct_key}={pct!r} inconsistent with {with_usage}/{total} (expected {expected})"
            )


def _validate_analysis_core(report: dict, loc: str = "report") -> None:
    if report.get("schema_version") != "hoa.mirror.analyze.v1":
        raise ValueError(
            f"{loc}: unexpected schema_version {report.get('schema_version')!r}"
        )
    if report.get("data_origin") not in ("measured", "synthetic"):
        raise ValueError(f"{loc}: invalid data_origin {report.get('data_origin')!r}")
    summary = report.get("summary")
    if not isinstance(summary, dict):
        raise ValueError(f"{loc}: summary must be an object")
    _check_tokens(summary.get("tokens"), f"{loc}.summary", require_sum=False)
    _check_cost(summary.get("cost"), f"{loc}.summary")
    # Summary coverage uses turns_total/turns_with_usage at summary level, pct in coverage.
    coverage = summary["coverage"]
    turns_total = summary.get("turns_total")
    turns_with = summary.get("turns_with_usage")
    if (
        isinstance(turns_total, bool)
        or not isinstance(turns_total, int)
        or turns_total < 0
    ):
        raise ValueError(f"{loc}.summary: turns_total must be a non-negative integer")
    if (
        isinstance(turns_with, bool)
        or not isinstance(turns_with, int)
        or turns_with < 0
    ):
        raise ValueError(
            f"{loc}.summary: turns_with_usage must be a non-negative integer"
        )
    if turns_with > turns_total:
        raise ValueError(
            f"{loc}.summary: coverage invalid: turns_with_usage={turns_with} exceeds turns_total={turns_total}"
        )
    expected_pct = round(100.0 * turns_with / turns_total, 4) if turns_total else None
    pct = coverage.get("turns_pct")
    if expected_pct is None:
        if pct is not None:
            raise ValueError(
                f"{loc}.summary: coverage turns_pct must be null when turns_total == 0"
            )
    elif pct is None or abs(float(pct) - expected_pct) > 0.01:
        raise ValueError(
            f"{loc}.summary: coverage turns_pct={pct!r} inconsistent with {turns_with}/{turns_total}"
        )
    sessions_pct = coverage.get("sessions_pct")
    if sessions_pct is not None and not (0 <= float(sessions_pct) <= 100):
        raise ValueError(
            f"{loc}.summary: coverage sessions_pct out of range: {sessions_pct!r}"
        )

    tasks = report.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError(f"{loc}: tasks must be a list")
    has_total_only = False
    for index, task in enumerate(tasks):
        tloc = f"{loc}.tasks[{index}]"
        if not isinstance(task, dict):
            raise ValueError(f"{tloc}: must be an object")
        _check_tokens(task.get("tokens"), tloc)
        task_tokens = task["tokens"]
        if task_tokens.get("total_tokens") is not None and (
            task_tokens.get("input_tokens") is None
            or task_tokens.get("output_tokens") is None
        ):
            has_total_only = True
        _check_cost(task.get("cost"), tloc)
        _check_coverage(
            task.get("coverage"),
            tloc,
            total_key="turns_total",
            with_key="turns_with_usage",
            pct_key="pct",
        )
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
            _check_tokens(role_obj.get("tokens"), f"{tloc}.roles.{role}")
            _check_cost(role_obj.get("cost"), f"{tloc}.roles.{role}")
    summary_tokens = summary["tokens"]
    s_in = summary_tokens.get("input_tokens")
    s_out = summary_tokens.get("output_tokens")
    s_total = summary_tokens.get("total_tokens")
    if (
        s_in is not None
        and s_out is not None
        and s_total is not None
        and not has_total_only
    ):
        if s_total != s_in + s_out:
            raise ValueError(
                f"{loc}.summary.total_tokens={s_total} must equal input_tokens+output_tokens="
                f"{s_in + s_out} (cache/reasoning subsets are never added again)"
            )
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
    _validate_analysis_core(cohorts["baseline"], "report.cohorts.baseline")
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            raise ValueError(f"report.cohorts.candidates[{index}]: must be an object")
        _validate_analysis_core(candidate, f"report.cohorts.candidates[{index}]")
    after = report.get("before_after")
    if not isinstance(after, dict) or not isinstance(after.get("candidates"), list):
        raise ValueError("report.before_after.candidates must be a list")
    if len(after["candidates"]) != len(candidates):
        raise ValueError("report.before_after.candidates length mismatch")
    any_restricted = False
    for index, comparison in enumerate(after["candidates"]):
        loc = f"report.before_after.candidates[{index}]"
        if not isinstance(comparison, dict):
            raise ValueError(f"{loc}: must be an object")
        warnings = comparison.get("warnings")
        if not isinstance(warnings, list):
            raise ValueError(f"{loc}.warnings must be a list")
        codes = {
            str(warning.get("code"))
            for warning in warnings
            if isinstance(warning, dict)
        }
        restricted = (
            bool(codes & {"confounded", "uncomparable"})
            or comparison.get("matched") is not True
        )
        claims = comparison.get("claims")
        if not isinstance(claims, dict):
            raise ValueError(f"{loc}.claims must be an object")
        if restricted:
            any_restricted = True
            if (
                claims.get("causal_claims_allowed") is not False
                or claims.get("savings_claim") is not None
            ):
                raise ValueError(
                    f"{loc}: confounded or uncomparable comparison must not emit causal claims or savings_claim"
                )
        if origin == "synthetic":
            if (
                claims.get("causal_claims_allowed") is not False
                or claims.get("savings_claim") is not None
            ):
                raise ValueError(
                    f"{loc}: synthetic comparison must not emit causal claims or savings_claim"
                )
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
                if delta is None or delta <= 0:
                    raise ValueError(
                        f"{loc}.marginal.{name}: computed status requires positive delta_verified_outcomes"
                    )
            if codes & {"confounded", "uncomparable"}:
                expected_status = (
                    "confounded" if "confounded" in codes else "uncomparable"
                )
                if metric.get("status") != expected_status:
                    raise ValueError(
                        f"{loc}.marginal.{name}: expected status {expected_status!r} for {expected_status} comparison"
                    )
    proposals = report.get("proposals")
    validate_proposal_list(
        proposals, expected_origin=origin if origin == "synthetic" else None
    )
    if origin == "synthetic":
        for proposal in proposals:
            if proposal.get("data_origin") != "synthetic":
                raise ValueError(
                    "synthetic report proposals must carry data_origin='synthetic'"
                )
    if any_restricted:
        proposals_for_restricted = [
            p
            for p in proposals
            if any(
                isinstance(comparison, dict)
                and isinstance(comparison.get("claims"), dict)
                and comparison["claims"].get("causal_claims_allowed") is False
                for comparison in after["candidates"]
            )
        ]
        # Confounded/uncomparable candidates never generate proposals.
        confounded_names = {
            str(candidate.get("cohort", {}).get("name"))
            for candidate, comparison in zip(candidates, after["candidates"])
            if comparison.get("confounded") or comparison.get("uncomparable")
        }
        for proposal in proposals_for_restricted:
            for ref in proposal.get("evidence_refs", []):
                ref_text = str(ref.get("ref") or "")
                if any(name and name in ref_text for name in confounded_names):
                    raise ValueError(
                        "confounded/uncomparable candidates must not produce proposals"
                    )
    return report
