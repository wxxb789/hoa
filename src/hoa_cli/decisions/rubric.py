import math
from collections.abc import Collection, Mapping
from pathlib import Path

from ..io import read_json, read_strict_json
from .responses import is_refusal

_DATA = Path(__file__).resolve().parents[1] / "data"
DEFAULT_PRESETS = _DATA / "presets.json"
DEFAULT_MINING_RUBRICS = _DATA / "mining.json"


def _object(obj: object, source: str) -> dict:
    if not isinstance(obj, dict):
        raise ValueError(f"{source}: expected an object")
    return obj


def _questions(config: dict, source: str) -> dict[str, dict]:
    questions = config.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError(f"{source}: questions must be a non-empty array")
    by_name = {}
    for question in questions:
        q = _object(question, f"{source}: question")
        name, kind = q.get("name"), q.get("type")
        if not isinstance(name, str) or not name or name in by_name:
            raise ValueError(f"{source}: question names must be non-empty and unique")
        if kind not in ("predicate", "choice", "score") or not isinstance(
            q.get("instructions"), str
        ):
            raise ValueError(
                f"{source}: {name} needs a supported type and string instructions"
            )
        if kind in ("choice", "score"):
            field, key = (
                ("choices", "value") if kind == "choice" else ("levels", "label")
            )
            options = q.get(field)
            if (
                not isinstance(options, list)
                or not options
                or any(
                    not isinstance(opt, dict)
                    or not isinstance(opt.get(key), str)
                    or not opt[key]
                    for opt in options
                )
                or len({opt[key] for opt in options}) != len(options)
            ):
                raise ValueError(
                    f"{source}: {name}.{field} needs distinct, non-empty {key} strings"
                )
        by_name[name] = q
    return by_name


def load_presets(path: Path | None = None) -> dict[str, dict]:
    path = path or DEFAULT_PRESETS
    root = _object(read_strict_json(path), str(path))
    presets = _object(root.get("presets"), f"{path}: presets")
    if not presets:
        raise ValueError(f"{path}: presets must not be empty")
    for name, preset in presets.items():
        source = f"{path}: preset {name!r}"
        _questions(_object(preset, source), source)
    return presets


def _validate_axes(cfg: dict, by_name: dict[str, dict], source: str) -> None:
    mech = cfg.get("mech_question")
    for field, kind in (("mech_question", "choice"), ("score_question", "score")):
        name = cfg.get(field)
        if not isinstance(name, str) or by_name.get(name, {}).get("type") != kind:
            raise ValueError(f"{source}: {field} must name a {kind} question")
    if "anomaly_probe" in by_name and by_name["anomaly_probe"]["type"] != "predicate":
        raise ValueError(f"{source}: anomaly_probe must be a predicate")
    labels = [opt["value"] for opt in by_name[mech]["choices"]]
    routine, novel = cfg.get("routine_labels"), cfg.get("novel_label")
    if not isinstance(routine, list) or any(label not in labels for label in routine):
        raise ValueError(
            f"{source}: routine_labels must be an array of mechanism labels"
        )
    if novel not in labels or novel in routine:
        raise ValueError(
            f"{source}: novel_label must name a non-routine mechanism label"
        )
    exclude = cfg.get("exclude_choices")
    if exclude is not None:
        if not isinstance(exclude, dict):
            raise ValueError(
                f"{source}: exclude_choices must be an object mapping choice question names to label arrays"
            )
        for q_name, blocked in exclude.items():
            q_def = by_name.get(q_name)
            if q_def is None or q_def.get("type") != "choice":
                raise ValueError(
                    f"{source}: exclude_choices key {q_name!r} must name a choice question"
                )
            valid_labels = {opt["value"] for opt in q_def["choices"]}
            if (
                not isinstance(blocked, list)
                or not blocked
                or any(
                    not isinstance(label, str) or label not in valid_labels
                    for label in blocked
                )
            ):
                raise ValueError(
                    f"{source}: exclude_choices[{q_name!r}] must be a non-empty array of valid choice labels"
                )
    min_anom = cfg.get("survivor_min_anomaly")
    if min_anom is not None:
        if not _is_finite_number(min_anom) or not 0 <= min_anom <= 1:
            raise ValueError(
                f"{source}: survivor_min_anomaly must be a number in [0, 1]"
            )


