"""Read recurrence evidence from a passive Mirror profile for downstream consumers."""

import json
from pathlib import Path

PROFILE_SCHEMA = "hoa.mirror.profile.v1"


def _session_ids(value: object, location: str) -> set[str]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{location}: expected an array of non-empty session IDs")
    result = set(value)
    if len(result) != len(value):
        raise ValueError(f"{location}: session IDs must be unique")
    return result


def read_recurrence_profile(
    path: Path, signal: str, *, require_signal: bool = False
) -> dict:
    """Return the measured population and affected sessions; no population means no rate."""
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid profile JSON ({error})") from error
    if not isinstance(profile, dict) or profile.get("schema_version") != PROFILE_SCHEMA:
        raise ValueError(f"{path}: expected a {PROFILE_SCHEMA} record")
    origin = profile.get("data_origin")
    if origin not in ("measured", "synthetic"):
        raise ValueError(f"{path}: profile data_origin must be measured or synthetic")
    proof = profile.get("proof")
    recurrence = proof.get("recurrence") if isinstance(proof, dict) else None
    if not isinstance(recurrence, dict) or recurrence.get("unit") != "session":
        raise ValueError(f"{path}: proof.recurrence must declare a session population")
    population = _session_ids(
        recurrence.get("population"), f"{path}: recurrence population"
    )
    signals = recurrence.get("signals")
    if not isinstance(signals, dict):
        raise ValueError(f"{path}: expected an object at proof.recurrence.signals")
    sessions: set[str] = set()
    refs: list[dict] = []
    if signal in signals:
        entry = signals[signal]
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: recurrence signal {signal!r} must be an object")
        sessions = _session_ids(entry.get("sessions"), f"{path}: signal {signal!r}")
        if not sessions <= population:
            raise ValueError(
                f"{path}: signal {signal!r} refers to sessions outside the population"
            )
        evidence = entry.get("evidence_refs")
        if not isinstance(evidence, list) or any(
            not isinstance(ref, dict)
            or ref.keys() != {"source", "ref", "summary"}
            or not all(
                isinstance(value, str) and value.strip() for value in ref.values()
            )
            for ref in evidence
        ):
            raise ValueError(
                f"{path}: invalid evidence_refs for recurrence signal {signal!r}"
            )
        refs = evidence
    if require_signal and not (sessions and refs):
        raise ValueError(f"{path}: signal {signal!r} has no recurrence evidence")
    return {
        "data_origin": origin,
        "signal": signal,
        "unit": "session",
        "population": sorted(population),
        "sessions": sorted(sessions),
        "rate": len(sessions) / len(population) if population else None,
        "evidence_refs": refs,
        "source": str(path),
    }
