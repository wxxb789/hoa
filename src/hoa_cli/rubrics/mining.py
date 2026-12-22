import math
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from ..config import Endpoint
from ..decisions.client import evaluate_batch
from ..decisions.responses import is_refusal
from ..decisions.rubric import (
    choice_probabilities,
    composite_score,
    confusion_pairs,
    has_refusal,
    is_admitted_positive,
    normalize_score,
    normalized_choice_probabilities,
    overlap,
    summarize_distribution,
)
from ..history.redact import redact_text
from .reconcile import (
    DEFAULT_RETRIEVAL_MAX_CHARS,
    DEFAULT_TOP_K,
    RuleRetriever,
    is_baseline_index,
)

MIN_STRONG_SCORE = 0.675
DEFAULT_BASELINE_MAX_CHARS = 24000
DEFAULT_BASELINE_FILE_CHARS = 3000


def build_baseline(
    repos: Iterable[Path],
    *,
    max_chars: int = DEFAULT_BASELINE_MAX_CHARS,
    per_file_chars: int = DEFAULT_BASELINE_FILE_CHARS,
) -> tuple[str, dict]:
    sections: list[str] = ["# Live Operational Rules Baseline"]
    included: list[dict] = []
    omitted: list[str] = []
    total = len(sections[0])
    for repo in repos:
        root = repo.expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"baseline repo directory not found: {repo}")
        candidates: list[Path] = []
        for top in ("AGENTS.md", "CLAUDE.md", "repos/core.md"):
            p = root / top
            if p.is_file():
                candidates.append(p)
        docs_dir = root / "docs"
        if docs_dir.is_dir():
            candidates.extend(sorted(p for p in docs_dir.glob("*.md") if p.is_file()))
        seen: set[Path] = set()
        repo_parts: list[str] = []
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            rel = path.relative_to(root).as_posix()
            raw = redact_text(
                path.read_text(encoding="utf-8", errors="replace").strip()
            )
            if not raw:
                continue
            clipped = raw[:per_file_chars]
            if len(raw) > per_file_chars:
                clipped = clipped.rstrip() + "\n...[truncated]..."
            block = f"### {root.name}/{rel}\n{clipped}"
            if total + len(block) + 2 > max_chars:
                omitted.append(f"{root.name}/{rel}")
                continue
            repo_parts.append(block)
            total += len(block) + 2
            included.append({"repo": root.name, "file": rel, "chars": len(clipped)})
        if repo_parts:
            sections.append(f"## {root.name}\n\n" + "\n\n".join(repo_parts))
    text = "\n\n".join(sections) + "\n"
    return text, {
        "file_count": len(included),
        "omitted_count": len(omitted),
        "total_chars": len(text),
        "files": included,
        "omitted": omitted,
    }


def _status(judgment: dict) -> str | None:
    if (
        is_refusal(judgment)
        or is_refusal(judgment.get("error"))
        or has_refusal(judgment.get("answers") or {})
    ):
        return "model_refusal"
    if not judgment.get("ok"):
        return judgment.get("error") or "request_failed"
    return None