def stage_from_document(
    root: object, stage: str | None, source: str, *, require_axes: bool = False
) -> dict:
    root = _object(root, source)
    config = root
    if "stages" in root:
        stages = _object(root["stages"], f"{source}: stages")
        if not stages:
            raise ValueError(f"{source}: stages must not be empty")
        if stage is None and len(stages) == 1:
            stage = next(iter(stages))
        if stage not in stages:
            raise ValueError(
                f"{source}: supply --stage with one of {', '.join(stages)}"
            )
        config = _object(stages[stage], f"{source}: stage {stage!r}")
    by_name = _questions(config, source)
    if require_axes:
        _validate_axes(config, by_name, source)
        config = {
            **config,
            "routine_labels": list(dict.fromkeys(config["routine_labels"])),
        }
    return {**config, "anchors": config.get("anchors", root.get("anchors"))}


def load_stage(
    path: Path, stage: str | None = None, *, require_axes: bool = False
) -> dict:
    return stage_from_document(
        read_json(path), stage, str(path), require_axes=require_axes
    )


def score_head(stage_cfg: Mapping) -> dict:
    """The question that a stage's ``score_question`` names: the ordered score head."""
    name = stage_cfg["score_question"]
    return next(q for q in stage_cfg["questions"] if q["name"] == name)


def normalize_score(raw_score: float, question_def: dict) -> float:
    return float(raw_score) / max(1, len(question_def["levels"]) - 1)


def has_refusal(answers: Mapping[str, dict]) -> bool:
    return any(is_refusal(answer) for answer in answers.values())


def extract_row_answers(row: Mapping[str, object]) -> tuple[dict | None, str | None]:
    """Return ``(answers_dict, failure_reason)`` for both mine-judge and flat decide JSONL rows."""
    # A flat hoa-decide envelope has top-level boolean "ok" together with flat result keys
    # ("answers", "refusal", or "error"). Checking this specific signature prevents both:
    # (1) pass-through "judgment" metadata on a decide row from shadowing fresh flat answers, and
    # (2) pass-through "ok" metadata on a mine-judge row from shadowing its nested "judgment".
    has_flat_envelope = isinstance(row.get("ok"), bool) and (
        "answers" in row or isinstance(row.get("refusal"), bool) or "error" in row
    )
    if has_flat_envelope:
        if row.get("refusal") is True:
            return None, "model_refusal"
        if row["ok"] is False:
            if is_refusal(row.get("error")):
                return None, "model_refusal"
            return None, str(row.get("error") or "request_failed")
        answers = row.get("answers")
        if isinstance(answers, Mapping):
            if has_refusal(answers):
                return None, "model_refusal"
            return dict(answers), None
        return None, "missing_answers"

    judgment = row.get("judgment")
    if isinstance(judgment, Mapping):
        if is_refusal(judgment) or is_refusal(judgment.get("error")):
            return None, "model_refusal"
        if not judgment.get("ok"):
            return None, str(judgment.get("error") or "request_failed")
        answers = judgment.get("answers")
        if not isinstance(answers, Mapping):
            return None, "missing_answers"
        if has_refusal(answers):
            return None, "model_refusal"
        return dict(answers), None

    if is_refusal(row) or is_refusal(row.get("error")) or row.get("refusal") is True:
        return None, "model_refusal"
    if row.get("ok") is False:
        return None, str(row.get("error") or "request_failed")
    answers = row.get("answers")
    if isinstance(answers, Mapping):
        if has_refusal(answers):
            return None, "model_refusal"
        return dict(answers), None
    return None, "missing_answers"


def require_answer_values(row: Mapping[str, object]) -> None:
    """Reject a stored row whose scored answers lack ``value``.

    Answers carry their result in ``value``; the legacy ``choice``/``score`` keys are
    not read, so an old row fails here instead of scoring as missing.
    """
    answers, _ = extract_row_answers(row)
    for name, answer in (answers or {}).items():
        if isinstance(answer, Mapping) and "value" in answer:
            continue
        legacy = next(
            (
                key
                for key in ("choice", "score")
                if isinstance(answer, Mapping) and key in answer
            ),
            None,
        )
        found = f"; found legacy key {legacy!r}" if legacy else ""
        raise ValueError(f"answer {name!r} has no 'value'{found}")


def choice_probabilities(answer: dict) -> dict[str, float]:
    probabilities = answer.get("probabilities") or {}
    finite = (
        {
            label: float(p)
            for label, p in probabilities.items()
            if _is_finite_number(p) and p >= 0
        }
        if isinstance(probabilities, Mapping)
        else {}
    )
    total = sum(finite.values())
    if not total or not _is_finite_number(total):
        return {answer["value"]: 1.0}
    return {label: p / total for label, p in finite.items()} if total != 1 else finite


