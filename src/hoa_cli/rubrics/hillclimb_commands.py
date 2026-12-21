"""Register the rubric hillclimb command family."""

import argparse
import json
from functools import partial
from pathlib import Path

from hoa_cli.config import SUPPORTED_APIS, resolve_endpoint

from .hillclimb import evaluate_dataset, run_step, sample_unlabeled, stratified_split
from .hillclimb_data import read_strict_json, read_strict_jsonl


def _endpoint(args: argparse.Namespace):
    return resolve_endpoint(
        "rubric-tune",
        flag_base_url=args.base_url,
        flag_model=args.model,
        flag_api=args.api,
        flag_effort=args.effort,
        flag_workers=args.workers,
        flag_provider=args.provider,
        flag_max_rps=args.max_rps,
        fallback_prefixes=("HOA_RUBRIC_JUDGE",),
    )


def _emit(result: dict, status: int = 0) -> int:
    print(json.dumps(result, allow_nan=False))
    return status


def _split(args: argparse.Namespace) -> int:
    if args.strategy == "temporal-group":
        from .temporal import temporal_split

        return _emit(
            temporal_split(
                args.input,
                args.train_out,
                args.holdout_out,
                holdout_ratio=args.holdout_ratio,
                dev_out=args.dev_out,
                dev_ratio=args.dev_ratio,
                out_dir=args.out_dir,
            )
        )
    if args.dev_out is not None or args.dev_ratio is not None:
        raise ValueError("--dev-out and --dev-ratio require --strategy temporal-group")
    return _emit(
        stratified_split(
            args.input,
            args.train_out,
            args.holdout_out,
            holdout_ratio=args.holdout_ratio,
            seed=args.seed,
            out_dir=args.out_dir,
        )
    )


def _evaluate(args: argparse.Namespace) -> int:
    if args.strategy == "temporal-group":
        if args.train is None:
            raise ValueError("--strategy temporal-group requires --train")
    elif args.train is not None or args.dev is not None:
        raise ValueError("--train and --dev require --strategy temporal-group")
    result, status = evaluate_dataset(
        args.rubric,
        args.dataset,
        endpoint=partial(_endpoint, args),
        stage=args.stage,
        mode=args.mode,
        max_errors=args.max_errors,
        threshold=args.threshold,
        beta=args.beta,
        anchors=args.anchors,
        check_anchors=args.check_anchors,
        cache_dir=args.cache_dir,
        temporal_train=args.train,
        temporal_dev=args.dev,
        predictions_out=args.predictions_out,
    )
    return _emit(result, status)


def _step(args: argparse.Namespace) -> int:
    return _emit(
        run_step(
            args.baseline,
            args.candidate,
            args.train,
            args.best_out,
            args.ledger,
            endpoint=partial(_endpoint, args),
            stage=args.stage,
            baseline_stage=args.baseline_stage,
            candidate_stage=args.candidate_stage,
            threshold=args.threshold,
            beta=args.beta,
            anchors=args.anchors,
            check_anchors=args.check_anchors,
            out_dir=args.out_dir,
            note=args.note,
            cache_dir=args.cache_dir,
        )
    )


def _sample(args: argparse.Namespace) -> int:
    return _emit(
        sample_unlabeled(
            args.baseline,
            args.candidate,
            args.pool,
            endpoint=partial(_endpoint, args),
            stage=args.stage,
            baseline_stage=args.baseline_stage,
            candidate_stage=args.candidate_stage,
            threshold=args.threshold,
            max_items=args.max_items,
            cache_dir=args.cache_dir,
        )
    )


def _discover(args: argparse.Namespace) -> int:
    from .discover import discover

    return _emit(
        discover(
            read_strict_jsonl(args.train),
            read_strict_jsonl(args.holdout),
            dev=read_strict_jsonl(args.dev) if args.dev is not None else None,
            max_hypotheses=args.max_hypotheses,
            max_examples=args.max_examples,
            min_support=args.min_support,
            max_counterexample_rate=args.max_counterexample_rate,
        )
    )


def _replay(args: argparse.Namespace) -> int:
    from .replay import replay

    return _emit(
        replay(
            read_strict_jsonl(args.episodes),
            read_strict_json(args.baseline),
            read_strict_json(args.candidate),
        )
    )


