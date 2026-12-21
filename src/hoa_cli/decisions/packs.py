"""Validate and evaluate advisory decision packs against their labeled fixtures."""

from collections.abc import Callable, Iterable
import json
import math
from pathlib import Path

from .client import _direct_loopback
from .responses import ModelRefusal, is_refusal, valid_cached_answers
from .routing import escalation_reason, route_prediction
from .rubric import _is_finite_number, _object, _questions

PACK_DIR = Path(__file__).resolve().parents[1] / "data" / "decision_packs"
_VERSION = "hoa.decision-pack.v1"
_LOCAL = ("local_only", "local-only")
_PRIVACY = (*_LOCAL, "cloud_safe", "cloud-safe")
_FLOORS = {"min_confidence": 0.5, "min_margin": 0}
_USAGE_FIELDS = {"input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens"}
_ABSTENTIONS = {"ood", "refusal", "low_confidence", "low_margin"}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


_JSON = json.JSONDecoder(
    object_pairs_hook=_unique_object, parse_constant=_reject_constant
)


def _nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _flags(obj: dict, source: str, *fields: str) -> None:
    for field in fields:
        if field in obj and not isinstance(obj[field], bool):
            raise ValueError(f"{source}.{field} must be a boolean")


def _json_value(value: object, source: str) -> None:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict) and all(isinstance(key, str) for key in item):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif item is not None and not (
            isinstance(item, (str, bool, int)) or _is_finite_number(item)
        ):
            raise ValueError(
                f"{source} must be a JSON value with finite numbers and string keys"
            )


def _thresholds(pack: dict) -> tuple[float, float]:
    base = pack["abstention"]
    overrides = pack["calibration"].get("threshold_overrides", {})
    return (
        overrides.get("min_confidence", base["min_confidence"]),
        overrides.get("min_margin", base["min_margin"]),
    )


def _validate_calibration(pack: dict, source: str) -> None:
    abstention = _object(pack.get("abstention"), f"{source}.abstention")
    if (
        abstention.keys() != {"abstain_on_refusal", *_FLOORS}
        or abstention["abstain_on_refusal"] is not True
    ):
        raise ValueError(
            f"{source}.abstention requires min_confidence, min_margin and abstain_on_refusal=true"
        )
    for field, floor in _FLOORS.items():
        value = abstention[field]
        if not _is_finite_number(value) or not floor < value <= 1:
            raise ValueError(f"{source}.abstention.{field} must be in ({floor}, 1]")

    calibration = _object(pack.get("calibration"), f"{source}.calibration")
    if calibration.keys() - {"expected_ece_max", "temperature", "threshold_overrides"}:
        raise ValueError(f"{source}.calibration contains unsupported fields")
    cap = calibration.get("expected_ece_max")
    if not _is_finite_number(cap) or not 0 <= cap <= 1:
        raise ValueError(f"{source}.calibration.expected_ece_max must be in [0, 1]")
    temperature = calibration.get("temperature", 1)
    if not _is_finite_number(temperature) or temperature < 1:
        raise ValueError(
            f"{source}.calibration.temperature must be finite and at least 1 (no confidence sharpening)"
        )
    overrides = _object(
        calibration.get("threshold_overrides", {}),
        f"{source}.calibration.threshold_overrides",
    )
    if not overrides and "temperature" not in calibration:
        raise ValueError(
            f"{source}.calibration requires a temperature or threshold overrides"
        )
    for field, value in overrides.items():
        if (
            field not in _FLOORS
            or not _is_finite_number(value)
            or not abstention[field] <= value <= 1
        ):
            raise ValueError(
                f"{source}.calibration.threshold_overrides.{field} must not weaken abstention floors"
            )


def _options(question: dict) -> list[str]:
    if question["type"] == "choice":
        return [option["value"] for option in question["choices"]]
    return [level["label"] for level in question["levels"]]