def judge_records(
    records: list[dict],
    stage_cfg: dict,
    endpoint: Endpoint,
    baseline: str = "",
    *,
    baseline_index: dict | None = None,
    top_k: int = DEFAULT_TOP_K,
    retrieval_max_chars: int = DEFAULT_RETRIEVAL_MAX_CHARS,
    cache_dir: Path | None = None,
    cache_namespace: str = "mine",
    cache_backend: str | None = None,
    incident_evidence: bool = False,
) -> list[dict]:
    retrieval_meta: list[dict | None]
    if baseline_index is not None:
        if not is_baseline_index(baseline_index):
            raise ValueError("invalid baseline index payload")
        retriever = RuleRetriever(baseline_index)
        states_list: list[str] = []
        retrieval_meta = []
        for row in records:
            state, meta = retriever.format_state(
                row, top_k=top_k, max_chars=retrieval_max_chars
            )
            states_list.append(state)
            retrieval_meta.append(meta)
        states: Iterable[str] = states_list
    else:
        redacted_baseline = redact_text(baseline) if baseline else ""
        states = (redacted_baseline + redact_text(row["text"]) for row in records)
        retrieval_meta = [None] * len(records)
    results = evaluate_batch(
        endpoint.base_url,
        endpoint.model,
        stage_cfg["questions"],
        states,
        workers=endpoint.workers,
        max_rps=endpoint.max_rps,
        cache_dir=cache_dir,
        cache_namespace=cache_namespace,
        cache_backend=cache_backend,
        **endpoint.request_options(),
    )
    if incident_evidence:
        from .bridge import span_fingerprints

    rows = []
    for row, result, meta_info in zip(records, results, retrieval_meta, strict=True):
        if result["ok"]:
            answers = result["answers"]
            for answer in answers.values():
                kind = answer["type"]
                if kind in ("score", "choice"):
                    answer[kind] = answer.pop("value")
            meta = {
                k: result[k]
                for k in (
                    "api",
                    "model",
                    "usage",
                    "elapsed_ms",
                    "cached",
                    "cache_write_error",
                )
                if k in result
            }
            result = {"ok": True, **meta, "answers": answers}
            if has_refusal(answers):
                result["reason"] = "model_refusal"
        out_row = {
            **{key: value for key, value in row.items() if key != "text"},
            "judgment": result,
        }
        if incident_evidence:
            signature, evidence = span_fingerprints(row["text"])
            out_row.setdefault("error_signature", signature)
            out_row.setdefault("span_evidence_hash", evidence)
        if meta_info is not None:
            out_row["retrieval"] = meta_info
        rows.append(out_row)
    return rows


def _has_negative_external_outcome(record: dict) -> bool:
    outcomes = record.get("external_outcomes")
    if not isinstance(outcomes, list):
        return False
    return any(
        isinstance(item, dict) and item.get("is_negative") is True for item in outcomes
    )


def filter_spans(
    l0_rows: list[dict],
    spans: Iterable[dict],
    stage_cfg: dict,
    *,
    include_non_pivot: bool = False,
    min_anomaly: float = 0.20,
    min_correction: float = 0.20,
    min_durability: float = 0.225,
    max_clean: float = 0.80,
    strict: bool = False,
) -> tuple[list[dict], dict]:
    score_name = stage_cfg["score_question"]
    question = next(q for q in stage_cfg["questions"] if q["name"] == score_name)
    all_spans = list(spans)
    external_negative_sessions = {
        span["session_id"] for span in all_spans if _has_negative_external_outcome(span)
    }
    surviving = set()
    refusals = set()
    failed = set()
    seen_l0 = set()
    pruned = []
    for row in l0_rows:
        sid, judgment = row["id"], row.get("judgment") or {}
        seen_l0.add(sid)
        has_external_negative = (
            sid in external_negative_sessions or _has_negative_external_outcome(row)
        )
        status = _status(judgment)
        if status is not None:
            surviving.add(sid)
            if status == "model_refusal":
                refusals.add(sid)
            else:
                failed.add(sid)
            continue
        answers = judgment["answers"]
        anomaly = answers.get("anomaly_probe", {}).get("probability", 0.0)
        correction = answers.get("user_correction_probe", {}).get("probability", 0.0)
        answer = answers.get(score_name, {})
        durability = normalize_score(
            answer.get("value", answer.get("score", 0)), question
        )
        mech_answer = answers.get(stage_cfg["mech_question"], {})
        norm_probs = normalized_choice_probabilities(mech_answer)
        if norm_probs is not None:
            clean = sum(
                norm_probs.get(label, 0.0) for label in stage_cfg["routine_labels"]
            )
            has_clean_dist = True
        else:
            clean = 0.0
            has_clean_dist = False
        if strict:
            keep = (
                (anomaly >= min_anomaly and durability >= min_durability)
                or correction >= min_correction
                or row.get("hook_errors", 0) > 0
                or has_external_negative
            )
        else:
            keep = (
                anomaly >= min_anomaly
                or correction >= min_correction
                or durability >= min_durability
                or (has_clean_dist and clean < max_clean)
                or (not has_clean_dist)
                or row.get("hook_errors", 0) > 0
                or has_external_negative
            )
        if keep:
            surviving.add(sid)
        else:
            pruned.append(
                (round(max(anomaly, durability), 4), round(1.0 - clean, 4), sid)
            )
    missing_l0_sessions = {
        span["session_id"] for span in all_spans if span["session_id"] not in seen_l0
    }
    surviving.update(missing_l0_sessions)
    selected = [
        span
        for span in all_spans
        if span["session_id"] in surviving
        and (span.get("has_pivot") or include_non_pivot)
    ]
    dropped_no_pivot = sum(
        1
        for span in all_spans
        if span["session_id"] in surviving
        and not span.get("has_pivot")
        and not include_non_pivot
    )
    profile = summarize_distribution(
        l0_rows,
        predicate_question="anomaly_probe",
        choice_question=stage_cfg["mech_question"],
        score_question=question,
        routine_labels=stage_cfg["routine_labels"],
    )
    pruned.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return selected, {
        "l0_total_sessions": len(l0_rows),
        "l0_surviving_sessions": len(surviving),
        "l0_pruned_sessions": len(l0_rows) - len(surviving - missing_l0_sessions),
        "l0_refusal_sessions": len(refusals),
        "l0_failed_sessions": len(failed),
        "l0_missing_sessions": len(missing_l0_sessions),
        "l1_dropped_no_pivot_spans": dropped_no_pivot,
        "top_pruned_boundary_sessions": [sid for _, _, sid in pruned[:8]],
        "l1_selected_spans": len(selected),
        "calibration_profile": profile,
    }


