"""Discover cohort inputs and assign usage files to their source roots."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..history.usage import usage_files


@dataclass(slots=True)
class CohortInputs:
    label: str = "cohort"
    manifest: dict = field(default_factory=dict)
    manifest_path: Path | None = None
    omp_roots: list[Path] = field(default_factory=list)
    pi_roots: list[Path] = field(default_factory=list)
    claude_roots: list[Path] = field(default_factory=list)
    codex_roots: list[Path] = field(default_factory=list)
    agy_roots: list[Path] = field(default_factory=list)
    gdd_ledgers: list[Path] = field(default_factory=list)
    gdd_runs: list[Path] = field(default_factory=list)
    outcomes_paths: list[Path] = field(default_factory=list)
    data_origin: str | None = None
    fixture_paths: list[Path] = field(default_factory=list)
    unsupported_roots: list[Path] = field(default_factory=list)


def read_manifest(path: Path | None) -> dict:
    if path is None:
        return {}
    if not path.is_file():
        raise FileNotFoundError(f"cohort manifest not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path}: invalid manifest JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: manifest must be a JSON object")
    origin = raw.get("data_origin")
    if origin is not None and origin not in ("measured", "synthetic"):
        raise ValueError(
            f"{path}: data_origin must be 'measured' or 'synthetic', got {origin!r}"
        )
    for key in ("name", "task_scope", "baseline", "model_profile", "quality_bar"):
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(
                f"{path}: '{key}' must be a non-empty string when provided"
            )
    return raw


def discover_cohort(path: Path, *, label: str | None = None) -> CohortInputs:
    root = path.expanduser()
    if not root.is_dir():
        raise ValueError(f"cohort directory not found: {root}")
    manifest_path = root / "mirror-fixture.json"
    manifest = read_manifest(manifest_path if manifest_path.is_file() else None)
    inputs = CohortInputs(
        label=label
        or (
            manifest.get("name") if isinstance(manifest.get("name"), str) else root.name
        ),
        manifest=manifest,
        manifest_path=manifest_path if manifest_path.is_file() else None,
        fixture_paths=[root],
    )

    def find_dir(*names: str) -> Path | None:
        for name in names:
            for base in (root, root / "logs"):
                candidate = base / name
                if candidate.is_dir():
                    return candidate
        return None

    def find_file(*names: str) -> Path | None:
        for name in names:
            for base in (root, root / "logs"):
                candidate = base / name
                if candidate.is_file():
                    return candidate
        return None

    for attr, names in (
        ("omp_roots", ("omp",)),
        ("pi_roots", ("pi",)),
        ("claude_roots", ("claude",)),
        ("codex_roots", ("codex",)),
        ("agy_roots", ("agy",)),
        ("gdd_runs", ("gdd-runs", "gdd/runs")),
    ):
        found = find_dir(*names)
        if found is not None:
            getattr(inputs, attr).append(found)
    # Cursor usage logs have no sourced on-disk format: report the directory, never parse it.
    cursor = find_dir("cursor")
    if cursor is not None:
        inputs.unsupported_roots.append(cursor)
    ledger = find_file("ledger.tsv", "gdd/ledger.tsv")
    if ledger is not None:
        inputs.gdd_ledgers.append(ledger)
    outcomes = find_file("outcomes.jsonl", "outcomes/outcomes.jsonl")
    if outcomes is not None:
        inputs.outcomes_paths.append(outcomes)
    return inputs


def claim_usage_files(
    inputs: CohortInputs,
) -> dict[str, dict[Path, list[tuple[Path, Path]]]]:
    sources = {
        "omp": inputs.omp_roots,
        "pi": inputs.pi_roots,
        "agy": inputs.agy_roots,
        "claude": inputs.claude_roots,
        "codex": inputs.codex_roots,
        "gdd-runs": inputs.gdd_runs,
        # An unsupported root claims its files, so an enclosing supported root never parses them.
        "unsupported": inputs.unsupported_roots,
    }
    files: dict[str, dict[Path, list[tuple[Path, Path]]]] = {
        source: {path.expanduser().resolve(): [] for path in roots}
        for source, roots in sources.items()
    }
    roots = [(root, source) for source, by_root in files.items() for root in by_root]
    seen: set[Path] = set()
    merged: set[tuple[str, Path]] = set()
    # The deepest root claims its files first; equal-depth ties keep source order.
    for root, source in sorted(roots, key=lambda entry: -len(entry[0].parts)):
        by_root = files[source]
        # Keep same-source paths relative to their enclosing root so identically
        # named files in different directories remain distinct sessions.
        base = next((p for p in reversed(root.parents) if p in by_root), root)
        by_root[base].extend(usage_files(root, source, seen))
        if base != root:
            merged.add((source, base))
    for source, base in merged:
        files[source][base].sort()
    del files["unsupported"]
    return files


def fixture_path(inputs: CohortInputs) -> Path | None:
    for paths in (
        inputs.fixture_paths,
        inputs.omp_roots,
        inputs.pi_roots,
        inputs.claude_roots,
        inputs.codex_roots,
        inputs.agy_roots,
        inputs.gdd_runs,
        inputs.gdd_ledgers,
        inputs.outcomes_paths,
        (inputs.manifest_path,) if inputs.manifest_path is not None else (),
    ):
        for path in paths:
            for candidate in (
                path.expanduser().absolute(),
                path.expanduser().resolve(),
            ):
                parts = tuple(part.casefold() for part in candidate.parts)
                if any(
                    one == "tests" and two == "fixtures"
                    for one, two in zip(parts, parts[1:])
                ):
                    return path
    return None