def _validate_expected(pack: dict, expected: object, source: str) -> None:
    expected = _object(expected, source)
    if expected.keys() != {question["name"] for question in pack["questions"]}:
        raise ValueError(f"{source} must specify exactly the pack's questions")
    for question in pack["questions"]:
        name = question["name"]
        value = expected[name]
        valid = (
            isinstance(value, bool)
            if question["type"] == "predicate"
            else value in _options(question)
        )
        if not valid:
            raise ValueError(
                f"{source}.{name} must be a declared value for that question"
            )


def _validate_prediction(
    pack: dict, prediction: object, source: str, *, replay: bool = False
) -> None:
    prediction = _object(prediction, source)
    _flags(prediction, source, "ood", "rare_class", "refusal")
    if not valid_cached_answers(
        prediction.get("answers"), pack["questions"], allow_legacy_predicate=True
    ):
        raise ValueError(
            f"{source}.answers must contain canonical answers for exactly the pack's questions"
        )

    if "suggestion" in prediction:
        suggestion = _object(prediction["suggestion"], f"{source}.suggestion")
        schema = pack["bounded_suggestion_schema"]
        text = suggestion.get("text")
        if (
            suggestion.keys() != {"action", "text"}
            or suggestion["action"] not in schema["allowed_actions"]
            or not _nonempty_text(text)
            or len(text) > schema["max_text_length"]
        ):
            raise ValueError(
                f"{source}.suggestion must have an allowed action and non-empty bounded text"
            )

    if "usage" in prediction:
        usage = _object(prediction["usage"], f"{source}.usage")
        if (
            usage.keys() - _USAGE_FIELDS
            or (replay and not {"input_tokens", "output_tokens"} <= usage.keys())
            or any(type(count) is not int or count < 0 for count in usage.values())
        ):
            raise ValueError(
                f"{source}.usage must contain nonnegative integer token counts"
            )
        if (
            replay
            and usage.get("cached_tokens", 0) + usage.get("cache_write_tokens", 0)
            > usage["input_tokens"]
        ):
            raise ValueError(f"{source}.usage cache token subsets exceed input_tokens")
    if "elapsed_ms" in prediction:
        elapsed = prediction["elapsed_ms"]
        if not _is_finite_number(elapsed) or elapsed < 0:
            raise ValueError(f"{source}.elapsed_ms must be finite and nonnegative")


def validate_records(pack: dict, records: list[dict]) -> None:
    """Validate batch identities, JSON states, and any attached labels and replay predictions."""
    if not isinstance(records, list) or not records:
        raise ValueError("records must be a non-empty array")
    ids = set()
    for i, record in enumerate(records):
        source = f"records[{i}]"
        record = _object(record, source)
        identifier = record.get("id")
        if not _nonempty_text(identifier) or identifier in ids:
            raise ValueError(f"{source}.id must be non-empty and unique")
        ids.add(identifier)
        if "state" not in record:
            raise ValueError(f"{source}.state is required")
        _json_value(record["state"], f"{source}.state")
        if "privacy_scope" in record and record["privacy_scope"] not in _PRIVACY:
            raise ValueError(f"{source}.privacy_scope must be local_only or cloud_safe")
        _flags(record, source, "expected_abstain", "ood", "rare_class", "local_only")
        if "stratum" in record and not _nonempty_text(record["stratum"]):
            raise ValueError(f"{source}.stratum must be non-empty text")
        if "expected" in record:
            _validate_expected(pack, record["expected"], f"{source}.expected")
        for tier in ("tier1", "tier2"):
            if tier in record:
                _validate_prediction(
                    pack, record[tier], f"{source}.{tier}", replay=True
                )


def pack_fixtures(pack: dict) -> list[dict]:
    """Return verified fixtures in positive-then-hard-negative order."""
    return pack["positive_fixtures"] + pack["hard_negative_fixtures"]


