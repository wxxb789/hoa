"""Concise terminal views and self-contained HTML bundle reports for Mirror."""

from __future__ import annotations

import html
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .paths import BundlePaths

SYNTHETIC_BANNER = "SYNTHETIC LABELED SCENARIO — NOT PERSONAL MEASURED EVIDENCE"


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt_tokens(value: object) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.6g}"
    return str(value)


def _fmt_usd(value: object) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 0:
            return "$0"
        if abs(value) < 1e-6:
            return f"${value:.6g}"
        if abs(value) < 1:
            return f"${value:.6f}".rstrip("0").rstrip(".")
        return f"${value:,.4f}"
    return str(value)


def _fmt_pct(value: object) -> str:
    if value is None:
        return "unknown"
    return f"{float(value):.2f}%"


def _tokens_line(tokens: dict) -> str:
    return " ".join(
        f"{key}={_fmt_tokens(tokens.get(key))}"
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "reasoning_tokens",
            "total_tokens",
        )
    )


def _cost_line(cost: dict) -> str:
    priced = cost["priced"]
    estimated = cost["estimated"]
    unknown = cost["unknown"]
    priced_part = f"{_fmt_usd(priced['usd'])} ({priced['records']} records"
    if priced.get("source"):
        priced_part += (
            f", source={priced['source']}, effective={priced['effective_date']}"
        )
    priced_part += ")"
    estimated_part = f"{_fmt_usd(estimated['usd'])} ({estimated['records']} records)"
    unknown_part = f"records={unknown['records']} usd=null"
    return (
        f"priced={priced_part}; estimated={estimated_part}; unknown={unknown_part}; "
        f"total={_fmt_usd(cost['total_usd'])}; provenance={cost['provenance']}; complete={cost['complete']}"
    )


def _text_distributions(
    distributions: dict, *, label: str = "Distributions"
) -> list[str]:
    lines = [f"{label}:"]
    for name, dist in distributions.items():
        fmt = _fmt_usd if name.endswith("_usd") else _fmt_tokens
        uncertainty = dist.get("uncertainty_warning") or (
            f"bootstrap 95% CI=[{fmt(dist.get('ci_low'))}, {fmt(dist.get('ci_high'))}]"
        )
        lines.append(
            f"  - {name}: n={dist['n']} excluded_unknown={dist.get('excluded_unknown', 0)} "
            f"median={fmt(dist.get('median'))} IQR={fmt(dist.get('iqr'))} "
            f"p90={fmt(dist.get('p90'))}; {uncertainty}"
        )
    return lines


