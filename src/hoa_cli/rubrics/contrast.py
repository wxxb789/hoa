"""Focal-vs-control relative-risk contrast over two scored JSONL cohorts."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping

from ..decisions.rubric import extract_row_answers, is_admitted_positive

DEFAULT_MIN_SUPPORT = 3
DEFAULT_AMPLIFIED_RR = 1.5
DEFAULT_CONTROL_HIGHER_RR = 2.0 / 3.0
DEFAULT_POSITIVE_THRESHOLD = 0.5
_Z_95 = 1.959963984540054
_SPAN_SUFFIX_RE = re.compile(r"@L\d+-\d+\Z")


def _answer_choice(answer: Mapping[str, object]) -> str | None:
    val = answer.get("value") if "value" in answer else answer.get("choice")
    return val if isinstance(val, str) and val else None


def _answer_numeric(answer: Mapping[str, object]) -> float | None:
    def _finite(raw: object) -> float | None:
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            val = float(raw)
            return val if math.isfinite(val) else None
        return None

    kind = answer.get("type")
    if kind == "predicate" or "probability" in answer:
        if (num := _finite(answer.get("probability"))) is not None:
            return num
        val = answer.get("value")
        if isinstance(val, bool):
            return 1.0 if val else 0.0
        return None
    if kind == "score" or "score" in answer:
        raw = answer.get("value") if "value" in answer else answer.get("score")
        return _finite(raw)
    val = answer.get("value")
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    return _finite(val)


def _infer_category_field(
    focal_answers: list[dict],
    control_answers: list[dict],
    stage_cfg: Mapping[str, object] | None,
) -> str:
    if stage_cfg is not None:
        mech = stage_cfg.get("mech_question")
        if isinstance(mech, str) and mech:
            return mech
        questions = stage_cfg.get("questions")
        if isinstance(questions, list):
            for q in questions:
                if (
                    isinstance(q, Mapping)
                    and q.get("type") == "choice"
                    and isinstance(q.get("name"), str)
                ):
                    return q["name"]
    for sample in (*focal_answers, *control_answers):
        for name, ans in sample.items():
            if isinstance(ans, Mapping) and (
                ans.get("type") == "choice" or "choice" in ans
            ):
                return name
    raise ValueError(
        "could not auto-detect a choice category question; supply --field explicitly"
    )


def _infer_positive_field(
    focal_answers: list[dict],
    control_answers: list[dict],
    stage_cfg: Mapping[str, object] | None,
) -> str | None:
    if stage_cfg is not None:
        return None  # stage_cfg uses full multi-head is_admitted_positive
    for preferred in ("anomaly_probe", "action_required"):
        for sample in (*focal_answers, *control_answers):
            if preferred in sample:
                return preferred
    for sample in (*focal_answers, *control_answers):
        for name, ans in sample.items():
            if isinstance(ans, Mapping) and (
                ans.get("type") == "predicate" or "probability" in ans
            ):
                return name
    for sample in (*focal_answers, *control_answers):
        for name, ans in sample.items():
            if isinstance(ans, Mapping) and (
                ans.get("type") == "score" or "score" in ans
            ):
                return name
    return None


def _row_is_positive(
    row: Mapping[str, object],
    answers: Mapping[str, dict],
    *,
    positive_field: str | None,
    threshold: float,
    stage_cfg: Mapping[str, object] | None,
    routine_labels: set[str],
    category_value: str,
) -> bool:
    if category_value in routine_labels:
        return False
    if positive_field is None and stage_cfg is not None:
        effective_stage = dict(stage_cfg)
        if routine_labels:
            effective_stage["routine_labels"] = sorted(routine_labels)
        return is_admitted_positive(answers, effective_stage)
    if positive_field is None:
        return True
    if positive_field in answers:
        ans = answers[positive_field]
        if isinstance(ans, Mapping):
            num = _answer_numeric(ans)
            if num is None:
                raise ValueError(
                    f"positive field {positive_field!r} in row {row.get('id')!r} has no numeric/boolean value"
                )
            return num >= threshold
    if positive_field in row:
        raw = row[positive_field]
        if isinstance(raw, bool):
            return (1.0 if raw else 0.0) >= threshold
        if isinstance(raw, (int, float)):
            num = float(raw)
            if math.isfinite(num):
                return num >= threshold
            raise ValueError(
                f"positive field {positive_field!r} in row {row.get('id')!r} must be finite"
            )
        raise ValueError(
            f"positive field {positive_field!r} in row {row.get('id')!r} is not numeric/boolean"
        )
    raise ValueError(
        f"positive field {positive_field!r} not found in row {row.get('id')!r}"
    )


def _extract_manifest_counts(
    manifest: Mapping[str, object] | None, label: str
) -> tuple[int | None, int | None]:
    if manifest is None:
        return None, None
    if not isinstance(manifest, Mapping):
        raise ValueError(f"{label} manifest must be a JSON object")
    sessions: int | None = None
    turns: int | None = None
    for key in ("sessions", "session_count", "skeleton_count"):
        if key in manifest:
            val = manifest[key]
            if isinstance(val, int) and not isinstance(val, bool):
                if val <= 0:
                    raise ValueError(
                        f"{label} manifest {key!r} must be a positive integer, got {val}"
                    )
                sessions = val
                break
    for key in ("turns", "turn_count", "assistant_turns", "user_turns", "total_turns"):
        if key in manifest:
            val = manifest[key]
            if isinstance(val, int) and not isinstance(val, bool):
                if val <= 0:
                    raise ValueError(
                        f"{label} manifest {key!r} must be a positive integer, got {val}"
                    )
                turns = val
                break
    if sessions is None:
        coverage = manifest.get("coverage")
        if isinstance(coverage, Mapping):
            included = 0
            saw_bucket = False
            for entries in coverage.values():
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, Mapping):
                        continue
                    val = entry.get("included_threads")
                    if isinstance(val, int) and not isinstance(val, bool):
                        included += val
                        saw_bucket = True
            if saw_bucket:
                if included <= 0:
                    raise ValueError(
                        f"{label} manifest coverage reports 0 included threads"
                    )
                sessions = included
    return sessions, turns


def _extract_manifest_omp_eval(
    manifest: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if not isinstance(manifest, Mapping):
        return None
    raw = manifest.get("omp_eval_telemetry")
    if not isinstance(raw, Mapping):
        return None
    sessions = raw.get("omp_sessions")
    if isinstance(sessions, bool) or not isinstance(sessions, int) or sessions <= 0:
        return None
    return dict(raw)


def _unique_session_count(rows: list[dict]) -> int:
    sessions: set[tuple[str, str]] = set()
    for idx, row in enumerate(rows, start=1):
        sid = row.get("session_id")
        if isinstance(sid, str) and sid:
            sessions.add(("session", sid))
            continue
        rid = row.get("id")
        if isinstance(rid, str) and rid:
            # Strip only a complete history span suffix "<session_id>@L<start>-<end>"
            base = _SPAN_SUFFIX_RE.sub("", rid)
            sessions.add(("id", base))
            continue
        sessions.add(("row", str(idx)))
    return len(sessions)


def _resolve_denominators(
    rows: list[dict],
    *,
    explicit_sessions: int | None,
    explicit_turns: int | None,
    manifest: Mapping[str, object] | None,
    label: str,
) -> dict:
    if explicit_sessions is not None and explicit_sessions <= 0:
        raise ValueError(f"--{label}-sessions must be a positive integer")
    if explicit_turns is not None and explicit_turns <= 0:
        raise ValueError(f"--{label}-turns must be a positive integer")
    m_sessions, m_turns = _extract_manifest_counts(manifest, label)

    if explicit_sessions is not None:
        sessions = explicit_sessions
        sessions_basis = "explicit"
    elif m_sessions is not None:
        sessions = m_sessions
        sessions_basis = "manifest"
    else:
        sessions = _unique_session_count(rows)
        sessions_basis = "unique_session_id"

    if explicit_turns is not None:
        turns: int | None = explicit_turns
        turns_basis: str | None = "explicit"
    elif m_turns is not None:
        turns = m_turns
        turns_basis = "manifest"
    else:
        turns = None
        turns_basis = None

    if sessions <= 0:
        raise ValueError(f"{label} cohort has zero sessions; cannot normalize rates")

    return {
        "sessions": sessions,
        "sessions_basis": sessions_basis,
        "turns": turns,
        "turns_basis": turns_basis,
        "scored_rows": len(rows),
    }


def _rr_and_ci(
    focal_count: int,
    focal_denom: int,
    control_count: int,
    control_denom: int,
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    """Compute Poisson incidence rate ratio (IRR) and approximate Wald 95% log-RR CI.

    Returns ``(raw_rr, rounded_rr, continuity_corrected_rr, ci95_low, ci95_high)``.
    For event counts per unit exposure (sessions or turns):
      SE(ln IRR) = sqrt(1 / focal_count + 1 / control_count).
    Note: when multiple positive spans occur in one session, the nominal Poisson CI
    is approximate (unclustered) and intended for triage ranking.
    When control_count == 0 and focal_count > 0:
      raw_rr = None, continuity_corrected_rr = ((focal + 0.5) / focal_denom) / (0.5 / control_denom),
      ci95_low = continuity-corrected lower bound, ci95_high = None.
    When focal_count == 0 and control_count > 0:
      raw_rr = 0.0, continuity_corrected_rr = (0.5 / focal_denom) / ((control + 0.5) / control_denom),
      ci95_low = 0.0, ci95_high = continuity-corrected upper bound.
    """
    if focal_count == 0 and control_count == 0:
        return None, None, None, None, None
    if control_count == 0:
        cc_rr = ((focal_count + 0.5) / focal_denom) / (0.5 / control_denom)
        se_cc = math.sqrt(1.0 / (focal_count + 0.5) + 1.0 / 0.5)
        low_cc = math.exp(math.log(cc_rr) - _Z_95 * se_cc)
        return None, None, round(cc_rr, 4), round(low_cc, 4), None
    if focal_count == 0:
        cc_rr = (0.5 / focal_denom) / ((control_count + 0.5) / control_denom)
        se_cc = math.sqrt(1.0 / 0.5 + 1.0 / (control_count + 0.5))
        high_cc = math.exp(math.log(cc_rr) + _Z_95 * se_cc)
        return 0.0, 0.0, round(cc_rr, 4), 0.0, round(high_cc, 4)
    rr = (focal_count * control_denom) / (control_count * focal_denom)
    se = math.sqrt(1.0 / focal_count + 1.0 / control_count)
    log_rr = math.log(rr)
    return (
        rr,
        round(rr, 4),
        None,
        round(math.exp(log_rr - _Z_95 * se), 4),
        round(math.exp(log_rr + _Z_95 * se), 4),
    )


def _classify_enrichment(
    focal_count: int,
    control_count: int,
    rr: float | None,
    *,
    min_support: int,
    amplified_rr: float,
    control_higher_rr: float,
) -> str:
    if focal_count + control_count < min_support:
        return "low_support"
    if control_count == 0:
        return "focal_only" if focal_count >= min_support else "low_support"
    if focal_count == 0:
        return "control_higher"
    assert rr is not None
    if rr >= amplified_rr:
        return "focal_amplified"
    if rr <= control_higher_rr:
        return "control_higher"
    return "parity_or_shared"


def compute_contrast(
    focal_rows: list[dict],
    control_rows: list[dict],
    *,
    field: str | None = None,
    positive_field: str | None = None,
    threshold: float = DEFAULT_POSITIVE_THRESHOLD,
    stage_cfg: Mapping[str, object] | None = None,
    routine_labels: Iterable[str] = (),
    focal_label: str = "focal",
    control_label: str = "control",
    focal_sessions: int | None = None,
    focal_turns: int | None = None,
    control_sessions: int | None = None,
    control_turns: int | None = None,
    focal_manifest: Mapping[str, object] | None = None,
    control_manifest: Mapping[str, object] | None = None,
    min_support: int = DEFAULT_MIN_SUPPORT,
    amplified_rr: float = DEFAULT_AMPLIFIED_RR,
    control_higher_rr: float = DEFAULT_CONTROL_HIGHER_RR,
) -> dict:
    """Compare positive category rates between focal and control scored cohorts."""
    if not math.isfinite(threshold):
        raise ValueError("threshold must be finite")
    if min_support < 1:
        raise ValueError("min_support must be >= 1")
    if not math.isfinite(amplified_rr) or amplified_rr <= 1.0:
        raise ValueError("amplified_rr must be > 1.0")
    if not math.isfinite(control_higher_rr) or not 0 < control_higher_rr < 1.0:
        raise ValueError("control_higher_rr must be in (0, 1)")

    def parse_cohort(rows: list[dict]) -> tuple[list[tuple[dict, dict]], int, int]:
        valid: list[tuple[dict, dict]] = []
        refusals = failed = 0
        for row in rows:
            answers, err = extract_row_answers(row)
            if err is not None:
                if err == "model_refusal":
                    refusals += 1
                else:
                    failed += 1
                continue
            assert answers is not None
            valid.append((row, answers))
        return valid, refusals, failed

    focal_valid, focal_refusals, focal_failed = parse_cohort(focal_rows)
    control_valid, control_refusals, control_failed = parse_cohort(control_rows)

    if focal_rows and not focal_valid:
        raise ValueError(
            "focal cohort has no valid scored rows (all failed or refused)"
        )
    if control_rows and not control_valid:
        raise ValueError(
            "control cohort has no valid scored rows (all failed or refused)"
        )

    focal_denom = _resolve_denominators(
        focal_rows,
        explicit_sessions=focal_sessions,
        explicit_turns=focal_turns,
        manifest=focal_manifest,
        label="focal",
    )
    control_denom = _resolve_denominators(
        control_rows,
        explicit_sessions=control_sessions,
        explicit_turns=control_turns,
        manifest=control_manifest,
        label="control",
    )

    category_field = field or _infer_category_field(
        [ans for _, ans in focal_valid],
        [ans for _, ans in control_valid],
        stage_cfg,
    )
    eff_positive_field = positive_field
    if eff_positive_field is None and stage_cfg is None:
        eff_positive_field = _infer_positive_field(
            [ans for _, ans in focal_valid],
            [ans for _, ans in control_valid],
            stage_cfg,
        )

    routine = set(routine_labels)
    if stage_cfg is not None:
        raw_routine = stage_cfg.get("routine_labels")
        if isinstance(raw_routine, list):
            routine |= {str(label) for label in raw_routine}

    def count_positives(
        valid_rows: list[tuple[dict, dict]], side: str
    ) -> tuple[Counter[str], int]:
        counts: Counter[str] = Counter()
        pos_total = 0
        for row, answers in valid_rows:
            ans = answers.get(category_field)
            if not isinstance(ans, Mapping):
                raise ValueError(
                    f"{side} row {row.get('id')!r} missing category field {category_field!r}"
                )
            bucket = _answer_choice(ans)
            if bucket is None:
                raise ValueError(
                    f"{side} row {row.get('id')!r} category field {category_field!r} has no choice label"
                )
            if _row_is_positive(
                row,
                answers,
                positive_field=eff_positive_field,
                threshold=threshold,
                stage_cfg=stage_cfg,
                routine_labels=routine,
                category_value=bucket,
            ):
                counts[bucket] += 1
                pos_total += 1
        return counts, pos_total

    focal_counts, focal_pos_total = count_positives(focal_valid, "focal")
    control_counts, control_pos_total = count_positives(control_valid, "control")

    has_turns = focal_denom["turns"] is not None and control_denom["turns"] is not None
    all_buckets = sorted(set(focal_counts) | set(control_counts))

    class_order = {
        "focal_only": 0,
        "focal_amplified": 1,
        "parity_or_shared": 2,
        "control_higher": 3,
        "low_support": 4,
    }
    buckets: list[dict] = []
    for bucket in all_buckets:
        fc = focal_counts.get(bucket, 0)
        cc = control_counts.get(bucket, 0)
        f_per_100 = round(100.0 * fc / focal_denom["sessions"], 4)
        c_per_100 = round(100.0 * cc / control_denom["sessions"], 4)
        raw_rr_s, rr_s, cc_rr_s, ci_low_s, ci_high_s = _rr_and_ci(
            fc, focal_denom["sessions"], cc, control_denom["sessions"]
        )
        enrichment = _classify_enrichment(
            fc,
            cc,
            raw_rr_s,
            min_support=min_support,
            amplified_rr=amplified_rr,
            control_higher_rr=control_higher_rr,
        )
        entry: dict[str, object] = {
            "category": bucket,
            "focal_count": fc,
            "control_count": cc,
            "focal_per_100_sessions": f_per_100,
            "control_per_100_sessions": c_per_100,
            "relative_risk_sessions": rr_s,
            "focal_only": fc > 0 and cc == 0,
            "enrichment_class": enrichment,
        }
        if cc_rr_s is not None:
            entry["continuity_corrected_rr_sessions"] = cc_rr_s
        if ci_low_s is not None:
            entry["rr_sessions_ci95_low"] = ci_low_s
        if ci_high_s is not None:
            entry["rr_sessions_ci95_high"] = ci_high_s
        if has_turns:
            assert (
                focal_denom["turns"] is not None and control_denom["turns"] is not None
            )
            f_per_1k = round(1000.0 * fc / focal_denom["turns"], 4)
            c_per_1k = round(1000.0 * cc / control_denom["turns"], 4)
            _, rr_t, cc_rr_t, ci_low_t, ci_high_t = _rr_and_ci(
                fc, focal_denom["turns"], cc, control_denom["turns"]
            )
            entry["focal_per_1k_turns"] = f_per_1k
            entry["control_per_1k_turns"] = c_per_1k
            entry["relative_risk_turns"] = rr_t
            if cc_rr_t is not None:
                entry["continuity_corrected_rr_turns"] = cc_rr_t
            if ci_low_t is not None:
                entry["rr_turns_ci95_low"] = ci_low_t
            if ci_high_t is not None:
                entry["rr_turns_ci95_high"] = ci_high_t
        buckets.append(entry)

    buckets.sort(
        key=lambda b: (
            class_order[str(b["enrichment_class"])],
            -(
                float(b["relative_risk_sessions"])
                if b["relative_risk_sessions"] is not None
                else float(b.get("continuity_corrected_rr_sessions") or 0.0)
            ),
            -int(b["focal_count"]),
            str(b["category"]),
        )
    )

    summary_counts = Counter(str(b["enrichment_class"]) for b in buckets)
    focal_omp_eval = _extract_manifest_omp_eval(focal_manifest)
    control_omp_eval = _extract_manifest_omp_eval(control_manifest)
    omp_eval_section = (
        {
            "omp_eval_telemetry": {
                **({"focal": focal_omp_eval} if focal_omp_eval is not None else {}),
                **(
                    {"control": control_omp_eval}
                    if control_omp_eval is not None
                    else {}
                ),
            }
        }
        if (focal_omp_eval is not None or control_omp_eval is not None)
        else {}
    )
    return {
        "labels": {"focal": focal_label, "control": control_label},
        "policy": {
            "category_field": category_field,
            "positive_mode": "stage_admission"
            if (positive_field is None and stage_cfg is not None)
            else (
                "field_threshold"
                if eff_positive_field is not None
                else "non_routine_all"
            ),
            **(
                {"stage_mech_question": stage_cfg["mech_question"]}
                if positive_field is None
                and stage_cfg is not None
                and stage_cfg.get("mech_question") != category_field
                else {}
            ),
            "positive_field": eff_positive_field,
            "threshold": threshold if eff_positive_field is not None else None,
            "routine_labels": sorted(routine),
            "min_support": min_support,
            "amplified_rr": amplified_rr,
            "control_higher_rr": control_higher_rr,
        },
        "denominators": {
            "focal": focal_denom,
            "control": control_denom,
            "turns_available": has_turns,
        },
        "coverage": {
            "focal_total": len(focal_rows),
            "focal_valid": len(focal_valid),
            "focal_positive": focal_pos_total,
            "focal_refusals": focal_refusals,
            "focal_failed": focal_failed,
            "control_total": len(control_rows),
            "control_valid": len(control_valid),
            "control_positive": control_pos_total,
            "control_refusals": control_refusals,
            "control_failed": control_failed,
        },
        "enrichment_summary": {
            key: summary_counts.get(key, 0)
            for key in (
                "focal_only",
                "focal_amplified",
                "parity_or_shared",
                "control_higher",
                "low_support",
            )
        },
        **omp_eval_section,
        "buckets": buckets,
    }


def _md_escape(text: object) -> str:
    cleaned = str(text).replace("\r", " ").replace("\n", " ")
    return cleaned.replace("|", "\\|").replace("`", "'")


def format_contrast_markdown(report: Mapping[str, object]) -> str:
    """Render a contrast report as a concise Markdown table."""
    labels = report["labels"]
    assert isinstance(labels, Mapping)
    focal_lbl = _md_escape(labels["focal"])
    control_lbl = _md_escape(labels["control"])
    denoms = report["denominators"]
    assert isinstance(denoms, Mapping)
    f_den = denoms["focal"]
    c_den = denoms["control"]
    assert isinstance(f_den, Mapping) and isinstance(c_den, Mapping)
    has_turns = bool(denoms.get("turns_available"))
    policy = report["policy"]
    assert isinstance(policy, Mapping)
    coverage = report.get("coverage")
    cov_line: str | None = None
    if isinstance(coverage, Mapping):
        f_unscored = int(coverage.get("focal_refusals") or 0) + int(
            coverage.get("focal_failed") or 0
        )
        c_unscored = int(coverage.get("control_refusals") or 0) + int(
            coverage.get("control_failed") or 0
        )
        if f_unscored or c_unscored:
            cov_line = (
                f"- Scoring coverage: focal `{coverage.get('focal_valid')}/{coverage.get('focal_total')}` valid "
                f"(`{coverage.get('focal_refusals')}` refused, `{coverage.get('focal_failed')}` failed); "
                f"control `{coverage.get('control_valid')}/{coverage.get('control_total')}` valid "
                f"(`{coverage.get('control_refusals')}` refused, `{coverage.get('control_failed')}` failed)"
            )
    omp_eval_lines: list[str] = []
    omp_eval = report.get("omp_eval_telemetry")
    if isinstance(omp_eval, Mapping):

        def _fmt_ratio(val: object) -> str:
            return (
                f"{float(val) * 100:.1f}%"
                if isinstance(val, (int, float)) and not isinstance(val, bool)
                else "n/a"
            )

        for side_key, side_label in (("focal", focal_lbl), ("control", control_lbl)):
            entry = omp_eval.get(side_key)
            if not isinstance(entry, Mapping):
                continue
            omp_eval_lines.append(
                f"- OMP eval/PTC ({side_label}, `{entry.get('omp_sessions', 0)}` OMP sessions): "
                f"`eval_bypass_ratio={_fmt_ratio(entry.get('eval_bypass_ratio'))}` "
                f"(`{entry.get('bash_inline_bypass_calls', 0)}` bypass / `{entry.get('eval_calls', 0)}` eval), "
                f"`ptc_adoption={_fmt_ratio(entry.get('ptc_adoption'))}` "
                f"(`{entry.get('eval_ptc_calls', 0)}` ptc, `{entry.get('eval_commit_calls', 0)}` commit / "
                f"`{entry.get('total_tool_calls', 0)}` tools; `ptc_eval_share={_fmt_ratio(entry.get('ptc_eval_share'))}`)"
            )

    lines = [
        f"# Cohort Contrast: {focal_lbl} vs {control_lbl}",
        "",
        f"- Category field: `{_md_escape(policy['category_field'])}` (positive mode: `{policy['positive_mode']}`)",
        f"- Focal denominator: `{f_den['sessions']}` sessions (basis: `{f_den['sessions_basis']}`)"
        + (
            f", `{f_den['turns']}` turns (basis: `{f_den['turns_basis']}`)"
            if f_den.get("turns")
            else ""
        ),
        f"- Control denominator: `{c_den['sessions']}` sessions (basis: `{c_den['sessions_basis']}`)"
        + (
            f", `{c_den['turns']}` turns (basis: `{c_den['turns_basis']}`)"
            if c_den.get("turns")
            else ""
        ),
        *([cov_line] if cov_line else []),
        *omp_eval_lines,
        "",
    ]
    buckets = report["buckets"]
    assert isinstance(buckets, list)
    if not buckets:
        lines.append("_No positive rows in either cohort._")
        return "\n".join(lines) + "\n"
    if has_turns:
        lines.append(
            "| Category | Focal | Control | Focal/100s | Ctrl/100s | RR (sess) | 95% CI | Focal/1kt | Ctrl/1kt | RR (turns) | Class |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---|")
    else:
        lines.append(
            "| Category | Focal | Control | Focal/100s | Ctrl/100s | RR (sess) | 95% CI | Class |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---|---|")

    def _fmt_rr(val: object, cc_val: object) -> str:
        if val is None:
            return (
                f"inf (cc={cc_val:.2f})" if isinstance(cc_val, (int, float)) else "n/a"
            )
        return f"{float(val):.2f}"

    def _fmt_ci(low: object, high: object) -> str:
        if isinstance(low, (int, float)) and isinstance(high, (int, float)):
            return f"[{low:.2f}, {high:.2f}]"
        if isinstance(low, (int, float)):
            return f"[>={low:.2f}, inf)"
        return "-"

    for b in buckets:
        cat = _md_escape(b["category"])
        rr_s = _fmt_rr(
            b.get("relative_risk_sessions"), b.get("continuity_corrected_rr_sessions")
        )
        ci_s = _fmt_ci(b.get("rr_sessions_ci95_low"), b.get("rr_sessions_ci95_high"))
        if has_turns:
            rr_t = _fmt_rr(
                b.get("relative_risk_turns"), b.get("continuity_corrected_rr_turns")
            )
            lines.append(
                f"| `{cat}` | {b['focal_count']} | {b['control_count']} | "
                f"{b['focal_per_100_sessions']:.2f} | {b['control_per_100_sessions']:.2f} | "
                f"{rr_s} | {ci_s} | {b['focal_per_1k_turns']:.2f} | {b['control_per_1k_turns']:.2f} | "
                f"{rr_t} | `{b['enrichment_class']}` |"
            )
        else:
            lines.append(
                f"| `{cat}` | {b['focal_count']} | {b['control_count']} | "
                f"{b['focal_per_100_sessions']:.2f} | {b['control_per_100_sessions']:.2f} | "
                f"{rr_s} | {ci_s} | `{b['enrichment_class']}` |"
            )
    return "\n".join(lines) + "\n"