def _autonomy(args: argparse.Namespace) -> int:
    from .autonomy import recommend_autonomy

    return _emit(
        recommend_autonomy(
            read_strict_jsonl(args.outcomes), read_strict_json(args.caps)
        )
    )


def _endpoint_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", help="decision endpoint base URL")
    parser.add_argument("--model", help="endpoint model identifier")
    parser.add_argument(
        "--provider", help="provider shortcut: openai, gemini, or typesafe"
    )
    parser.add_argument(
        "--api", choices=SUPPORTED_APIS, help="wire API (default: decisions)"
    )
    parser.add_argument(
        "--effort", help="chat-completions reasoning effort (default: low)"
    )
    parser.add_argument("--workers", type=int, help="concurrent requests (default: 6)")
    parser.add_argument(
        "--max-rps",
        type=float,
        help="max requests per second across workers (default: 4; 0 disables)",
    )
    parser.add_argument("--stage", help="stage key for a multi-stage rubric")
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.5,
        help="binary score threshold (default: 0.5)",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="optional directory to cache structured answers (isolated by mode)",
    )


def _scoring_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--beta", type=float, default=0.5, help="F-beta weight (default: 0.5)"
    )
    parser.add_argument("--anchors", type=Path, help="locked anchor JSONL or JSON file")
    parser.add_argument(
        "--check-anchors",
        action="store_true",
        help="gate on embedded anchors unless --anchors is set",
    )


def _comparison_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--baseline", type=Path, required=True, help="current rubric JSON"
    )
    parser.add_argument(
        "--candidate", type=Path, required=True, help="proposed rubric JSON"
    )
    parser.add_argument("--baseline-stage", help="override --stage for baseline")
    parser.add_argument("--candidate-stage", help="override --stage for candidate")


def _scratch_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--out-dir",
        type=Path,
        help="scratch root; resolve relative outputs inside it and reject escapes",
    )


def _offline_commands(commands: argparse._SubParsersAction) -> None:
    discovery = commands.add_parser(
        "discover",
        help="test residual and out-of-distribution (OOD) hypotheses on later, disjoint groups",
        description="Find training hypotheses about residual errors and, separately, "
        "out-of-distribution (OOD) samples, including correctly classified samples. "
        "Test both on later, disjoint groups.",
    )
    discovery.add_argument(
        "--train",
        type=Path,
        required=True,
        help="evaluated JSONL with id, group_id, UTC-offset timestamp, text, expected and predicted",
    )
    discovery.add_argument(
        "--dev", type=Path, help="optional intermediate evaluated JSONL window"
    )
    discovery.add_argument(
        "--holdout",
        type=Path,
        required=True,
        help="future evaluated JSONL; only aggregate validation is shown",
    )
    discovery.add_argument(
        "--max-hypotheses",
        type=int,
        default=12,
        help="maximum number of training hypotheses to test per target, residual and OOD (default: %(default)s)",
    )
    discovery.add_argument("--max-examples", type=int, default=3)
    discovery.add_argument(
        "--min-support",
        type=int,
        default=2,
        help="minimum supporting groups per window",
    )
    discovery.add_argument("--max-counterexample-rate", type=float, default=0.4)
    discovery.set_defaults(func=_discover)

    replay = commands.add_parser(
        "replay",
        help="compare policy matches and independently verified outcome pairs",
        epilog="Episodes use id, features, data_origin, comparable, confounded and optional baseline_outcome and "
        "candidate_outcome receipts. Receipts bind verified action, acceptance, and rework minutes to the exact policy digest.",
    )
    replay.add_argument(
        "--episodes", type=Path, required=True, help="historical episodes in JSONL"
    )
    replay.add_argument(
        "--baseline",
        type=Path,
        required=True,
        help="baseline rule JSON: match and/or threshold, and action",
    )
    replay.add_argument(
        "--candidate",
        type=Path,
        required=True,
        help="candidate rule JSON in the same format as --baseline",
    )
    replay.set_defaults(func=_replay)

    autonomy = commands.add_parser(
        "autonomy",
        help="recommend autonomy levels under explicit owner caps",
        epilog="Outcomes are grouped by risk_class, scope and workflow. Set max_autonomy_level, "
        "min_verified_sample_size, max_regression_rate and hard_gate_protected_scopes in the owner caps JSON.",
    )
    autonomy.add_argument(
        "--outcomes",
        type=Path,
        required=True,
        help="local JSONL of verified task and review outcomes",
    )
    autonomy.add_argument(
        "--caps",
        type=Path,
        required=True,
        help="owner JSON specifying level, sample and regression caps and protected scopes",
    )
    autonomy.set_defaults(func=_autonomy)