def render_text_analysis(report: dict) -> str:
    lines: list[str] = []
    synthetic = report.get("data_origin") == "synthetic"
    header = "HOA Mirror — Analysis"
    if synthetic:
        header += f" [{SYNTHETIC_BANNER}]"
    lines.append(header)
    cohort = report.get("cohort", {})
    lines.append(
        f"Origin: {report.get('data_origin')} | Cohort: {cohort.get('name', 'cohort')} | "
        f"Tasks: {report['summary'].get('tasks')} | Sessions: {report['summary'].get('sessions')}"
    )
    summary = report["summary"]
    coverage = summary["coverage"]
    lines.append(
        f"Coverage: turns {summary['turns_with_usage']}/{summary['turns_total']} "
        f"({_fmt_pct(coverage.get('turns_pct'))}); sessions_pct={_fmt_pct(coverage.get('sessions_pct'))}"
    )
    lines.append(f"Tokens: {_tokens_line(summary['tokens'])}")
    lines.append(f"Cost: {_cost_line(summary['cost'])}")
    latency = summary["latency_ms"]
    lines.append(
        f"Latency: records={latency['records_with_latency']} total_ms={_fmt_tokens(latency['total_ms'])} "
        f"median_ms={_fmt_tokens(latency['median_ms'])} p90_ms={_fmt_tokens(latency['p90_ms'])}"
    )
    outcomes = report.get("outcomes", {})
    if outcomes.get("present"):
        ratio = outcomes.get("cost_per_accepted_result", {})
        lines.append(
            f"Outcomes: accepted={outcomes.get('accepted_results')} "
            f"unique_defects={outcomes.get('unique_defects_total')} "
            f"verified_outcomes={outcomes.get('verified_outcomes')} "
            f"cost_per_accepted_result={_fmt_usd(ratio.get('value_usd'))} ({ratio.get('status')})"
        )
    else:
        lines.append("Outcomes: none (unknown)")
    lines.append("Tasks:")
    for task in report.get("tasks", []):
        role_parts = []
        for role, payload in task.get("roles", {}).items():
            if payload.get("records"):
                role_parts.append(
                    f"{role}:{payload['records']}rec/{_fmt_tokens(payload['tokens'].get('total_tokens'))}tok"
                )
        lines.append(
            f"  - {task['task_id']} [{task['origin']}] turns={task['coverage']['turns_total']} "
            f"tokens={_fmt_tokens(task['tokens'].get('total_tokens'))} "
            f"cost={_fmt_usd(task['cost'].get('total_usd'))} roles=[{', '.join(role_parts) or 'none'}]"
        )
    lines.extend(_text_distributions(report.get("distributions", {})))
    for warning in report.get("warnings", []):
        lines.append(f"Warning [{warning.get('code')}]: {warning.get('reason')}")
    overhead = report.get("overhead", {})
    if overhead:
        idle = overhead.get("idle", {})
        analysis = overhead.get("analysis", {})
        lines.append(
            f"Overhead: idle hooks={idle.get('hooks_registered')} services={idle.get('background_services')} "
            f"prompt_tokens={idle.get('prompt_tokens')} model_requests={idle.get('model_requests')} "
            f"network_calls={idle.get('network_calls')}; analysis wall_ms={analysis.get('wall_ms')} "
            f"peak_memory_bytes={analysis.get('peak_memory_bytes')} method={analysis.get('method')} "
            f"turns={analysis.get('turns')}"
        )
    return "\n".join(lines) + "\n"


def _metric_value_text(value: object) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _fmt_tokens(value)
    return str(value)