def _span_answers(
    answers: dict, stage: dict, score_question: dict
) -> tuple[str, dict, float, float]:
    mechanism = answers[stage["mech_question"]]
    score_answer = answers[score_question["name"]]
    raw_score = (
        score_answer["value"] if "value" in score_answer else score_answer["score"]
    )
    choice = mechanism["value"] if "value" in mechanism else mechanism["choice"]
    return (
        choice,
        choice_probabilities(mechanism),
        raw_score,
        normalize_score(raw_score, score_question),
    )


def _is_strong_survivor(
    answers: dict,
    stage_cfg: dict,
    choice: str,
    score: float,
    *,
    min_score: float = MIN_STRONG_SCORE,
    min_anomaly: float | None = None,
) -> bool:
    return is_admitted_positive(
        answers, stage_cfg, min_score=min_score, min_anomaly=min_anomaly
    )


def select_survivors(
    scored: Iterable[dict],
    spans: Iterable[dict],
    stage_cfg: dict,
    *,
    min_score: float = MIN_STRONG_SCORE,
    min_anomaly: float | None = None,
) -> list[dict]:
    source = {span["id"]: span for span in spans}
    score_question = next(
        q for q in stage_cfg["questions"] if q["name"] == stage_cfg["score_question"]
    )
    rows = []
    for row in scored:
        judgment = row.get("judgment") or {}
        if _status(judgment) is not None:
            continue
        answers = judgment["answers"]
        choice, _, _, score = _span_answers(answers, stage_cfg, score_question)
        if not _is_strong_survivor(
            answers,
            stage_cfg,
            choice,
            score,
            min_score=min_score,
            min_anomaly=min_anomaly,
        ):
            continue
        if row["id"] not in source:
            raise ValueError(f"missing source span for survivor {row['id']!r}")
        rows.append({**source[row["id"]], "l1_taxonomy": choice})
    return rows


