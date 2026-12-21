"""CLI registration for ``hoa mirror``."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .analyze import CohortInputs
    from .paths import BundlePaths

IDLE_OVERHEAD = {
    "hooks_registered": 0,
    "background_services": 0,
    "prompt_tokens": 0,
    "model_requests": 0,
    "network_calls": 0,
    "note": (
        "Mirror registers CLI arguments without loading its analysis implementation; "
        "it has no hooks, services, prompt tokens, model requests, or network calls."
    ),
}


def _measured(operation, turns_fn) -> tuple[dict, dict]:
    import time
    import tracemalloc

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
    import os

    from .rates import DEFAULT_RATES_PATH, RATES_ENV, resolve_rates_path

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
    from .analyze import CohortInputs, discover_cohort, read_manifest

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
        manifest_path = Path(args.manifest)
        manifest = read_manifest(manifest_path)
        discovered_origin = inputs.manifest.get("data_origin")
        explicit_origin = manifest.get("data_origin")
        if discovered_origin is not None:
            if explicit_origin is not None and explicit_origin != discovered_origin:
                raise ValueError(
                    f"conflicting data_origin: {inputs.manifest_path} declares {discovered_origin!r}, "
                    f"but --manifest {manifest_path} declares {explicit_origin!r}"
                )
            if explicit_origin is None:
                manifest.pop("data_origin", None)
        inputs.manifest.update(manifest)
        if inputs.manifest_path is not None:
            inputs.fixture_paths.append(inputs.manifest_path)
        inputs.fixture_paths.append(manifest_path)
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
    import math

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
    import math

    if value is None:
        return
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite non-negative number, got {value!r}")


def _input_files(cohorts: tuple[CohortInputs, ...], rates_path: Path) -> Iterator[Path]:
    yield rates_path.expanduser()
    for cohort in cohorts:
        if cohort.manifest_path is not None:
            yield cohort.manifest_path
        for path in cohort.fixture_paths:
            if path.is_dir():
                yield path / "rates.json"
            else:
                yield path
        yield from cohort.gdd_ledgers
        yield from cohort.outcomes_paths
        for root in (
            *cohort.omp_roots,
            *cohort.pi_roots,
            *cohort.claude_roots,
            *cohort.codex_roots,
            *cohort.cursor_roots,
            *cohort.agy_roots,
            *cohort.gdd_runs,
        ):
            yield from root.expanduser().rglob("*")
        # SQLite opens its database by realpath, including any sidecars next to it.
        for root in cohort.codex_roots:
            for name in ("state_5.sqlite", "state.sqlite"):
                db = (root.expanduser() / name).resolve()
                for suffix in ("-wal", "-shm", "-journal"):
                    yield db.with_name(db.name + suffix)


def _prepare_outputs(
    args: argparse.Namespace, cohorts: tuple[CohortInputs, ...], rates_path: Path
) -> tuple[Path | None, BundlePaths | None]:
    from .paths import resolve_bundle_paths, validate_output_paths

    outputs: dict[str, Path] = {}
    proposals = getattr(args, "proposals_out", None)
    if proposals is not None:
        proposals = proposals.expanduser().resolve()
        outputs["--proposals-out"] = proposals
    bundle = None
    if args.html:
        bundle = resolve_bundle_paths(bundle=args.bundle, flag=args.artifacts_dir)
        outputs["HTML output"] = bundle.html_path
        outputs["HTML backing JSON output"] = bundle.data_path
    validate_output_paths(outputs, _input_files(cohorts, rates_path))
    return proposals, bundle


def _analyze(args: argparse.Namespace) -> int:
    import json
    import sys

    from .analyze import build_analysis
    from .invariants import validate_analysis_report
    from .rates import load_rate_table

    inputs, cohort_roots = _build_analyze_inputs(args)
    rates_path = _rates_path(args.rates_file, cohort_roots)
    bundle = _prepare_outputs(args, (inputs,), rates_path)[1] if args.html else None
    table = load_rate_table(rates_path)
    report, overhead = _measured(
        lambda: build_analysis(inputs, table),
        lambda value: value["summary"]["turns_total"],
    )
    report["overhead"] = overhead
    validate_analysis_report(report)
    if bundle is not None:
        from .report import write_html_bundle

        report["artifact"] = write_html_bundle(report, bundle)
    if args.format == "text":
        from .report import render_text_analysis

        sys.stdout.write(render_text_analysis(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


def _compare(args: argparse.Namespace) -> int:
    import json
    import sys

    from .analyze import discover_cohort
    from .compare import compare_cohorts
    from .invariants import validate_compare_report
    from .rates import load_rate_table

    baseline = discover_cohort(Path(args.baseline), label="baseline")
    candidates = [
        discover_cohort(Path(path), label=f"candidate-{index}")
        for index, path in enumerate(args.candidate, start=1)
    ]
    cohort_roots = [Path(args.baseline), *(Path(path) for path in args.candidate)]
    rates_path = _rates_path(args.rates_file, cohort_roots)
    target, bundle = (None, None)
    if args.html or args.proposals_out is not None:
        target, bundle = _prepare_outputs(args, (baseline, *candidates), rates_path)
    table = load_rate_table(rates_path)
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
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            for proposal in report["proposals"]:
                handle.write(
                    json.dumps(proposal, ensure_ascii=False, allow_nan=False) + "\n"
                )
    if bundle is not None:
        from .report import write_html_bundle

        report["artifact"] = write_html_bundle(report, bundle)
    if args.format == "text":
        from .report import render_text_compare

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


def _profile(args: argparse.Namespace) -> int:
    from .profile_commands import run_profile

    return run_profile(args)


def _propose(args: argparse.Namespace) -> int:
    from .proposal_commands import run_proposal

    return run_proposal(args)


def _register_profile(commands: argparse._SubParsersAction) -> None:
    for name, help_text in (
        ("profile", "profile local context tax, cost, rework, and recurring evidence"),
        (
            "triage",
            "route observed work without advancing incomplete or owner-gated actions",
        ),
    ):
        parser = commands.add_parser(name, help=help_text)
        for flags, description in (
            (
                ("--session", "--sessions"),
                "session log, GDD run state, or observations JSON(L)",
            ),
            (("--gdd-ledger",), "GDD ledger.tsv"),
            (
                ("--review-receipt",),
                "GDD review receipt or review observations JSON(L)",
            ),
            (("--digest",), "mine digest incidents or observations JSON(L)"),
        ):
            parser.add_argument(
                *flags,
                type=Path,
                default=[],
                action="append",
                help=f"{description} (repeatable)",
            )
        parser.add_argument(
            "--data-origin",
            choices=("measured", "synthetic"),
            help="assert or label data origin; conflicting declarations are rejected",
        )
        parser.add_argument(
            "--rates-file", type=Path, help="pinned local rate table JSON"
        )
        parser.add_argument(
            "--json", action="store_true", help="emit the structured report to stdout"
        )
        parser.set_defaults(func=_profile)


def _register_propose(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        "propose",
        help="emit a skill proposal from a profiled signal and local replay examples",
    )
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument(
        "--signal", required=True, help="signal ID in proof.recurrence.signals"
    )
    parser.add_argument("--signal-kind", help="required when the signal ID is shared")
    parser.add_argument("--id", required=True, help="proposal ID (kebab-case)")
    parser.add_argument("--title", required=True)
    parser.add_argument("--rationale", required=True)
    parser.add_argument("--target-skill", help="user-owned skill name")
    parser.add_argument("--target-section", required=True)
    parser.add_argument(
        "--markdown",
        type=Path,
        required=True,
        help="local Markdown file with bounded rules or an action operand",
    )
    parser.add_argument(
        "--target-markdown", type=Path, help="exact old Markdown for replacement"
    )
    parser.add_argument(
        "--example", action="append", required=True, help="positive prompt (repeatable)"
    )
    parser.add_argument(
        "--hard-negative",
        action="append",
        required=True,
        help="out-of-scope prompt (repeatable)",
    )
    parser.add_argument(
        "--action",
        choices=("add", "replace", "remove", "retire", "promote_to_check"),
        default="add",
    )
    parser.set_defaults(func=_propose)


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
        help="write hoa.proposal.v1 JSONL to this explicit path (must not alias an input)",
    )
    _add_common_output_flags(compare, default_bundle="mirror-compare")
    compare.set_defaults(func=_compare)

    _register_profile(commands)
    _register_propose(commands)