def render_text_compare(report: dict) -> str:
    lines: list[str] = []
    synthetic = report.get("data_origin") == "synthetic"
    header = "HOA Mirror — Before/After & Tradeoff Frontier"
    if synthetic:
        header += f" [{SYNTHETIC_BANNER}]"
    lines.append(header)
    lines.append(f"Origin: {report.get('data_origin')}")
    base = report["before_after"]["baseline"]
    lines.append(
        f"Baseline {base.get('name')}: tokens={_fmt_tokens(base.get('total_tokens'))} "
        f"cost={_fmt_usd(base.get('cost_total_usd'))} verified_outcomes={_metric_value_text(base.get('verified_outcomes'))} "
        f"accepted_results={_metric_value_text(base.get('accepted_results'))} coverage={_fmt_pct(base.get('coverage_pct'))}"
    )
    for comparison in report["before_after"]["candidates"]:
        lines.append(
            f"Candidate {comparison.get('name')}: tokens={_fmt_tokens(comparison.get('total_tokens'))} "
            f"cost={_fmt_usd(comparison.get('cost_total_usd'))} "
            f"verified_outcomes={_metric_value_text(comparison.get('verified_outcomes'))} "
            f"accepted_results={_metric_value_text(comparison.get('accepted_results'))} "
            f"coverage={_fmt_pct(comparison.get('coverage_pct'))}"
        )
        delta = comparison["delta"]
        ratio = delta.get("tokens_ratio")
        ratio_text = f"{ratio:.2f}x" if isinstance(ratio, (int, float)) else "unknown"
        lines.append(
            f"  Delta: tokens={_metric_value_text(delta.get('total_tokens'))} ({ratio_text}) "
            f"cost={_fmt_usd(delta.get('cost_total_usd'))} "
            f"verified_outcomes={_metric_value_text(delta.get('verified_outcomes'))} "
            f"accepted_results={_metric_value_text(delta.get('accepted_results'))} "
            f"unique_defects={_metric_value_text(delta.get('unique_defects_total'))}"
        )
        marginal = comparison["marginal"]
        tokens_metric = marginal["tokens_per_additional_verified_outcome"]
        spend_metric = marginal["spend_usd_per_additional_verified_outcome"]
        lines.append(
            f"  Marginal per additional verified outcome: tokens={_metric_value_text(tokens_metric.get('value'))} "
            f"({tokens_metric.get('status')}"
            + (
                f": {tokens_metric.get('reason')}"
                if tokens_metric.get("reason")
                else ""
            )
            + f"); spend={_fmt_usd(spend_metric.get('value_usd'))} ({spend_metric.get('status')}, "
            f"provenance={spend_metric.get('provenance')}"
            + (f": {spend_metric.get('reason')}" if spend_metric.get("reason") else "")
            + ")"
        )
        for warning in comparison.get("warnings", []):
            lines.append(f"  Warning [{warning.get('code')}]: {warning.get('reason')}")
        claims = comparison.get("claims", {})
        lines.append(
            f"  Claims: causal_claims_allowed={claims.get('causal_claims_allowed')} "
            f"savings_claim={'none' if claims.get('savings_claim') is None else claims.get('savings_claim', {}).get('text', 'present')} "
            f"({claims.get('reason')})"
        )

    cohorts = report["cohorts"]
    lines.extend(
        _text_distributions(
            cohorts["baseline"]["distributions"], label="Baseline distributions"
        )
    )
    for comparison, analysis in zip(
        report["before_after"]["candidates"], cohorts["candidates"]
    ):
        lines.extend(
            _text_distributions(
                analysis["distributions"],
                label=f"Candidate {comparison['name']} distributions",
            )
        )

    frontier = report.get("frontier", {})
    lines.append(
        f"Pareto Frontier: {', '.join(frontier.get('pareto_ids', [])) or 'none'}"
    )
    for point in frontier.get("points", []):
        lines.append(
            f"  - {point['id']}: tokens={_fmt_tokens(point.get('total_tokens'))} "
            f"cost={_fmt_usd(point.get('total_cost_usd'))} verified={_metric_value_text(point.get('verified_outcomes'))} "
            f"pareto={point.get('pareto_optimal')} rankable={point.get('rankable')} "
            f"dominated_by={','.join(point.get('dominated_by', [])) or 'none'}"
        )
    lines.append("Profiles:")
    for name, profile in report.get("profiles", {}).items():
        lines.append(
            f"  - {name}: selected={profile.get('selected')} status={profile.get('status')} "
            f"reason={profile.get('reason')}"
        )
    proposals = report.get("proposals", [])
    lines.append(f"Reflection Proposals: {len(proposals)}")
    for proposal in proposals:
        lines.append(
            f"  - [{proposal['data_origin']}] {proposal['title']} "
            f"(weakens_gate={proposal['weakens_gate']})"
        )
    overhead = report.get("overhead", {})
    if overhead:
        idle = overhead.get("idle", {})
        analysis = overhead.get("analysis", {})
        lines.append(
            f"Overhead: idle hooks={idle.get('hooks_registered')} services={idle.get('background_services')} "
            f"prompt_tokens={idle.get('prompt_tokens')} model_requests={idle.get('model_requests')} "
            f"network_calls={idle.get('network_calls')}; analysis wall_ms={analysis.get('wall_ms')} "
            f"peak_memory_bytes={analysis.get('peak_memory_bytes')} method={analysis.get('method')} "
            f"turns={analysis.get('turns')}"
        )
    return "\n".join(lines) + "\n"


def _value_cell(value: object) -> str:
    return _esc(_metric_value_text(value))


def _tokens_html(tokens: dict) -> str:
    rows = "".join(
        f"<tr><th>{_esc(key)}</th><td class='num'>{_esc(_fmt_tokens(tokens.get(key)))}</td></tr>"
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "reasoning_tokens",
            "total_tokens",
        )
    )
    return f"<table class='compact'><tbody>{rows}</tbody></table>"