def compute_residuals(
    scored: list[dict],
    spans: Iterable[dict],
    stage_cfg: dict,
    *,
    stage: str | None = None,
    top_k: int = 12,
) -> dict:
    source = {span["id"]: span for span in spans}
    question = next(
        q for q in stage_cfg["questions"] if q["name"] == stage_cfg["score_question"]
    )
    routine, novel = set(stage_cfg["routine_labels"]), stage_cfg["novel_label"]
    refusals, failed_rows, ood, gray, strong, neg_audit = [], [], [], [], [], []
    overlaps = Counter()
    novel_count = 0
    valid_count = 0
    for row in scored:
        sid, judgment = row["id"], row.get("judgment") or {}
        span = source.get(sid) or {}
        text = span.get("text", "")
        project = row.get("project") or span.get("project")
        runtime = row.get("runtime") or span.get("runtime")
        if (status := _status(judgment)) is not None:
            item = {"id": sid, "reason": status, "text": text[:800]}
            if status == "model_refusal":
                refusals.append(item)
            else:
                failed_rows.append(item)
            continue
        valid_count += 1
        answers = judgment["answers"]
        choice, probs, raw_score, score = _span_answers(answers, stage_cfg, question)
        anomaly = answers.get("anomaly_probe", {}).get("probability", 1.0)
        novel_prob = probs.get(novel, 0.0)
        routine_prob = sum(probs.get(label, 0.0) for label in routine)
        best_known = max(
            (
                value
                for label, value in probs.items()
                if label not in routine and label != novel
            ),
            default=0.0,
        )
        entropy = -sum(p * math.log2(p) for p in probs.values() if p > 1e-9)
        residual = anomaly * (
            novel_prob + 0.5 * max(0.0, 1.0 - routine_prob - best_known)
        )
        novel_count += choice == novel
        pair = overlap(probs, routine, novel)
        if pair and pair[1] >= 0.18:
            overlaps[pair[0]] += 1
        entry = {
            "id": sid,
            "runtime": runtime,
            "project": project,
            "choice": choice,
            "score": round(raw_score, 3),
            "p_anomaly": round(anomaly, 3),
            "p_novel": round(novel_prob, 3),
            "entropy": round(entropy, 3),
            "ood_residual": round(residual, 4),
            "excerpt": text[:900],
        }
        if anomaly >= 0.45 and (residual >= 0.25 or choice == novel):
            ood.append(entry)
        if anomaly >= 0.80 and (0.25 <= score <= 0.70 or entropy >= 1.50):
            gray.append(entry)
        if _is_strong_survivor(
            answers, stage_cfg, choice, score, min_score=MIN_STRONG_SCORE
        ):
            strong.append(entry)
        else:
            comp = composite_score(answers, stage_cfg)
            neg_audit.append(
                {
                    **entry,
                    "composite_score": round(comp, 4) if comp is not None else 0.0,
                }
            )
    ood.sort(key=lambda entry: (-entry["ood_residual"], -entry["entropy"], entry["id"]))
    gray.sort(
        key=lambda entry: (
            -entry["entropy"],
            -entry["p_anomaly"],
            -entry["score"],
            entry["id"],
        )
    )
    strong.sort(key=lambda entry: (-entry["score"], -entry["p_anomaly"], entry["id"]))
    neg_audit.sort(
        key=lambda entry: (-entry["composite_score"], -entry["p_anomaly"], entry["id"])
    )
    profile = summarize_distribution(
        scored,
        predicate_question="anomaly_probe",
        choice_question=stage_cfg["mech_question"],
        score_question=question,
        routine_labels=routine,
        min_strong_score=MIN_STRONG_SCORE,
    )
    all_unscored = refusals + failed_rows
    return {
        "stage": stage,
        "total_scored": len(scored),
        "valid_scored": valid_count,
        "refusal_count": len(refusals),
        "failed_count": len(failed_rows),
        "novel_escape_top_choice_count": novel_count,
        "novel_escape_rate": round(novel_count / max(1, valid_count), 4),
        "strong_positive_count": len(strong),
        "calibration_profile": profile,
        "ood_pool_top": ood[:top_k],
        "gray_zone_pool_top": gray[:top_k],
        "max_neg_audit_top": neg_audit[:top_k],
        "refusals": all_unscored[:top_k],
        "strong_positives_top": strong[: top_k * 2],
        "confusion_pairs": confusion_pairs(overlaps, top_k),
    }