def normalized_choice_probabilities(answer: dict) -> dict[str, float] | None:
    """Return normalized probabilities only when an explicit non-empty distribution was supplied."""
    probabilities = answer.get("probabilities")
    if not isinstance(probabilities, Mapping) or not probabilities:
        return None
    if any(not _is_finite_number(p) or p < 0 for p in probabilities.values()):
        return None
    finite = {label: float(p) for label, p in probabilities.items()}
    total = sum(finite.values())
    if total <= 0 or not _is_finite_number(total):
        return None
    return {label: p / total for label, p in finite.items()} if total != 1 else finite


def composite_score(answers: Mapping[str, dict], stage_cfg: dict) -> float | None:
    if has_refusal(answers):
        return None
    question = score_head(stage_cfg)
    raw_score = answers[question["name"]]["value"]
    if not _is_finite_number(raw_score):
        return None
    score = normalize_score(raw_score, question)
    probs = choice_probabilities(answers[stage_cfg["mech_question"]])
    nonroutine = 1 - sum(probs.get(label, 0) for label in stage_cfg["routine_labels"])
    return min(1.0, max(0.0, 0.6 * score + 0.4 * nonroutine))


def _is_finite_number(val: object) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    try:
        return math.isfinite(val)
    except OverflowError:
        return False


def _declared_choices(stage_cfg: Mapping, question_name: str) -> set[str] | None:
    for q in stage_cfg.get("questions") or ():
        if isinstance(q, Mapping) and q.get("name") == question_name:
            choices = q.get("choices")
            if isinstance(choices, list) and choices:
                values = {
                    opt["value"]
                    for opt in choices
                    if isinstance(opt, Mapping)
                    and isinstance(opt.get("value"), str)
                    and opt["value"]
                }
                if values:
                    return values
            return None
    return None


def is_admitted_positive(
    answers: Mapping[str, dict],
    stage_cfg: dict,
    *,
    min_score: float = 0.675,
    min_anomaly: float | None = None,
    score_threshold: float | None = None,
) -> bool:
    """Single source of truth for positive admission across production survivors, anchors, and binary hillclimb.

    When `score_threshold` is supplied, composite_score must also meet `score_threshold`; otherwise the
    production normalized score floor (`min_score`) applies. All declared multi-head stage guards
    (non-routine top choice, `survivor_min_anomaly`/`min_anomaly`, and `exclude_choices`) always apply.
    """
    if has_refusal(answers):
        return False
    mech_name = stage_cfg["mech_question"]
    mech_ans = answers.get(mech_name)
    score_name = stage_cfg["score_question"]
    score_ans = answers.get(score_name)
    if not isinstance(mech_ans, Mapping) or not isinstance(score_ans, Mapping):
        return False
    choice = mech_ans.get("value")
    allowed_mech = _declared_choices(stage_cfg, mech_name)
    if (
        not isinstance(choice, str)
        or not choice
        or choice in stage_cfg["routine_labels"]
        or (allowed_mech is not None and choice not in allowed_mech)
    ):
        return False
    raw_score = score_ans.get("value")
    if not _is_finite_number(raw_score):
        return False
    norm_score = normalize_score(raw_score, score_head(stage_cfg))
    if score_threshold is not None:
        comp = composite_score(answers, stage_cfg)
        if comp is None or not _is_finite_number(comp) or comp < score_threshold:
            return False
    elif norm_score < min_score:
        return False
    effective_min_anomaly = (
        stage_cfg.get("survivor_min_anomaly") if min_anomaly is None else min_anomaly
    )
    if effective_min_anomaly is not None:
        anom = answers.get("anomaly_probe")
        if not isinstance(anom, Mapping):
            return False
        prob = anom.get("probability")
        if not _is_finite_number(prob) or prob < effective_min_anomaly:
            return False
    exclude_choices = stage_cfg.get("exclude_choices") or {}
    for q_name, blocked in exclude_choices.items():
        q_ans = answers.get(q_name)
        if not isinstance(q_ans, Mapping):
            return False
        q_val = q_ans.get("value")
        allowed = _declared_choices(stage_cfg, q_name)
        if (
            not isinstance(q_val, str)
            or not q_val
            or q_val in blocked
            or (allowed is not None and q_val not in allowed)
        ):
            return False
    return True


def overlap(
    probabilities: Mapping[str, float],
    routine_labels: Collection[str],
    novel_label: str,
) -> tuple[tuple[str, str], float] | None:
    ranked = sorted(probabilities.items(), key=lambda item: (-item[1], item[0]))
    if len(ranked) < 2 or ranked[1][1] <= 0:
        return None
    (a, pa), (b, pb) = ranked[:2]
    if a in routine_labels or b in routine_labels or novel_label in (a, b):
        return None
    share = pb / (pa + pb)
    entropy = -share * math.log2(share) - (1 - share) * math.log2(1 - share)
    return tuple(sorted((a, b))), entropy * pb