def _validate_pack(pack: object, source: str) -> list[dict]:
    pack = _object(pack, source)
    if pack.get("schema_version") != _VERSION:
        raise ValueError(f"{source}.schema_version must be {_VERSION}")
    for field in ("pack_id", "domain", "owner_surface"):
        if not _nonempty_text(pack.get(field)):
            raise ValueError(f"{source}.{field} must be non-empty text")
    if pack.get("privacy_scope") not in _PRIVACY:
        raise ValueError(f"{source}.privacy_scope must be local_only or cloud_safe")
    _flags(pack, source, "local_only")
    if pack.get("authority_mode") != "advisory_only":
        raise ValueError(f"{source}.authority_mode must be advisory_only")
    by_name = _questions(pack, source)
    routing = pack.get("routing_question")
    if (
        not isinstance(routing, str)
        or by_name.get(routing, {}).get("type") != "predicate"
    ):
        raise ValueError(f"{source}.routing_question must name a predicate")
    for name, question in by_name.items():
        if not _nonempty_text(name) or not _nonempty_text(question["instructions"]):
            raise ValueError(
                f"{source}.{name} needs non-empty question name and instructions"
            )
        for field in ("choices", "levels"):
            if field not in question:
                continue
            kind = "choice" if field == "choices" else "score"
            if question["type"] != kind:
                raise ValueError(
                    f"{source}.{name}.{field} is not valid for this question type"
                )
            for option in question[field]:
                key = "value" if kind == "choice" else "label"
                if not _nonempty_text(option[key]) or not isinstance(
                    option.get("description", ""), str
                ):
                    raise ValueError(
                        f"{source}.{name}.{field} needs non-empty labels and string descriptions"
                    )
    _validate_calibration(pack, source)

    schema = _object(
        pack.get("bounded_suggestion_schema"), f"{source}.bounded_suggestion_schema"
    )
    actions, max_length = schema.get("allowed_actions"), schema.get("max_text_length")
    if (
        schema.keys() != {"allowed_actions", "max_text_length"}
        or not isinstance(actions, list)
        or not actions
        or not all(_nonempty_text(action) for action in actions)
        or len(set(actions)) != len(actions)
        or type(max_length) is not int
        or max_length <= 0
    ):
        raise ValueError(
            f"{source}.bounded_suggestion_schema needs a distinct action enum and positive text limit"
        )

    for field in ("positive_fixtures", "hard_negative_fixtures"):
        split = pack.get(field)
        if not isinstance(split, list) or not split:
            raise ValueError(f"{source}.{field} must be a non-empty array")
    records = pack_fixtures(pack)
    validate_records(pack, records)
    for field, positive in (
        ("positive_fixtures", True),
        ("hard_negative_fixtures", False),
    ):
        for fixture in pack[field]:
            if (
                not {"expected", "tier1", "tier2"} <= fixture.keys()
                or fixture["expected"][routing] is not positive
            ):
                raise ValueError(
                    f"{source}.{field} fixture {fixture['id']!r} requires both tiers and the split's label"
                )
    return records


def load_pack(ref: str | Path) -> dict:
    """Load a verified pack by shipped ID or file path."""
    path = Path(ref)
    if isinstance(ref, str) and path.name == ref and not path.suffix:
        path = PACK_DIR / f"{ref}.json"
    pack = _JSON.decode(path.read_text(encoding="utf-8"))
    _validate_pack(pack, str(path))
    return pack


def _marked_local(value: object) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if (
                "privacy_scope" in item
                and item["privacy_scope"] not in ("cloud_safe", "cloud-safe")
            ) or item.get("local_only", False) is not False:
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            text = item.lstrip().lstrip("\ufeff").lstrip()
            if not text.startswith(("{", "[")):
                continue
            try:
                pending.append(_JSON.decode(text))
            except json.JSONDecodeError:
                pass  # Text that resembles JSON but does not encode a record is ordinary text.
    return False