def _cost_html(cost: dict) -> str:
    def row(label: str, part: dict, source_note: str = "") -> str:
        return (
            f"<tr><th>{_esc(label)}</th><td class='num'>{_esc(_fmt_usd(part.get('usd')))}</td>"
            f"<td class='num'>{_esc(part.get('records'))}</td><td>{_esc(source_note)}</td></tr>"
        )

    priced_source = ""
    if cost["priced"].get("source"):
        priced_source = (
            f"{cost['priced']['source']} (effective {cost['priced']['effective_date']})"
        )
    estimated_source = ""
    if cost["estimated"].get("source"):
        estimated_source = f"{cost['estimated']['source']} (effective {cost['estimated']['effective_date']})"
    unknown_reasons = ", ".join(
        f"{key} ×{value}" for key, value in cost["unknown"]["reasons"].items()
    )
    rows = (
        row("priced", cost["priced"], priced_source)
        + row("estimated", cost["estimated"], estimated_source)
        + "<tr><th>unknown</th><td class='num'>null</td><td class='num'>"
        + _esc(cost["unknown"]["records"])
        + "</td><td>"
        + _esc(unknown_reasons or "—")
        + "</td></tr>"
    )
    return (
        "<table class='compact'><thead><tr><th>provenance</th><th>usd</th><th>records</th><th>source</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        f"<p class='muted'>total={_esc(_fmt_usd(cost.get('total_usd')))} · "
        f"total_known={_esc(_fmt_usd(cost.get('total_known_usd')))} · "
        f"provenance={_esc(cost.get('provenance'))} · complete={_esc(cost.get('complete'))}</p>"
    )


def _dist_table(distributions: dict) -> str:
    rows = []
    for name, dist in distributions.items():
        fmt = _fmt_usd if name.endswith("_usd") else _fmt_tokens
        rows.append(
            "<tr>"
            f"<th>{_esc(name)}</th>"
            f"<td class='num'>{_esc(dist.get('n'))}</td>"
            f"<td class='num'>{_esc(fmt(dist.get('median')))}</td>"
            f"<td class='num'>{_esc(fmt(dist.get('iqr')))}</td>"
            f"<td class='num'>{_esc(fmt(dist.get('p90')))}</td>"
            f"<td class='num'>{_esc(fmt(dist.get('ci_low')))} – {_esc(fmt(dist.get('ci_high')))}</td>"
            f"<td>{_esc(dist.get('uncertainty_warning') or dist.get('ci_method') or '—')}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr><th>metric</th><th>n</th><th>median</th><th>IQR</th><th>p90</th>"
        "<th>bootstrap 95% CI</th><th>uncertainty</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _bar_rows(
    points: list[dict], *, field: str, label: str, money: bool = False
) -> str:
    values = [
        point.get(field)
        for point in points
        if isinstance(point.get(field), (int, float))
    ]
    maximum = max(values) if values else 0
    rows = []
    for point in points:
        value = point.get(field)
        if value is None:
            text = "unknown"
            width = 0.0
        else:
            text = _fmt_usd(value) if money else _fmt_tokens(value)
            width = 100.0 * float(value) / maximum if maximum > 0 else 0.0
        rows.append(
            "<div class='bar-row'>"
            f"<span class='bar-label'>{_esc(point.get('id'))}</span>"
            f"<span class='bar-track'><span class='bar-fill' style='width:{width:.2f}%'></span></span>"
            f"<span class='bar-value'>{_esc(text)}</span>"
            "</div>"
        )
    return f"<div class='chart'><h4>{_esc(label)}</h4>{''.join(rows)}</div>"


