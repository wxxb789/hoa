import json
import math


class ModelRefusal(ValueError):
    def __init__(self, message: str, *, payload: dict | None = None):
        super().__init__(message)
        self.payload = payload


_REFUSAL_VALUES = {"refusal", "model_refusal", "content_filter"}
# Gemini Decisions rejects blocked input with these HTTP 400 error codes.
_BLOCK_VALUES = {
    "safety",
    "prohibited_content",
    "blocklist",
    "image_safety",
    "content_blocked",
}


def is_refusal(obj: object) -> bool:
    if isinstance(obj, dict):
        return any(
            is_refusal(obj.get(key))
            for key in ("type", "code", "reason", "block_reason")
        )
    return isinstance(obj, str) and obj in _REFUSAL_VALUES


def is_blocked_error(obj: object) -> bool:
    if isinstance(obj, dict):
        return any(is_blocked_error(obj.get(key)) for key in ("type", "code", "reason"))
    return isinstance(obj, str) and obj in _BLOCK_VALUES


def _check_payload(payload: dict, source: str) -> None:
    if not isinstance(payload, dict):
        raise ValueError(f"{source} response is not a JSON object")
    error = payload.get("error")
    if is_refusal(payload) or is_refusal(error):
        raise ModelRefusal("model_refusal")
    if error:
        raise ValueError(f"{source} endpoint returned an error payload")


def _number(value: object, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"expected a number in [0, {maximum}]") from exc
    if (
        isinstance(value, bool)
        or not math.isfinite(number)
        or not 0 <= number <= maximum
    ):
        raise ValueError(f"expected a number in [0, {maximum}]")
    return number


def _probabilities(answer: dict, key: str, allowed: set[str]) -> dict[str, float]:
    probabilities = {}
    entries = answer.get("probabilities", [])
    if not isinstance(entries, list):
        raise ValueError("probabilities must be an array")
    for entry in entries:
        label = entry.get(key) if isinstance(entry, dict) else None
        if not isinstance(label, str) or label not in allowed or label in probabilities:
            raise ValueError("probabilities contain invalid or duplicate labels")
        probabilities[label] = _number(entry.get("probability"), 1)
    if probabilities and not any(probabilities.values()):
        raise ValueError("probabilities have no mass")
    return probabilities


def _decision_answer(question: dict, answer: dict) -> dict:
    if is_refusal(answer):
        return {"type": "refusal", "value": None}
    kind = question["type"]
    if answer.get("type", kind) != kind:
        raise ValueError(f"answer type does not match question {question['name']!r}")
    if kind == "predicate":
        prob = _number(answer.get("probability"), 1)
        return {"type": kind, "value": prob >= 0.5, "probability": prob}
    confidence = _number(answer.get("confidence", 0), 1)
    if kind == "choice":
        options = {choice["value"] for choice in question["choices"]}
        value = answer.get("choice")
        if not isinstance(value, str) or value not in options:
            raise ValueError(f"invalid choice for question {question['name']!r}")
        return {
            "type": kind,
            "value": value,
            "confidence": confidence,
            "probabilities": _probabilities(answer, "value", options),
        }
    if kind == "score":
        levels = question["levels"]
        probs = _probabilities(answer, "label", {level["label"] for level in levels})
        return {
            "type": kind,
            "value": _number(answer.get("score"), len(levels) - 1),
            "top_label": max(probs, key=probs.get, default=None),
            "confidence": confidence,
            "probabilities": probs,
        }
    raise ValueError(f"unsupported question type {kind!r}")


def parse_decisions_response(payload: dict, questions: list[dict]) -> dict[str, dict]:
    _check_payload(payload, "decisions")
    raw = payload.get("answers")
    if not isinstance(raw, list) or len(raw) != len(questions):
        actual = len(raw) if isinstance(raw, list) else "no answer array"
        raise ValueError(f"expected {len(questions)} answers, got {actual}")
    if not all(isinstance(answer, dict) for answer in raw):
        raise ValueError("each decision answer must be an object")
    names = [question["name"] for question in questions]
    if any("name" in answer for answer in raw):
        named = {}
        for name, answer in zip(names, raw, strict=True):
            answer_name = answer.get("name", name if is_refusal(answer) else None)
            if not isinstance(answer_name, str) or answer_name in named:
                raise ValueError(
                    "decision answers must have unique question names or be positional"
                )
            named[answer_name] = answer
        if named.keys() != set(names):
            raise ValueError("decision answer names do not match questions")
        raw = [named[name] for name in names]
    return {
        name: _decision_answer(question, answer)
        for name, question, answer in zip(names, questions, raw, strict=True)
    }