def enforce_privacy(
    rubric: dict, records: Iterable[object], base_url: str | None
) -> None:
    """Reject local-only batches unless replaying offline or using a direct loopback HTTP(S) endpoint."""
    if base_url is None or _direct_loopback(base_url):
        return
    inputs = {
        field: rubric[field]
        for field in ("privacy_scope", "local_only", "questions")
        if field in rubric
    }
    if _marked_local(inputs) or any(_marked_local(record) for record in records):
        raise ValueError("local_only data require a direct loopback HTTP(S) endpoint")


def _temperature_scaled_confidence(probability: float, temperature: float) -> float:
    complement = 1 - probability
    top, runner_up = (
        (probability, complement) if probability >= 0.5 else (complement, probability)
    )
    if temperature == 1 or runner_up == 0:
        return top
    # Subtract the largest log-probability before exponentiating to keep normalization stable.
    mass = math.exp((math.log(runner_up) - math.log(top)) / temperature)
    return 1 / (1 + mass)


def _abstain(reason: str) -> dict:
    return {
        "label": None,
        "confidence": None,
        "margin": None,
        "reason": reason,
        "answers": {},
        "suggestion": None,
    }


def assess_prediction(
    pack: dict, record: dict, prediction: dict, *, use_input_ood: bool = True
) -> dict:
    """Apply a validated pack's threshold to its routing predicate, not to auxiliary heads."""
    assessment = _assess_prediction(
        pack, record, prediction, use_input_ood=use_input_ood
    )
    if isinstance(prediction, dict) and "advisory_capabilities" in prediction:
        assessment["advisory_capabilities"] = prediction["advisory_capabilities"]
    return assessment


def _assess_prediction(
    pack: dict, record: dict, prediction: dict, *, use_input_ood: bool
) -> dict:
    if pack.get("authority_mode") != "advisory_only":
        raise ValueError("pack.authority_mode must be advisory_only")
    try:
        _validate_prediction(pack, prediction, "prediction")
    except ValueError:
        return _abstain("invalid_prediction")
    raw = prediction["answers"]
    if prediction.get("refusal") is True or any(
        is_refusal(answer) for answer in raw.values()
    ):
        return _abstain("refusal")
    if (use_input_ood and record.get("ood") is True) or prediction.get("ood") is True:
        return _abstain("ood")

    routing = raw[pack["routing_question"]]
    probability = routing.get("probability")
    if probability is None:
        return _abstain("missing_probabilities")
    confidence = _temperature_scaled_confidence(
        probability, pack["calibration"].get("temperature", 1)
    )
    margin = 2 * confidence - 1
    min_confidence, min_margin = _thresholds(pack)
    reason = None
    answers = {}
    for question in pack["questions"]:
        name, kind = question["name"], question["type"]
        answer = raw[name]
        value = answer["top_label"] if kind == "score" else answer["value"]
        answers[name] = value
        if kind == "predicate":
            if "probability" not in answer:
                reason = "missing_probabilities"
        else:
            probs = answer["probabilities"]
            if len(probs) != len(question["choices" if kind == "choice" else "levels"]):
                reason = "missing_probabilities"
            elif not math.isclose(math.fsum(probs.values()), 1, abs_tol=0.01) or probs[
                value
            ] != max(probs.values()):
                return _abstain("invalid_prediction")
    if reason is None:
        if confidence < min_confidence:
            reason = "low_confidence"
        elif confidence < (1 + min_margin) / 2:
            reason = "low_margin"
    if reason is not None:
        return {**_abstain(reason), "confidence": confidence, "margin": margin}
    return {
        "label": routing["value"],
        "confidence": confidence,
        "margin": margin,
        "reason": None,
        "answers": answers,
        "suggestion": prediction.get("suggestion"),
    }


