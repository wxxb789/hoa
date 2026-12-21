"""CLI registration for ``hoa mirror analyze|compare``."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import tracemalloc
from pathlib import Path

from .analyze import CohortInputs, build_analysis, discover_cohort
from .compare import compare_cohorts
from .invariants import validate_analysis_report, validate_compare_report
from .paths import resolve_artifacts_dir
from .rates import DEFAULT_RATES_PATH, RATES_ENV, load_rate_table, resolve_rates_path
from .report import render_text_analysis, render_text_compare, write_html_bundle

IDLE_OVERHEAD = {
    "hooks_registered": 0,
    "background_services": 0,
    "prompt_tokens": 0,
    "model_requests": 0,
    "network_calls": 0,
    "note": (
        "Mirror is passive and CLI-invoked only; unused means not imported or run "
        "(zero hooks, services, prompt tokens, model requests, or network calls)."
    ),
}


def _measured(operation, turns_fn) -> tuple[dict, dict]:
    tracemalloc.start()
    started = time.perf_counter()
    try:
        value = operation()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    overhead = {
        "idle": dict(IDLE_OVERHEAD),
        "analysis": {
            "wall_ms": round(elapsed_ms, 3),
            "peak_memory_bytes": int(peak),
            "method": "tracemalloc.peak",
            "turns": int(turns_fn(value)),
        },
    }
    return value, overhead


def _rates_path(flag: str | None, cohort_roots: list[Path]) -> Path:
    if flag:
        return Path(flag)
    env_value = (os.environ.get(RATES_ENV) or "").strip()
    resolved = resolve_rates_path(None)
    if env_value or resolved != DEFAULT_RATES_PATH:
        return resolved
    for root in cohort_roots:
        candidate = root / "rates.json"
        if candidate.is_file():
            return candidate
    return resolved


def _outcome_paths(raw: list[Path] | None) -> list[Path]:
    paths: list[Path] = []
    for item in raw or ():
        if item.is_dir():
            paths.extend(sorted(p for p in item.glob("*.jsonl") if p.is_file()))
        else:
            paths.append(item)
    return paths


def _build_analyze_inputs(args: argparse.Namespace) -> tuple[CohortInputs, list[Path]]:
    cohort_roots: list[Path] = []
    if args.logs_root is not None:
        discovered = discover_cohort(args.logs_root)
        inputs = discovered
        cohort_roots.append(args.logs_root)
    else:
        inputs = CohortInputs(label="cohort")
    for attr, flag_values in (
        ("omp_roots", args.omp_root),
        ("pi_roots", args.pi_root),
        ("claude_roots", args.claude_root),
        ("codex_roots", args.codex_root),
        ("cursor_roots", args.cursor_root),
        ("agy_roots", args.agy_root),
        ("gdd_ledgers", args.gdd_ledger),
        ("gdd_runs", args.gdd_runs),
    ):
        for path in flag_values or ():
            getattr(inputs, attr).append(Path(path))
            cohort_roots.append(Path(path).parent)
    if args.outcomes:
        inputs.outcomes_paths.extend(_outcome_paths(args.outcomes))
    if args.manifest is not None:
        from .analyze import read_manifest

        manifest_path = Path(args.manifest)
        manifest = read_manifest(manifest_path)
        inputs.manifest.update(manifest)
        inputs.manifest_path = manifest_path
        cohort_roots.append(manifest_path.parent)
    if args.data_origin is not None:
        inputs.data_origin = args.data_origin
    has_inputs = any(
        (
            inputs.omp_roots,
            inputs.pi_roots,
            inputs.claude_roots,
            inputs.codex_roots,
            inputs.cursor_roots,
            inputs.agy_roots,
            inputs.gdd_ledgers,
            inputs.gdd_runs,
            inputs.outcomes_paths,
        )
    )
    if not has_inputs:
        raise ValueError(
            "no input logs/ledgers/outcomes specified; pass --logs-root or explicit --*-root/--gdd-ledger/--outcomes flags"
        )
    return inputs, cohort_roots


def _parse_weights(raw: str | None) -> dict[str, float] | None:
    if raw is None:
        return None
    weights: dict[str, float] = {}
    for item in raw.split(","):
        part = item.strip()
        if not part:
            continue
        key, sep, value = part.partition("=")
        key = key.strip().lower()
        if not sep or key not in ("tokens", "cost", "quality"):
            raise ValueError(
                f"invalid --weights entry {part!r}; expected tokens=<n>,cost=<n>,quality=<n>"
            )
        try:
            number = float(value.strip())
        except ValueError as exc:
            raise ValueError(f"invalid --weights value for {key!r}: {value!r}") from exc
        if not math.isfinite(number) or number < 0:
            raise ValueError(
                f"--weights {key} must be a finite non-negative number, got {value!r}"
            )
        weights[key] = number
    if not weights:
        raise ValueError("--weights must contain at least one key=value entry")
    if not any(value > 0 for value in weights.values()):
        raise ValueError("--weights must include at least one positive weight")
    return weights


def _validate_optional_nonnegative(name: str, value: float | None) -> None:
    if value is None:
        return
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite non-negative number, got {value!r}")


def _analyze(args: argparse.Namespace) -> int:
    inputs, cohort_roots = _build_analyze_inputs(args)
    table = load_rate_table(_rates_path(args.rates_file, cohort_roots))
    report, overhead = _measured(
        lambda: build_analysis(inputs, table),
        lambda value: value["summary"]["turns_total"],
    )
    report["overhead"] = overhead
    validate_analysis_report(report)
    if args.html:
        artifacts_root = resolve_artifacts_dir(
            bundle=args.bundle, flag=args.artifacts_dir
        )
        report["artifact"] = write_html_bundle(report, artifacts_root, args.bundle)
    if args.format == "text":
        sys.stdout.write(render_text_analysis(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


def _compare(args: argparse.Namespace) -> int:
    baseline = discover_cohort(Path(args.baseline), label="baseline")
    candidates = [
        discover_cohort(Path(path), label=f"candidate-{index}")
        for index, path in enumerate(args.candidate, start=1)
    ]
    cohort_roots = [Path(args.baseline), *(Path(path) for path in args.candidate)]
    table = load_rate_table(_rates_path(args.rates_file, cohort_roots))
    weights = _parse_weights(args.weights)
    _validate_optional_nonnegative("--budget-cap", args.budget_cap)
    _validate_optional_nonnegative("--min-quality-gain", args.min_quality_gain)
    if args.profile and "custom" in args.profile and weights is None:
        weights = {"tokens": 1.0, "cost": 1.0, "quality": 1.0}

    def operation() -> dict:
        return compare_cohorts(
            baseline,
            candidates,
            table,
            data_origin=args.data_origin,
            profiles=args.profile,
            weights=weights,
            budget_cap=args.budget_cap,
            min_quality_gain=args.min_quality_gain,
        )

    def total_turns(report: dict) -> int:
        cohort_summary = [
            report["cohorts"]["baseline"]["summary"]["turns_total"],
            *(
                analysis["summary"]["turns_total"]
                for analysis in report["cohorts"]["candidates"]
            ),
        ]
        return sum(cohort_summary)

    report, overhead = _measured(operation, total_turns)
    report["overhead"] = overhead
    validate_compare_report(report)
    if args.proposals_out:
        target = Path(args.proposals_out)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            for proposal in report["proposals"]:
                handle.write(
                    json.dumps(proposal, ensure_ascii=False, allow_nan=False) + "\n"
                )
    if args.html:
        artifacts_root = resolve_artifacts_dir(
            bundle=args.bundle, flag=args.artifacts_dir
        )
        report["artifact"] = write_html_bundle(report, artifacts_root, args.bundle)
    if args.format == "text":
        sys.stdout.write(render_text_compare(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


def _add_common_output_flags(
    parser: argparse.ArgumentParser, *, default_bundle: str
) -> None:
    parser.add_argument(
        "--rates-file",
        type=Path,
        help="pinned local rate table JSON (flag > HOA_MIRROR_RATES_FILE > hoa config > bundled empty)",
    )
    parser.add_argument(
        "--data-origin",
        choices=("measured", "synthetic"),
        help="assert or label data origin; conflicting synthetic->measured fails closed",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="output format (default: json)",
    )
    parser.add_argument(
        "--html",
        action="store_true",
        help="write a self-contained HTML bundle into <artifacts_dir>/<bundle>/",
    )
    parser.add_argument(
        "--bundle",
        default=default_bundle,
        help=f"artifact bundle folder name (default: {default_bundle})",
    )
    parser.add_argument(
        "--artifacts-dir",
        help="override resolved artifacts_dir (must be outside the git working tree)",
    )


def register(subparsers: argparse._SubParsersAction) -> None:
    mirror = subparsers.add_parser(
        "mirror",
        help="passive local cost-quality attribution, comparison, frontier, and reflection proposals",
    )
    commands = mirror.add_subparsers(dest="command", required=True)

    analyze = commands.add_parser(
        "analyze",
        help="parse local logs/ledgers/outcomes and attribute cost, coverage, and outcomes",
    )
    analyze.add_argument(
        "--logs-root",
        type=Path,
        help="cohort directory with omp/pi/claude/codex/cursor/agy/ledger/gdd-runs/outcomes",
    )
    analyze.add_argument(
        "--omp-root", type=Path, action="append", help="OMP sessions root (repeatable)"
    )
    analyze.add_argument(
        "--pi-root", type=Path, action="append", help="Pi sessions root (repeatable)"
    )
    analyze.add_argument(
        "--claude-root",
        type=Path,
        action="append",
        help="Claude Code projects root (repeatable)",
    )
    analyze.add_argument(
        "--codex-root",
        type=Path,
        action="append",
        help="Codex rollout/SQLite root (repeatable)",
    )
    analyze.add_argument(
        "--cursor-root",
        type=Path,
        action="append",
        help="Cursor usage root (repeatable)",
    )
    analyze.add_argument(
        "--agy-root",
        type=Path,
        action="append",
        help="AGY transcript root (repeatable)",
    )
    analyze.add_argument(
        "--gdd-ledger",
        type=Path,
        action="append",
        help="GDD ledger.tsv path (repeatable)",
    )
    analyze.add_argument(
        "--gdd-runs",
        type=Path,
        action="append",
        help="GDD run state.json root (repeatable)",
    )
    analyze.add_argument(
        "--outcomes",
        type=Path,
        action="append",
        help="verified outcomes JSONL file or directory (repeatable)",
    )
    analyze.add_argument(
        "--manifest", type=Path, help="cohort metadata JSON (mirror-fixture.json)"
    )
    _add_common_output_flags(analyze, default_bundle="mirror-analyze")
    analyze.set_defaults(func=_analyze)

    compare = commands.add_parser(
        "compare",
        help="compare baseline and candidate cohorts with frontier, profiles, and proposals",
    )
    compare.add_argument(
        "--baseline", required=True, type=Path, help="baseline cohort directory"
    )
    compare.add_argument(
        "--candidate",
        required=True,
        type=Path,
        action="append",
        help="candidate cohort directory (repeatable)",
    )
    compare.add_argument(
        "--profile",
        action="append",
        choices=("balanced", "strict-quality", "budget-capped", "custom"),
        help="preference/budget profile(s) to emit (default: all three standard profiles; custom when weights given)",
    )
    compare.add_argument(
        "--weights", help="custom weights tokens=<n>,cost=<n>,quality=<n>"
    )
    compare.add_argument(
        "--budget-cap",
        type=float,
        help="USD budget cap for budget-capped/custom profiles",
    )
    compare.add_argument(
        "--min-quality-gain",
        type=float,
        default=0.0,
        help="minimum verified-outcome gain for custom profile",
    )
    compare.add_argument(
        "--proposals-out",
        type=Path,
        help="write hoa.proposal.v1 JSONL to this explicit path",
    )
    _add_common_output_flags(compare, default_bundle="mirror-compare")
    compare.set_defaults(func=_compare)