_NAMED_TYPES = {"predicate": "noul", "choice": "choice", "score": "score"}


def _probability_entries(
    raw: object, allowed: list[str], name: str
) -> dict[str, float]:
    if not isinstance(raw, dict):
        raise ValueError(f"probabilities for question {name!r} must be an object")
    probabilities = {}
    for label, value in raw.items():
        if label not in allowed:
            raise ValueError(
                f"probabilities for question {name!r} contain an invalid label"
            )
        probabilities[label] = _number(value, 1)
    return probabilities


def _named_answer(question: dict, answer: dict) -> dict:
    if is_refusal(answer):
        return {"type": "refusal", "value": None}
    kind, name = question["type"], question["name"]
    expected = _NAMED_TYPES[kind]
    if answer.get("type", expected) != expected:
        raise ValueError(f"answer type does not match question {name!r}")
    if kind == "predicate":
        probability = _number(answer.get("noul"), 1)
        return {"type": kind, "value": probability >= 0.5, "probability": probability}
    confidence = _number(answer.get("confidence", 0), 1)
    if kind == "choice":
        options = [choice["value"] for choice in question["choices"]]
        value = answer.get("choice")
        if not isinstance(value, str) or value not in options:
            raise ValueError(f"invalid choice for question {name!r}")
        return {
            "type": kind,
            "value": value,
            "confidence": confidence,
            "probabilities": _probability_entries(
                answer.get("probabilities"), options, name
            ),
        }
    levels = question["levels"]
    probabilities = _probability_entries(
        answer.get("probabilities"), [str(index) for index in range(len(levels))], name
    )
    labeled = {
        levels[int(index)]["label"]: probability
        for index, probability in probabilities.items()
    }
    return {
        "type": kind,
        "value": _number(answer.get("score"), len(levels) - 1),
        "top_label": max(labeled, key=labeled.get, default=None),
        "confidence": confidence,
        "probabilities": labeled,
    }


def parse_named_answers(
    payload: dict, questions: list[dict], source: str
) -> dict[str, dict]:
    """Parse a Gemini Decisions or TypeSafe System One answer map into canonical answers."""
    _check_payload(payload, source)
    raw = payload.get("answers")
    if not isinstance(raw, dict):
        raise ValueError(
            f"{source} response answers must be an object keyed by question name"
        )
    names = {question["name"] for question in questions}
    if set(raw) != names:
        raise ValueError(f"{source} answer names do not match questions")
    for answer in raw.values():
        if not isinstance(answer, dict):
            raise ValueError(f"each {source} answer must be an object")
    return {
        question["name"]: _named_answer(question, raw[question["name"]])
        for question in questions
    }


def parse_advisory_metadata(payload: dict) -> dict:
    """Extract optional pack extensions without weakening the canonical answer schema."""
    fields = ("ood", "rare_class", "suggestion")
    answers = payload.get("answers")
    if isinstance(answers, dict):
        answers = answers.values()
    elif not isinstance(answers, list):
        answers = ()
    result = {}
    for owner in (payload, *answers):
        if not isinstance(owner, dict):
            continue
        for part in (owner, owner.get("metadata"), owner.get("raw")):
            if not isinstance(part, dict):
                continue
            for field in fields:
                if field not in part:
                    continue
                value = part[field]
                if field in result and (
                    type(result[field]) is not type(value) or result[field] != value
                ):
                    raise ValueError(
                        f"conflicting decision response metadata for {field}"
                    )
                result[field] = value
    result["advisory_capabilities"] = {
        field: "reported" if field in result else "not_reported" for field in fields
    }
    return result