def confusion_pairs(
    counts: Mapping[tuple[str, str], int], limit: int = 10
) -> list[dict]:
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return [{"labels": list(pair), "count": count} for pair, count in ranked]


def _is_number(val: object) -> bool:
    return _is_finite_number(val)


def summarize_distribution(
    rows: Collection[Mapping[str, object]],
    *,
    predicate_question: str | None = None,
    choice_question: str | None = None,
    score_question: dict | None = None,
    score_question_name: str | None = None,
    score_max: float | None = None,
    routine_labels: Collection[str] = (),
    min_strong_score: float = 0.675,
) -> dict:
    """Compute observational output-distribution diagnostics across scored rows."""
    routine = set(routine_labels)
    all_probs: list[float] = []
    pred_probs: list[float] = []
    valid_rows = 0
    choice_missing_probs = 0
    choice_onehot = 0
    choice_total = 0
    pred_high_routine = 0
    pred_low_strong = 0

    for row in rows:
        answers, err = extract_row_answers(row)
        if err is not None or answers is None:
            continue
        valid_rows += 1
        for ans in answers.values():
            if not isinstance(ans, Mapping):
                continue
            if "probability" in ans and _is_number(ans["probability"]):
                all_probs.append(float(ans["probability"]))
            probs = ans.get("probabilities")
            if isinstance(probs, Mapping):
                for val in probs.values():
                    if _is_number(val):
                        all_probs.append(float(val))

        p_val: float | None = None
        if predicate_question and predicate_question in answers:
            raw_p = answers[predicate_question].get("probability")
            if _is_number(raw_p):
                p_val = float(raw_p)
                pred_probs.append(p_val)

        choice_val: str | None = None
        if choice_question and choice_question in answers:
            choice_ans = answers[choice_question]
            choice_total += 1
            raw_probs = choice_ans.get("probabilities")
            if not isinstance(raw_probs, Mapping) or not raw_probs:
                choice_missing_probs += 1
            else:
                norm = choice_probabilities(choice_ans)
                if any(v >= 1.0 - 1e-6 for v in norm.values()):
                    choice_onehot += 1
            val = choice_ans["value"]
            if isinstance(val, str):
                choice_val = val

        norm_score: float | None = None
        if score_question and score_question["name"] in answers:
            raw_s = answers[score_question["name"]]["value"]
            if _is_number(raw_s):
                norm_score = normalize_score(float(raw_s), score_question)
        elif (
            score_question_name
            and score_max
            and score_max > 0
            and score_question_name in answers
        ):
            raw_s = answers[score_question_name]["value"]
            if _is_number(raw_s):
                norm_score = min(1.0, max(0.0, float(raw_s) / score_max))

        if p_val is not None and choice_val is not None and routine:
            if p_val >= 0.80 and choice_val in routine:
                pred_high_routine += 1
            if (
                p_val < 0.30
                and choice_val not in routine
                and (norm_score is None or norm_score >= min_strong_score)
            ):
                pred_low_strong += 1

    grid_001_frac = (
        sum(abs(round(p * 100) - p * 100) < 1e-6 for p in all_probs) / len(all_probs)
        if all_probs
        else None
    )
    binary_hard = bool(all_probs) and all(
        p <= 1e-6 or p >= 1.0 - 1e-6 for p in all_probs
    )
    quantized_001 = bool(
        grid_001_frac is not None
        and grid_001_frac >= 0.98
        and valid_rows >= 20
        and not binary_hard
    )
    extreme_rate = (
        round(sum(p <= 0.05 or p >= 0.95 for p in pred_probs) / len(pred_probs), 4)
        if pred_probs
        else None
    )
    return {
        "valid_rows": valid_rows,
        "unique_predicate_probs": len({round(p, 6) for p in pred_probs})
        if pred_probs
        else None,
        "grid_001_fraction": round(grid_001_frac, 4)
        if grid_001_frac is not None
        else None,
        "quantized_001": quantized_001,
        "binary_hard": binary_hard,
        "extreme_predicate_rate": extreme_rate,
        "choice_missing_probs_rate": round(choice_missing_probs / choice_total, 4)
        if choice_total
        else None,
        "choice_onehot_rate": round(choice_onehot / choice_total, 4)
        if choice_total
        else None,
        "head_discordance_pred_high_routine_rate": (
            round(pred_high_routine / valid_rows, 4)
            if (valid_rows and pred_probs and routine)
            else None
        ),
        "head_discordance_pred_low_strong_rate": (
            round(pred_low_strong / valid_rows, 4)
            if (valid_rows and pred_probs and routine)
            else None
        ),
    }