def render_html(report: dict) -> str:
    synthetic = report.get("data_origin") == "synthetic"
    origin = report.get("data_origin")
    title = (
        "HOA Mirror — Cost–Quality Comparison"
        if report.get("schema_version") == "hoa.mirror.compare.v1"
        else "HOA Mirror — Analysis"
    )
    badge_class = "badge synthetic" if synthetic else "badge measured"
    banner = (
        f"<div class='banner synthetic-banner' role='alert'>{_esc(SYNTHETIC_BANNER)}</div>"
        if synthetic
        else ""
    )
    sections: list[str] = []

    if report.get("schema_version") == "hoa.mirror.compare.v1":
        baseline_analysis = report["cohorts"]["baseline"]
        candidate_analyses = report["cohorts"]["candidates"]
        base_metrics = report["before_after"]["baseline"]
        comparisons = report["before_after"]["candidates"]
        meta = baseline_analysis.get("cohort", {})
        sections.append(
            "<section class='cards'>"
            f"<div class='card'><h3>Cohort</h3><p>{_esc(meta.get('name', 'baseline'))}</p></div>"
            f"<div class='card'><h3>Task scope</h3><p>{_esc(meta.get('task_scope', 'unknown'))}</p></div>"
            f"<div class='card'><h3>Baseline</h3><p>{_esc(meta.get('baseline', 'unknown'))}</p></div>"
            f"<div class='card'><h3>Model profile</h3><p>{_esc(meta.get('model_profile', 'unknown'))}</p></div>"
            f"<div class='card'><h3>Quality bar</h3><p>{_esc(meta.get('quality_bar', 'unknown'))}</p></div>"
            "</section>"
        )
        comparison_rows = [
            ("tokens", "total_tokens"),
            ("cost", "cost_total_usd"),
            ("coverage %", "coverage_pct"),
            ("accepted results", "accepted_results"),
            ("unique defects", "unique_defects_total"),
            ("verified outcomes", "verified_outcomes"),
            ("regressions", "regressions"),
            ("first-pass rate", "first_pass_rate"),
            ("rework count", "rework_count"),
            ("human interventions", "human_interventions"),
        ]
        headers = "<th>Metric</th><th>Baseline</th>" + "".join(
            f"<th>Candidate: {_esc(comp.get('name'))}</th>" for comp in comparisons
        )
        body = []
        for label, key in comparison_rows:
            cells = [f"<th>{_esc(label)}</th>"]
            formatter = _fmt_usd if key == "cost_total_usd" else _metric_value_text
            if key == "coverage_pct":
                formatter = _fmt_pct
            cells.append(
                f"<td class='num'>{_esc(formatter(base_metrics.get(key)))}</td>"
            )
            for comp in comparisons:
                cells.append(f"<td class='num'>{_esc(formatter(comp.get(key)))}</td>")
            body.append("<tr>" + "".join(cells) + "</tr>")
        sections.append(
            "<section><h2>Before / After</h2>"
            f"<table><thead><tr>{headers}</tr></thead><tbody>{''.join(body)}</tbody></table>"
            "</section>"
        )
        marginal_cards = []
        warning_blocks = []
        for comp in comparisons:
            marginal = comp["marginal"]
            tokens_metric = marginal["tokens_per_additional_verified_outcome"]
            spend_metric = marginal["spend_usd_per_additional_verified_outcome"]
            delta = comp["delta"]
            ratio = delta.get("tokens_ratio")
            marginal_cards.append(
                "<div class='card metric-card'>"
                f"<h3>{_esc(comp.get('name'))}</h3>"
                f"<p class='big'>{_esc(_metric_value_text(tokens_metric.get('value')))} tokens / additional verified outcome</p>"
                f"<p>{_esc(tokens_metric.get('status'))}"
                + (
                    f" — {_esc(tokens_metric.get('reason'))}"
                    if tokens_metric.get("reason")
                    else ""
                )
                + "</p>"
                f"<p class='big'>{_esc(_fmt_usd(spend_metric.get('value_usd')))} spend / additional verified outcome</p>"
                f"<p>{_esc(spend_metric.get('status'))} · provenance={_esc(spend_metric.get('provenance'))}"
                + (
                    f" — {_esc(spend_metric.get('reason'))}"
                    if spend_metric.get("reason")
                    else ""
                )
                + "</p>"
                f"<p class='muted'>tokens {_esc(_metric_value_text(delta.get('total_tokens')))} · ratio "
                f"{_esc(f'{ratio:.2f}x' if isinstance(ratio, (int, float)) else 'unknown')} · verified delta "
                f"{_esc(_metric_value_text(delta.get('verified_outcomes')))} · claims: causal="
                f"{_esc(comp.get('claims', {}).get('causal_claims_allowed'))}, savings="
                f"{_esc('none' if comp.get('claims', {}).get('savings_claim') is None else comp['claims']['savings_claim'].get('text'))}</p>"
                "</div>"
            )
            for warning in comp.get("warnings", []):
                warning_blocks.append(
                    f"<div class='callout warning'><strong>{_esc(warning.get('code'))}:</strong> "
                    f"{_esc(warning.get('reason'))}</div>"
                )
        sections.append(
            "<section><h2>Marginal Outcomes</h2><div class='cards'>"
            + "".join(marginal_cards)
            + "</div>"
            + "".join(warning_blocks)
            + "</section>"
        )
        sections.append(
            "<section><h2>Distributions</h2>"
            "<h3>Baseline</h3>"
            + _dist_table(baseline_analysis.get("distributions", {}))
            + "".join(
                f"<h3>{_esc(_cohort_label(analysis, index))}</h3>"
                + _dist_table(analysis.get("distributions", {}))
                for index, analysis in enumerate(candidate_analyses, start=1)
            )
            + "</section>"
        )
        frontier = report.get("frontier", {})
        points = frontier.get("points", [])
        point_rows = "".join(
            "<tr>"
            f"<th>{_esc(point['id'])}</th>"
            f"<td class='num'>{_esc(_fmt_tokens(point.get('total_tokens')))}</td>"
            f"<td class='num'>{_esc(_fmt_usd(point.get('total_cost_usd')))}</td>"
            f"<td class='num'>{_esc(_metric_value_text(point.get('verified_outcomes')))}</td>"
            f"<td>{_esc(point.get('pareto_optimal'))}</td>"
            f"<td>{_esc(point.get('rankable'))}</td>"
            f"<td>{_esc(', '.join(point.get('dominated_by') or []) or '—')}</td>"
            "</tr>"
            for point in points
        )
        chart = _bar_rows(
            points, field="total_tokens", label="Total tokens by configuration"
        ) + _bar_rows(
            points,
            field="verified_outcomes",
            label="Verified outcomes by configuration",
        )
        sections.append(
            "<section><h2>Pareto Frontier</h2>"
            f"<p class='muted'>Pareto optimal: {_esc(', '.join(frontier.get('pareto_ids', [])) or 'none')}</p>"
            "<div class='split'><div>"
            "<table><thead><tr><th>configuration</th><th>tokens</th><th>cost</th><th>verified outcomes</th>"
            "<th>pareto optimal</th><th>rankable</th><th>dominated by</th></tr></thead>"
            f"<tbody>{point_rows}</tbody></table></div>"
            f"<div class='charts'>{chart}</div></div></section>"
        )
        profile_cards = []
        for name, profile in report.get("profiles", {}).items():
            criteria = json.dumps(profile.get("criteria", {}), sort_keys=True)
            profile_cards.append(
                "<div class='card'>"
                f"<h3>{_esc(name)}</h3>"
                f"<p class='big'>selected: {_esc(profile.get('selected'))}</p>"
                f"<p>status={_esc(profile.get('status'))} · {_esc(profile.get('reason'))}</p>"
                f"<p class='muted'>criteria: <code>{_esc(criteria)}</code></p>"
                "</div>"
            )
        sections.append(
            "<section><h2>Preference & Budget Profiles</h2><div class='cards'>"
            + "".join(profile_cards)
            + "</div></section>"
        )
        proposal_blocks = []
        for proposal in report.get("proposals", []):
            proposal_blocks.append(
                "<article class='proposal'>"
                f"<h3>{_esc(proposal['title'])}</h3>"
                f"<p class='muted'>id={_esc(proposal['proposal_id'])} · origin={_esc(proposal['data_origin'])} · "
                f"weakens_gate={_esc(proposal['weakens_gate'])} · target_section={_esc(proposal['target_section'])}</p>"
                f"<p>{_esc(proposal['rationale'])}</p>"
                f"<pre>{_esc(proposal['proposed_markdown'])}</pre>"
                f"<p class='muted'>positive: {_esc('; '.join(x['prompt'] for x in proposal['positive_examples']))}</p>"
                f"<p class='muted'>hard negatives: {_esc('; '.join(x['prompt'] for x in proposal['hard_negatives']))}</p>"
                "</article>"
            )
        sections.append(
            "<section><h2>Reflection Proposals (hoa.proposal.v1)</h2>"
            + (
                "".join(proposal_blocks)
                if proposal_blocks
                else "<p class='muted'>No proposals emitted.</p>"
            )
            + "</section>"
        )
        overhead = report.get("overhead", {})
        if overhead:
            sections.append(_overhead_html(overhead))
        sections.append(
            "<section><h2>Limitations</h2><ul>"
            + "".join(
                f"<li>{_esc(item)}</li>" for item in report.get("limitations", [])
            )
            + "</ul></section>"
        )
    else:
        summary = report["summary"]
        cohort = report.get("cohort", {})
        sections.append(
            "<section class='cards'>"
            f"<div class='card'><h3>Origin</h3><p>{_esc(origin)}</p></div>"
            f"<div class='card'><h3>Cohort</h3><p>{_esc(cohort.get('name', 'cohort'))}</p></div>"
            f"<div class='card'><h3>Tasks</h3><p>{_esc(summary.get('tasks'))}</p></div>"
            f"<div class='card'><h3>Coverage</h3><p>{_esc(_fmt_pct(summary['coverage'].get('turns_pct')))}</p></div>"
            "</section>"
        )
        sections.append(
            "<section><h2>Tokens & Cost</h2><div class='split'>"
            f"<div><h3>Tokens</h3>{_tokens_html(summary['tokens'])}</div>"
            f"<div><h3>Cost provenance</h3>{_cost_html(summary['cost'])}</div></div></section>"
        )
        task_rows = "".join(
            "<tr>"
            f"<th>{_esc(task['task_id'])}</th><td>{_esc(task['origin'])}</td>"
            f"<td class='num'>{_esc(_fmt_tokens(task['tokens'].get('total_tokens')))}</td>"
            f"<td class='num'>{_esc(_fmt_usd(task['cost'].get('total_usd')))}</td>"
            f"<td class='num'>{_esc(task['coverage']['turns_with_usage'])}/{_esc(task['coverage']['turns_total'])}</td>"
            "</tr>"
            for task in report.get("tasks", [])
        )
        sections.append(
            "<section><h2>Tasks</h2><table><thead><tr><th>task</th><th>origin</th><th>tokens</th>"
            f"<th>cost</th><th>usage turns</th></tr></thead><tbody>{task_rows}</tbody></table></section>"
        )
        sections.append(
            "<section><h2>Distributions</h2>"
            + _dist_table(report.get("distributions", {}))
            + "</section>"
        )
        overhead = report.get("overhead", {})
        if overhead:
            sections.append(_overhead_html(overhead))
        sections.append(
            "<section><h2>Limitations</h2><ul>"
            + "".join(
                f"<li>{_esc(item)}</li>" for item in report.get("limitations", [])
            )
            + "</ul></section>"
        )

    css = """
    :root { --bg:#f6f8fb; --ink:#172033; --muted:#5b677d; --card:#ffffff; --line:#dbe2ee;
            --accent:#2563eb; --warn:#b45309; --bad:#b91c1c; --good:#047857; }
    * { box-sizing: border-box; }
    body { margin:0; padding:24px; background:var(--bg); color:var(--ink);
           font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
           line-height:1.45; }
    main { max-width: 1180px; margin: 0 auto; }
    header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; margin-bottom:18px; }
    h1 { font-size: 1.55rem; margin:0; }
    h2 { font-size: 1.2rem; margin: 26px 0 12px; border-bottom:1px solid var(--line); padding-bottom:6px; }
    h3 { font-size: 1rem; margin: 0 0 8px; }
    h4 { font-size: .9rem; margin: 0 0 8px; color: var(--muted); }
    .badge { display:inline-block; padding:4px 10px; border-radius:999px; font-weight:700; font-size:.8rem; color:#fff; }
    .badge.synthetic { background:#b45309; }
    .badge.measured { background:#047857; }
    .banner { padding:12px 16px; border-radius:10px; margin-bottom:16px; font-weight:700; }
    .synthetic-banner { background:#fff3e0; color:#8a3b00; border:1px solid #f0b26b; }
    section { margin-bottom: 12px; }
    .cards { display:grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap:12px; }
    .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px; box-shadow:0 1px 2px rgba(16,24,40,.04); }
    .metric-card .big { font-size:1.05rem; font-weight:700; margin:.35rem 0; }
    .muted { color:var(--muted); font-size:.9rem; }
    table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:10px; overflow:hidden; }
    th, td { text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); vertical-align:top; font-size:.9rem; }
    thead th { background:#eef3fb; font-weight:700; }
    tr:last-child td, tr:last-child th { border-bottom:none; }
    td.num, th.num { text-align:right; font-variant-numeric: tabular-nums; }
    table.compact th, table.compact td { padding:5px 8px; }
    .split { display:grid; grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr); gap:14px; align-items:start; }
    .charts { display:grid; gap:12px; }
    .chart { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px; }
    .bar-row { display:grid; grid-template-columns: 120px 1fr 90px; gap:8px; align-items:center; margin:5px 0; font-size:.86rem; }
    .bar-label { overflow-wrap:anywhere; }
    .bar-track { background:#e8eef8; border-radius:999px; height:12px; overflow:hidden; }
    .bar-fill { display:block; height:100%; background:var(--accent); border-radius:999px; }
    .bar-value { text-align:right; font-variant-numeric: tabular-nums; }
    .callout { padding:10px 12px; border-radius:10px; margin-top:10px; border:1px solid var(--line); background:var(--card); }
    .callout.warning { border-color:#f0b26b; background:#fff8ed; color:#7c3a03; }
    .proposal { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px; margin-top:10px; }
    pre { white-space:pre-wrap; background:#f1f5fb; padding:10px; border-radius:8px; overflow-wrap:anywhere; }
    code { overflow-wrap:anywhere; }
    ul { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 28px; }
    @media (max-width: 760px) { .split { grid-template-columns: 1fr; } body { padding:12px; } }
    @media print { body { background:#fff; padding:0; } .card, table, .chart, .proposal { box-shadow:none; } }
    """
    return (
        "<!DOCTYPE html>\n<html lang='en'>\n<head>\n<meta charset='utf-8'>\n"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>\n"
        f"<title>{_esc(title)}</title>\n<style>{css}</style>\n</head>\n<body>\n<main>\n"
        "<header><div>"
        f"<h1>{_esc(title)}</h1>"
        f"<p class='muted'>Origin: <strong>{_esc(origin)}</strong> · generated by <code>hoa mirror</code> (passive local read-only analysis)</p>"
        f"</div><span class='{badge_class}'>{_esc(str(origin).upper())}</span></header>"
        f"{banner}" + "".join(sections) + "\n</main>\n</body>\n</html>\n"
    )


