"""Read recurrence evidence from a passive Mirror profile for downstream consumers."""

import json
from pathlib import Path

PROFILE_SCHEMA = "hoa.mirror.profile.v1"
_NATIVE_DETECTORS = {
    ("correction", "native-correction:"): "correction",
    ("waste", "native-tool-retry:"): "tool_retry",
    ("waste", "native-assistant-retry:"): "assistant_retry",
}


def _unique_strings(value: object, location: str) -> set[str]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{location}: expected an array of non-empty strings")
    result = set(value)
    if len(result) != len(value):
        raise ValueError(f"{location}: values must be unique")
    return result


def _covered_sessions(value: object, population: set[str], location: str) -> set[str]:
    sessions = _unique_strings(value, location)
    if not sessions <= population:
        raise ValueError(f"{location}: refers to sessions outside the population")
    return sessions


def _evidence_refs(value: object, path: Path, signal: str, field: str) -> list[dict]:
    if not isinstance(value, list) or any(
        not isinstance(ref, dict)
        or ref.keys() != {"source", "ref", "summary"}
        or not all(isinstance(item, str) and item.strip() for item in ref.values())
        for ref in value
    ):
        raise ValueError(f"{path}: invalid {field} for recurrence signal {signal!r}")
    return value


def _detectors(
    rows: object, population: set[str], location: str
) -> dict[str, set[str]]:
    if not isinstance(rows, dict):
        raise ValueError(f"{location}: expected a detector coverage object")
    return {
        source: _covered_sessions(sessions, population, f"{location}.{source}")
        for source, sessions in rows.items()
    }


def _detection_coverage(
    recurrence: dict,
    entry: dict,
    population: set[str],
    path: Path,
    signal: str,
    signal_kind: str | None,
    expected: set[str] | None,
) -> tuple[set[str], bool, set[str]]:
    # Legacy profiles can identify positives for proposals, but never certify a rate.
    if "coverage" not in recurrence:
        return set(), False, set()
    coverage = recurrence["coverage"]
    root = f"{path}: proof.recurrence.coverage"
    if not isinstance(coverage, dict) or not isinstance(coverage.get("native"), dict):
        raise ValueError(f"{root}: expected structured and native detector coverage")
    structured = _detectors(
        coverage.get("structured"), population, f"{root}.structured"
    )
    incomplete_detectors = _detectors(
        coverage.get("incomplete_detectors", {}),
        population,
        f"{root}.incomplete_detectors",
    )
    location = f"{path}: recurrence signal {signal!r}"
    observed = _unique_strings(entry.get("detection_sources", []), location)
    digest = _covered_sessions(entry.get("digest_coverage", []), population, location)
    requested = observed | (expected or set())
    families = []
    detector = next(
        (
            name
            for (kind, prefix), name in _NATIVE_DETECTORS.items()
            if signal_kind == kind and signal.startswith(prefix)
        ),
        None,
    )
    incomplete = incomplete_detectors.get(detector, set()) if detector else set()
    if detector and requested - structured.keys() - {"digest"}:
        native = _detectors(
            coverage["native"].get(detector, {}),
            population,
            f"{root}.native.{detector}",
        )
        if native:
            families.append(native)
    if requested & structured.keys() or (
        requested and "digest" not in requested and not detector
    ):
        families.append(structured)
    if "digest" in requested:
        families.append({"digest": digest})

    # Different runtime adapters can cover the same native detector namespace.
    # Structured and scored-digest coverage, however, cannot substitute for one another.
    sources = {source for family in families for source, ids in family.items() if ids}
    comparable = (
        bool(sources)
        and observed <= sources
        and (expected is None or sources == expected)
        and all(set().union(*family.values()) == population for family in families)
    )
    return sources | observed, comparable, incomplete


def read_recurrence_profile(
    path: Path,
    signal: str,
    *,
    signal_kind: str | None = None,
    require_signal: bool = False,
    expected_sources: list[str] | None = None,
) -> dict:
    """Return confirmed hits, and a rate only for comparable, resolved coverage."""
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
    population = _unique_strings(
        recurrence.get("population"), f"{path}: recurrence population"
    )
    signals = recurrence.get("signals")
    if not isinstance(signals, dict):
        raise ValueError(f"{path}: expected an object at proof.recurrence.signals")
    kinds = signals.get(signal, {})
    if not isinstance(kinds, dict) or any(
        not isinstance(entry, dict) for entry in kinds.values()
    ):
        raise ValueError(
            f"{path}: expected recurrence entries by kind for signal {signal!r}; regenerate the profile"
        )
    if signal_kind is None:
        if len(kinds) > 1:
            raise ValueError(
                f"{path}: ambiguous signal ID {signal!r}; pass --signal-kind ({', '.join(sorted(kinds))})"
            )
        signal_kind = next(iter(kinds), None)
    sessions: set[str] = set()
    uncertain: set[str] = set()
    refs: list[dict] = []
    uncertain_refs: list[dict] = []
    identity = f"{signal_kind}:{signal}"
    entry = kinds.get(signal_kind)
    if entry is not None:
        location = f"{path}: signal {identity!r}"
        sessions = _covered_sessions(entry.get("sessions"), population, location)
        uncertain = _covered_sessions(
            entry.get("uncertain_sessions", []), population, location
        )
        refs = _evidence_refs(
            entry.get("evidence_refs"), path, identity, "evidence_refs"
        )
        uncertain_refs = _evidence_refs(
            entry.get("uncertain_evidence_refs", []),
            path,
            identity,
            "uncertain_evidence_refs",
        )
    if require_signal and not (sessions and refs):
        raise ValueError(f"{path}: signal {identity!r} has no recurrence evidence")
    expected = (
        None
        if expected_sources is None
        else _unique_strings(expected_sources, "expected_sources")
    )
    detectors, comparable, incomplete = _detection_coverage(
        recurrence, entry or {}, population, path, signal, signal_kind, expected
    )
    uncertain.update(incomplete - sessions)
    return {
        "data_origin": origin,
        "signal": signal,
        "signal_kind": signal_kind,
        "unit": "session",
        "population": sorted(population),
        "sessions": sorted(sessions),
        "uncertain_sessions": sorted(uncertain),
        "detection_sources": sorted(detectors),
        "rate": (
            len(sessions) / len(population)
            if population and comparable and not (uncertain or incomplete)
            else None
        ),
        "evidence_refs": refs,
        "uncertain_evidence_refs": uncertain_refs,
        "source": str(path),
    }