def _fixture_routing(
    first: dict, second: dict, *, rare: bool, expected: bool, expected_abstain: bool
) -> tuple[dict, dict]:
    escalation = escalation_reason(first, rare=rare)
    tier1 = {
        **first,
        "escalation_reason": escalation,
        "passed": (escalation in _ABSTENTIONS or escalation == "rare_class")
        if escalation is not None
        else not expected_abstain and first["label"] is expected,
    }

    def check(label: bool | None, reason: str | None) -> dict:
        if expected_abstain:
            passed = label is None and reason in _ABSTENTIONS
        else:
            # A genuine tier conflict may safely defer to the user, but cannot decide for the wrong label.
            passed = label is expected or (
                label is None and reason == "decisive_conflict"
            )
        return {"label": label, "reason": reason, "passed": passed}

    adaptive = check(
        *route_prediction(first, second if escalation is not None else None, False)
    )
    if escalation is None and first["label"] is False:
        # Prove both branches for each eligible rejection; no seed can hide a bad fixture.
        audited = check(*route_prediction(first, second, True))
        adaptive["negative_audit"] = audited
        adaptive["passed"] = adaptive["passed"] and audited["passed"]
    return tier1, adaptive


def evaluate_pack(
    pack: dict,
    *,
    scorer: Callable[[dict], dict] | None = None,
    base_url: str | None = None,
) -> dict:
    """Check Tier-1 screening, exact Tier-2 outcomes and ECE, and both adaptive rejection paths."""
    fixtures = _validate_pack(pack, "pack")
    if scorer is not None:
        enforce_privacy(pack, fixtures, base_url if base_url is not None else "")
    provenance = "synthetic_replay" if scorer is None else "endpoint"
    bins = [[0, 0.0, 0] for _ in range(10)]
    results = []
    routing_name = pack["routing_question"]
    for fixture in fixtures:
        first = assess_prediction(pack, fixture, fixture["tier1"], use_input_ood=False)
        try:
            prediction = fixture["tier2"] if scorer is None else scorer(fixture)
        except ModelRefusal:
            assessment = _abstain("refusal")
        else:
            # Fixture annotations cannot substitute for an independent prediction or refusal.
            assessment = assess_prediction(
                pack, fixture, prediction, use_input_ood=False
            )
        expected = fixture["expected"]
        expected_abstain = fixture.get("expected_abstain", False)
        tier2_passed = (
            assessment["reason"] in _ABSTENTIONS
            if expected_abstain
            else assessment["label"] is not None and assessment["answers"] == expected
        )
        tier1, adaptive = _fixture_routing(
            first,
            assessment,
            rare=fixture.get("rare_class") is True
            or fixture["tier1"].get("rare_class") is True,
            expected=expected[routing_name],
            expected_abstain=expected_abstain,
        )
        confidence = assessment["confidence"]
        if confidence is not None:
            bucket = bins[min(9, int(confidence * 10))]
            bucket[0] += 1
            bucket[1] += confidence
            bucket[2] += (
                prediction["answers"][routing_name]["value"] is expected[routing_name]
            )
        results.append(
            {
                "id": fixture["id"],
                "expected": expected,
                "expected_abstain": expected_abstain,
                "passed": tier1["passed"] and tier2_passed and adaptive["passed"],
                "tier1": tier1,
                "tier2_passed": tier2_passed,
                "adaptive": adaptive,
                **assessment,
            }
        )

    samples = sum(count for count, _, _ in bins)
    ece = (
        math.fsum(abs(mass - correct) for _, mass, correct in bins) / samples
        if samples
        else None
    )
    cap = pack["calibration"]["expected_ece_max"]
    calibrated = ece is not None and ece <= cap
    passed_count = sum(result["passed"] for result in results)
    return {
        "pack_id": pack["pack_id"],
        "authority_mode": "advisory_only",
        "provenance": provenance,
        "passed": calibrated and passed_count == len(results),
        "fixtures": results,
        "fixture_count": len(results),
        "fixtures_passed": passed_count,
        "calibration": {
            "provenance": provenance,
            "samples": samples,
            "ece": ece,
            "expected_ece_max": cap,
            "passed": calibrated,
        },
    }