def _anchor_scores(
    stage: dict,
    anchors: list[dict],
    endpoint: Endpoint,
    *,
    cache_dir: Path | None = None,
    cache_backend: str | None = None,
    min_score: float = MIN_STRONG_SCORE,
) -> tuple[dict, float | None]:
    results = evaluate_batch(
        endpoint.base_url,
        endpoint.model,
        stage["questions"],
        (row["text"] for row in anchors),
        workers=endpoint.workers,
        max_rps=endpoint.max_rps,
        cache_dir=cache_dir,
        cache_namespace="anchors",
        cache_backend=cache_backend,
        **endpoint.request_options(),
    )
    positives, negatives, false_negatives, false_positives = [], [], [], []
    refusals, failed = [], []
    for row, result in zip(anchors, results, strict=True):
        status = _status(result)
        if status is not None:
            (refusals if status == "model_refusal" else failed).append(row["id"])
            continue
        answers = result["answers"]
        score = composite_score(answers, stage)
        admitted = is_admitted_positive(answers, stage, min_score=min_score)
        if row["expected"]:
            positives.append(score)
            if not admitted:
                false_negatives.append(row["id"])
        else:
            negatives.append(score)
            if admitted:
                false_positives.append(row["id"])
    pos_mean = sum(positives) / len(positives) if positives else None
    neg_mean = sum(negatives) / len(negatives) if negatives else None
    pos_min, neg_max = min(positives, default=None), max(negatives, default=None)
    summary = {
        "pos_min": pos_min,
        "pos_mean": pos_mean,
        "neg_max": neg_max,
        "neg_mean": neg_mean,
        "mean_margin": pos_mean - neg_mean if positives and negatives else None,
        "worst_case_gap": pos_min - neg_max if positives and negatives else None,
    }
    report = {
        **{
            key: round(val, 4) if val is not None else None
            for key, val in summary.items()
        },
        "false_negatives": false_negatives,
        "false_positives": false_positives,
        "refusal_count": len(refusals),
        "refused_anchors": refusals,
        "failed_anchors": failed,
    }
    return report, summary["worst_case_gap"]


def anchor_check(
    baseline: dict,
    candidate: dict,
    anchors: list[dict],
    endpoint: Endpoint,
    *,
    min_per_class: int = 1,
    cache_dir: Path | None = None,
    cache_backend: str | None = None,
) -> dict:
    if (
        isinstance(min_per_class, bool)
        or not isinstance(min_per_class, int)
        or min_per_class < 1
    ):
        raise ValueError("min_per_class must be an integer >= 1")
    if (
        not isinstance(anchors, list)
        or not anchors
        or not all(
            isinstance(row, dict)
            and isinstance(row.get("id"), str)
            and row["id"]
            and isinstance(row.get("text"), str)
            and type(row.get("expected")) is bool
            for row in anchors
        )
    ):
        raise ValueError(
            "anchors must include positive and negative labeled records with unique non-empty id and text"
        )
    ids = [row["id"] for row in anchors]
    if len(set(ids)) != len(ids):
        raise ValueError("anchors must have unique ids")
    pos_count = sum(1 for row in anchors if row["expected"])
    neg_count = len(anchors) - pos_count
    if pos_count < min_per_class or neg_count < min_per_class:
        raise ValueError(
            f"anchors must include at least {min_per_class} positive and {min_per_class} negative records"
        )
    (before, before_gap), (after, after_gap) = (
        _anchor_scores(
            stage, anchors, endpoint, cache_dir=cache_dir, cache_backend=cache_backend
        )
        for stage in (baseline, candidate)
    )
    valid = not any(
        result[key]
        for result in (before, after)
        for key in ("refusal_count", "failed_anchors")
    )
    passed = (
        valid
        and not after["false_negatives"]
        and not after["false_positives"]
        and after_gap is not None
        and before_gap is not None
        and after_gap >= before_gap - 1e-6
    )
    return {"passed": passed, "baseline": before, "candidate": after}