def _chat_answer(question: dict, value: object) -> dict:
    kind, name = question["type"], question["name"]
    if isinstance(value, dict) and is_refusal(value):
        return {"type": "refusal", "value": None}
    if kind == "predicate":
        if not isinstance(value, bool):
            raise ValueError(f"chat answer for {name!r} must be a boolean")
        return {"type": kind, "value": value, "probability": float(value)}
    if kind == "choice":
        if value not in [option["value"] for option in question["choices"]]:
            raise ValueError(f"invalid choice for question {name!r}")
        return {
            "type": kind,
            "value": value,
            "confidence": 1.0,
            "probabilities": {value: 1.0},
        }
    if kind == "score":
        levels = [level["label"] for level in question["levels"]]
        if isinstance(value, str) and value in levels:
            value = levels.index(value)
        if type(value) is not int or not 0 <= value < len(levels):
            raise ValueError(
                f"chat answer for {name!r} must be a valid level index or label"
            )
        return {
            "type": kind,
            "value": float(value),
            "top_label": levels[value],
            "confidence": 1.0,
            "probabilities": {levels[value]: 1.0},
        }
    raise ValueError(f"unsupported question type {kind!r}")


def parse_chat_response(payload: dict, questions: list[dict]) -> dict[str, dict]:
    _check_payload(payload, "chat")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("chat response has no choices")
    first = choices[0]
    message = first.get("message")
    if is_refusal(first.get("finish_reason")) or (
        isinstance(message, dict) and message.get("refusal")
    ):
        raise ModelRefusal("model_refusal")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise ValueError("chat response has no message content")
    content = content.strip()
    if content.startswith("```"):
        lines = content.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines.pop()
        content = "\n".join(lines)
    try:
        obj = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("chat response content is not valid JSON") from exc
    _check_payload(obj, "chat content")
    if obj.keys() != {question["name"] for question in questions}:
        raise ValueError("chat answer names do not match questions")
    return {
        question["name"]: _chat_answer(question, obj[question["name"]])
        for question in questions
    }


def _canonical_number(value: object, maximum: int) -> bool:
    return type(value) in (int, float) and 0 <= value <= maximum


def _valid_cached_answer(
    question: dict, answer: object, allow_legacy_predicate: bool
) -> bool:
    if not isinstance(answer, dict) or "value" not in answer:
        return False
    kind, value = answer.get("type"), answer["value"]
    fields = answer.keys()
    if kind == "refusal":
        return fields == {"type", "value"} and value is None
    if kind != question["type"]:
        return False
    if kind == "predicate":
        if not isinstance(value, bool):
            return False
        if allow_legacy_predicate and fields == {"type", "value"}:
            return True
        probability = answer.get("probability")
        return (
            fields == {"type", "value", "probability"}
            and _canonical_number(probability, 1)
            and value == (probability >= 0.5)
        )

    expected = {"type", "value", "confidence", "probabilities"}
    if kind == "choice":
        allowed = {choice["value"] for choice in question["choices"]}
        if not isinstance(value, str) or value not in allowed:
            return False
    elif kind == "score":
        allowed = {level["label"] for level in question["levels"]}
        if not _canonical_number(value, len(question["levels"]) - 1):
            return False
        expected.add("top_label")
    else:
        return False
    probabilities = answer.get("probabilities")
    if (
        fields != expected
        or not _canonical_number(answer.get("confidence"), 1)
        or not isinstance(probabilities, dict)
        or not all(
            label in allowed and _canonical_number(probability, 1)
            for label, probability in probabilities.items()
        )
    ):
        return False
    return kind != "score" or answer["top_label"] == max(
        probabilities, key=probabilities.get, default=None
    )


def valid_cached_answers(
    answers: object, questions: list[dict], *, allow_legacy_predicate: bool
) -> bool:
    return (
        isinstance(answers, dict)
        and bool(answers)
        and answers.keys() == {question["name"] for question in questions}
        and all(
            _valid_cached_answer(
                question, answers[question["name"]], allow_legacy_predicate
            )
            for question in questions
        )
    )