def register(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser(
        "hillclimb",
        help="compare rubric candidates and prioritize unlabeled examples",
        epilog="Exit codes: 0 completed (including a reverted step); "
        "1 anchor gate failed in eval; 2 invalid input or endpoint failure.",
    )
    commands = group.add_subparsers(dest="command", required=True)

    split = commands.add_parser(
        "split", help="split a labeled JSONL dataset into train and holdout files"
    )
    split.add_argument("--input", type=Path, required=True)
    split.add_argument("--train-out", type=Path, required=True)
    split.add_argument("--holdout-out", type=Path, required=True)
    split.add_argument(
        "--strategy", choices=("stratified", "temporal-group"), default="stratified"
    )
    split.add_argument("--holdout-ratio", type=float, default=0.25)
    split.add_argument(
        "--dev-out",
        type=Path,
        help="optional intermediate output (temporal-group only)",
    )
    split.add_argument(
        "--dev-ratio",
        type=float,
        help="target fraction of all records for dev (requires --dev-out)",
    )
    split.add_argument("--seed", type=int, default=42)
    _scratch_flag(split)
    split.set_defaults(func=_split)

    for name, help_text in (
        ("eval", "evaluate labeled data"),
        ("eval-holdout", "evaluate a blind holdout (aggregates only)"),
    ):
        evaluator = commands.add_parser(name, help=help_text)
        _endpoint_flags(evaluator)
        _scoring_flags(evaluator)
        evaluator.add_argument("--rubric", type=Path, required=True)
        evaluator.add_argument("--dataset", type=Path, required=True)
        evaluator.add_argument(
            "--strategy", choices=("stratified", "temporal-group"), default="stratified"
        )
        evaluator.add_argument(
            "--train",
            type=Path,
            help="earlier labeled training JSONL, required for temporal-group holdout",
        )
        evaluator.add_argument(
            "--dev",
            type=Path,
            help="optional intermediate labeled JSONL for temporal-group holdout",
        )
        if name == "eval":
            evaluator.add_argument(
                "--mode", choices=("train", "holdout"), default="train"
            )
            evaluator.add_argument(
                "--max-errors",
                type=int,
                default=10,
                help="maximum training error excerpts (default: 10)",
            )
            evaluator.add_argument(
                "--predictions-out",
                type=Path,
                help="write all evaluated rows for offline discovery (train mode only)",
            )
        else:
            evaluator.set_defaults(mode="holdout", max_errors=0, predictions_out=None)
        evaluator.set_defaults(func=_evaluate)

    step = commands.add_parser(
        "step",
        help="keep a strictly improving training candidate and append a ledger record",
    )
    _endpoint_flags(step)
    _scoring_flags(step)
    _comparison_flags(step)
    _scratch_flag(step)
    step.add_argument("--train", type=Path, required=True)
    step.add_argument("--ledger", type=Path, required=True)
    step.add_argument(
        "--best-out",
        type=Path,
        required=True,
        help="scratch output distinct from baseline and candidate",
    )
    step.add_argument("--note", default="", help="short hypothesis for the ledger")
    step.set_defaults(func=_step)

    sample = commands.add_parser(
        "sample",
        help="prioritize an unlabeled JSONL pool for human labeling; no scoring",
    )
    _endpoint_flags(sample)
    _comparison_flags(sample)
    sample.add_argument("--pool", type=Path, required=True)
    sample.add_argument(
        "--max-items",
        type=int,
        default=10,
        help="maximum excerpts in each pool (default: 10)",
    )
    sample.set_defaults(func=_sample)

    _offline_commands(commands)