def _cohort_label(analysis: dict, index: int) -> str:
    meta = analysis.get("cohort") if isinstance(analysis.get("cohort"), dict) else {}
    return str(meta.get("name") or f"candidate-{index}")


def _overhead_html(overhead: dict) -> str:
    idle = overhead.get("idle", {})
    analysis = overhead.get("analysis", {})
    return (
        "<section><h2>Overhead</h2><div class='cards'>"
        "<div class='card'><h3>Idle overhead (unused = zero)</h3>"
        f"<p>hooks={_esc(idle.get('hooks_registered'))} · services={_esc(idle.get('background_services'))} · "
        f"prompt_tokens={_esc(idle.get('prompt_tokens'))} · model_requests={_esc(idle.get('model_requests'))} · "
        f"network_calls={_esc(idle.get('network_calls'))}</p>"
        f"<p class='muted'>{_esc(idle.get('note'))}</p></div>"
        "<div class='card'><h3>Analysis overhead (measured)</h3>"
        f"<p>wall_ms={_esc(analysis.get('wall_ms'))} · peak_memory_bytes={_esc(analysis.get('peak_memory_bytes'))} · "
        f"method={_esc(analysis.get('method'))} · turns={_esc(analysis.get('turns'))}</p></div>"
        "</div></section>"
    )


def write_html_bundle(report: dict, bundle: BundlePaths) -> dict:
    html_text = render_html(report)
    data_text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    bundle.html_path.parent.mkdir(parents=True, exist_ok=True)
    if bundle.data_path.parent != bundle.html_path.parent:
        bundle.data_path.parent.mkdir(parents=True, exist_ok=True)
    bundle.html_path.write_text(html_text, encoding="utf-8", newline="\n")
    bundle.data_path.write_text(data_text, encoding="utf-8", newline="\n")
    return {
        "bundle": bundle.name,
        "bundle_dir": str(bundle.directory),
        "html_path": str(bundle.html_path),
        "data_path": str(bundle.data_path),
    }
