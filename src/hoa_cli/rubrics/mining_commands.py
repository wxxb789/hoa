import argparse
import json
from pathlib import Path
from time import perf_counter

from ..config import Endpoint, SUPPORTED_APIS, resolve_endpoint
from ..decisions.rubric import DEFAULT_MINING_RUBRICS, load_stage, stage_from_document
from ..io import (
    atomic_write_text,
    iter_jsonl,
    read_json,
    read_jsonl,
    write_json,
    write_jsonl,
)
from .mining import (
    DEFAULT_BASELINE_FILE_CHARS,
    DEFAULT_BASELINE_MAX_CHARS,
    MIN_STRONG_SCORE,
    anchor_check,
    build_baseline,
    compute_residuals,
    filter_spans,
    judge_records,
    select_survivors,
)
from .reconcile import (
    DEFAULT_CHUNK_MAX_CHARS,
    DEFAULT_DIGEST_MAX_CHARS,
    DEFAULT_RETRIEVAL_MAX_CHARS,
    DEFAULT_TOP_K,
    build_baseline_index,
    is_baseline_index,
)
from .comparison import (
    DEFAULT_HEAD_CONFLICT_PREDICATE,
    DEFAULT_MIN_PRIORITY,
    DEFAULT_TAXONOMY_MIN_INCIDENT,
    compute_disagreements,
)
from .contrast import (
    DEFAULT_AMPLIFIED_RR,
    DEFAULT_CONTROL_HIGHER_RR,
    DEFAULT_MIN_SUPPORT,
    DEFAULT_POSITIVE_THRESHOLD,
    compute_contrast,
    format_contrast_markdown,
)


def _endpoint(args: argparse.Namespace) -> Endpoint:
    if args.cache_backend is not None and args.cache_dir is None:
        raise ValueError("--cache-backend requires --cache-dir")
    return resolve_endpoint(
        "hoa-mine",
        args.base_url,
        args.model,
        args.api,
        args.effort,
        args.workers,
        flag_provider=args.provider,
        flag_max_rps=args.max_rps,
        shared=False,
    )


def _report(value: dict) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False))


def _load_baseline_arg(path: Path | None) -> tuple[str, dict | None]:
    if path is None:
        return "", None
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        parsed = json.loads(raw)
        if is_baseline_index(parsed):
            return "", parsed
    else:
        stripped = raw.lstrip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if is_baseline_index(parsed):
                return "", parsed
    return raw.strip() + "\n\n---\n", None


def _judge(args: argparse.Namespace) -> int:
    endpoint = _endpoint(args)
    stage = load_stage(args.rubrics, args.stage)
    baseline_text, baseline_index = _load_baseline_arg(args.baseline_file)
    records = read_jsonl(args.input)
    start = perf_counter()
    rows = judge_records(
        records,
        stage,
        endpoint,
        baseline_text,
        baseline_index=baseline_index,
        top_k=args.top_k,
        retrieval_max_chars=args.retrieval_max_chars,
        cache_dir=args.cache_dir,
        cache_backend=args.cache_backend,
        incident_evidence=args.incident_evidence,
    )
    write_jsonl(args.output, rows)
    ok = sum(
        row["judgment"].get("ok") and row["judgment"].get("reason") != "model_refusal"
        for row in rows
    )
    refused = sum(row["judgment"].get("reason") == "model_refusal" for row in rows)
    failed = sum(not row["judgment"].get("ok") for row in rows)
    report = {
        "stage": args.stage,
        "total": len(rows),
        "ok": ok,
        "refused": refused,
        "failed": failed,
        "elapsed_s": round(perf_counter() - start, 2),
        "output": str(args.output),
    }
    if baseline_index is not None:
        report["baseline_mode"] = "chunked_index"
        report["low_lexical_overlap"] = sum(
            1 for row in rows if (row.get("retrieval") or {}).get("low_lexical_overlap")
        )
    _report(report)
    return int(failed != 0)


def _filter(args: argparse.Namespace) -> int:
    stage = load_stage(args.rubrics, args.stage, require_axes=True)
    rows, report = filter_spans(
        read_jsonl(args.l0),
        iter_jsonl(args.spans),
        stage,
        include_non_pivot=args.include_non_pivot,
        min_anomaly=args.min_anomaly,
        min_correction=args.min_correction,
        min_durability=args.min_durability,
        max_clean=args.max_clean,
        strict=args.strict,
    )
    write_jsonl(args.output, rows)
    _report(report)
    return 0


def _select(args: argparse.Namespace) -> int:
    if not 0 <= args.min_score <= 1:
        raise ValueError("--min-score must be in [0, 1]")
    if args.min_anomaly is not None and not 0 <= args.min_anomaly <= 1:
        raise ValueError("--min-anomaly must be in [0, 1]")
    stage = load_stage(args.rubrics, args.stage, require_axes=True)
    rows = select_survivors(
        iter_jsonl(args.scored),
        iter_jsonl(args.spans),
        stage,
        min_score=args.min_score,
        min_anomaly=args.min_anomaly,
    )
    write_jsonl(args.output, rows)
    _report(
        {"stage": args.stage, "selected_spans": len(rows), "output": str(args.output)}
    )
    return 0


def _residuals(args: argparse.Namespace) -> int:
    if args.top_k < 0:
        raise ValueError("--top-k must be non-negative")
    stage = load_stage(args.rubrics, args.stage, require_axes=True)
    report = compute_residuals(
        read_jsonl(args.scored),
        iter_jsonl(args.spans),
        stage,
        stage=args.stage,
        top_k=args.top_k,
    )
    write_json(args.output, report)
    _report(
        {key: value for key, value in report.items() if not isinstance(value, list)}
    )
    return 0


def _anchors(args: argparse.Namespace) -> int:
    root = read_json(args.rubrics)
    before, after = (
        stage_from_document(root, stage, str(args.rubrics), require_axes=True)
        for stage in (args.baseline_stage, args.candidate_stage)
    )
    if args.anchors:
        raw_anchors = (
            read_jsonl(args.anchors)
            if args.anchors.suffix.lower() == ".jsonl"
            else read_json(args.anchors)
        )
        anchors = (
            raw_anchors.get("anchors") if isinstance(raw_anchors, dict) else raw_anchors
        )
    else:
        anchors = before.get("anchors")
    report = anchor_check(
        before,
        after,
        anchors,
        _endpoint(args),
        min_per_class=args.min_per_class,
        cache_dir=args.cache_dir,
        cache_backend=args.cache_backend,
    )
    _report(
        {
            "baseline_stage": args.baseline_stage,
            "candidate_stage": args.candidate_stage,
            **report,
        }
    )
    return int(not report["passed"])


def _baseline(args: argparse.Namespace) -> int:
    use_index = args.format == "index" or (
        args.format == "auto" and args.output.suffix.lower() == ".json"
    )
    if use_index:
        index = build_baseline_index(
            args.repo,
            sibling_repos=args.sibling_repo or (),
            chunk_max_chars=args.chunk_max_chars,
            digest_max_chars=args.digest_max_chars,
        )
        write_json(args.output, index)
        _report({"format": "index", **index["stats"], "output": str(args.output)})
        return 0
    text, report = build_baseline(
        args.repo, max_chars=args.max_chars, per_file_chars=args.per_file_chars
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8", newline="\n")
    _report({"format": "markdown", **report, "output": str(args.output)})
    return 0


def _disagreements(args: argparse.Namespace) -> int:
    predicate_question = args.predicate
    choice_question = args.choice
    routine_labels = args.routine_label or []
    score_question = args.score
    score_max = args.score_max
    if args.stage:
        stage = load_stage(args.rubrics, args.stage, require_axes=True)
        by_name = {q["name"]: q for q in stage["questions"]}
        if predicate_question is None and "anomaly_probe" in by_name:
            predicate_question = "anomaly_probe"
        choice_question = choice_question or stage["mech_question"]
        if not routine_labels:
            routine_labels = list(stage["routine_labels"])
        if score_question is None:
            score_question = stage["score_question"]
        if score_max is None and score_question in by_name:
            score_max = float(max(1, len(by_name[score_question]["levels"]) - 1))
    if not choice_question:
        raise ValueError(
            "supply --stage or --choice to identify the mechanism choice head"
        )
    if not routine_labels:
        raise ValueError("supply --stage or at least one --routine-label")
    if score_max is None:
        score_max = 2.0
    spans = iter_jsonl(args.spans) if args.spans else ()
    report = compute_disagreements(
        read_jsonl(args.left),
        read_jsonl(args.right),
        predicate_question=predicate_question,
        choice_question=choice_question,
        routine_labels=routine_labels,
        score_question=score_question,
        score_max=score_max,
        spans=spans,
        left_label=args.left_label or args.left.stem,
        right_label=args.right_label or args.right.stem,
        min_priority=args.min_priority,
        head_conflict_predicate=args.head_conflict_predicate,
        taxonomy_min_incident=args.taxonomy_min_incident,
        top_k=args.top_k,
    )
    write_json(args.output, report)
    _report(
        {
            "labels": report["labels"],
            "coverage": report["coverage"],
            "pool_counts": report["pool_counts"],
            "profiles": report["profiles"],
            "output": str(args.output),
        }
    )
    return 0


def _contrast(args: argparse.Namespace) -> int:
    stage_cfg = (
        load_stage(args.rubrics, args.stage, require_axes=True) if args.stage else None
    )
    focal_manifest = read_json(args.focal_manifest) if args.focal_manifest else None
    control_manifest = (
        read_json(args.control_manifest) if args.control_manifest else None
    )
    report = compute_contrast(
        read_jsonl(args.focal),
        read_jsonl(args.control),
        field=args.field,
        positive_field=args.positive_field,
        threshold=args.threshold,
        stage_cfg=stage_cfg,
        routine_labels=args.routine_label or (),
        focal_label=args.focal_label or args.focal.stem,
        control_label=args.control_label or args.control.stem,
        focal_sessions=args.focal_sessions,
        focal_turns=args.focal_turns,
        control_sessions=args.control_sessions,
        control_turns=args.control_turns,
        focal_manifest=focal_manifest,
        control_manifest=control_manifest,
        min_support=args.min_support,
        amplified_rr=args.amplified_rr,
        control_higher_rr=args.control_higher_rr,
    )
    if args.format == "markdown":
        rendered = format_contrast_markdown(report)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8", newline="\n")
        else:
            print(rendered, end="")
        return 0
    if args.output:
        write_json(args.output, report)
        _report(
            {
                "labels": report["labels"],
                "denominators": report["denominators"],
                "enrichment_summary": report["enrichment_summary"],
                **(
                    {"omp_eval_telemetry": report["omp_eval_telemetry"]}
                    if "omp_eval_telemetry" in report
                    else {}
                ),
                "output": str(args.output),
            }
        )
    else:
        _report(report)
    return 0


def _protect_inputs(output: Path, *inputs: Path | None) -> None:
    target = output.resolve()
    for path in inputs:
        if path is None:
            continue
        try:
            aliases_input = path.resolve() == target or path.samefile(target)
        except FileNotFoundError:
            continue
        if aliases_input:
            raise ValueError(f"--output must not overwrite an input: {output}")


def _digest(args: argparse.Namespace) -> int:
    from .bridge import digest_signals

    _protect_inputs(args.output, args.scored, args.spans, args.outcomes, args.decisions)
    decisions = iter_jsonl(args.decisions) if args.decisions else ()
    spans = iter_jsonl(args.spans) if args.spans else None
    signals = list(
        digest_signals(
            iter_jsonl(args.scored),
            spans=spans,
            outcomes_path=args.outcomes,
            decisions=decisions,
        )
    )
    atomic_write_text(
        args.output,
        "".join(
            json.dumps(signal, ensure_ascii=False, allow_nan=False) + "\n"
            for signal in signals
        ),
    )
    _report({"signals": len(signals), "output": str(args.output)})
    return 0


def _bridge_retro(args: argparse.Namespace) -> int:
    from .bridge import retrieval_bundle, write_retrieval_bundle

    _protect_inputs(args.output, args.spans, args.scored, args.signals)
    bundle = retrieval_bundle(
        args.output.parent.resolve(),
        spans=args.spans,
        scored=args.scored,
        signals=args.signals,
    )
    write_retrieval_bundle(args.output, bundle)
    _report({"records": len(bundle["records"]), "output": str(args.output)})
    return 0


def _rubric_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--rubrics",
        type=Path,
        default=DEFAULT_MINING_RUBRICS,
        help="override the bundled mining rubrics",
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
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="optional JSON cache directory or SQLite cache file",
    )
    parser.add_argument(
        "--cache-backend",
        choices=("sqlite", "json"),
        help="default: SQLite for .db/.sqlite, JSON otherwise",
    )
    _rubric_flag(parser)


def register(subparsers: argparse._SubParsersAction) -> None:
    mine = subparsers.add_parser("mine", help="judge and filter mined session data")
    commands = mine.add_subparsers(dest="command", required=True)
    judge = commands.add_parser("judge", help="score JSONL skeletons or spans")
    _endpoint_flags(judge)
    judge.add_argument(
        "--stage", required=True, help="rubric stage (l0, l1-v1, l1-v2, l3-novelty)"
    )
    judge.add_argument(
        "--baseline-file",
        type=Path,
        help="static markdown baseline or chunked index JSON for novelty scoring",
    )
    judge.add_argument(
        "--top-k",
        type=int,
        default=DEFAULT_TOP_K,
        help="max retrieved rule chunks per span when using an index baseline",
    )
    judge.add_argument(
        "--retrieval-max-chars",
        type=int,
        default=DEFAULT_RETRIEVAL_MAX_CHARS,
        help="character budget for retrieved rule chunks per span",
    )
    judge.add_argument(
        "--input", type=Path, required=True, help="input JSONL with text"
    )
    judge.add_argument("--output", type=Path, required=True, help="scored JSONL output")
    judge.add_argument(
        "--incident-evidence",
        action="store_true",
        help="retain span fingerprints for mine digest",
    )
    judge.set_defaults(func=_judge)

    digest = commands.add_parser(
        "digest", help="group scored spans into offline incident signals"
    )
    digest.add_argument(
        "--scored", type=Path, required=True, help="L3 scored spans JSONL"
    )
    digest.add_argument(
        "--spans",
        type=Path,
        help="optional original spans JSONL to fingerprint legacy scores",
    )
    digest.add_argument("--outcomes", type=Path, help="optional history outcomes JSONL")
    digest.add_argument(
        "--decisions",
        type=Path,
        help="feedback JSONL with id, decision, reason, date (YYYY-MM-DD) and evidence_hash",
    )
    digest.add_argument(
        "--output", type=Path, required=True, help="signals JSONL output"
    )
    digest.set_defaults(func=_digest)

    bridge = commands.add_parser(
        "bridge-retro",
        aliases=["bridge"],
        help="build an offline hoa-retro Retrieval Bundle",
    )
    bridge.add_argument("--spans", type=Path, help="extracted spans JSONL")
    bridge.add_argument("--scored", type=Path, help="L3 scored spans JSONL")
    bridge.add_argument(
        "--signals",
        type=Path,
        help="digested signals JSONL; limits evidence to active signals",
    )
    bridge.add_argument(
        "--output", type=Path, required=True, help="Retrieval Bundle JSON output"
    )
    bridge.set_defaults(func=_bridge_retro)

    filter_cmd = commands.add_parser(
        "filter-spans", help="keep pivot spans from L0-surviving sessions"
    )
    _rubric_flag(filter_cmd)
    filter_cmd.add_argument("--stage", default="l0", help="stage used to score L0")
    filter_cmd.add_argument("--l0", type=Path, required=True, help="L0 scored JSONL")
    filter_cmd.add_argument(
        "--spans", type=Path, required=True, help="extracted spans JSONL"
    )
    filter_cmd.add_argument(
        "--include-non-pivot",
        action="store_true",
        help="also keep spans without evidence pivots",
    )
    filter_cmd.add_argument(
        "--min-anomaly",
        type=float,
        default=0.20,
        help="minimum anomaly_probe probability",
    )
    filter_cmd.add_argument(
        "--min-correction",
        type=float,
        default=0.20,
        help="minimum user_correction_probe probability",
    )
    filter_cmd.add_argument(
        "--min-durability",
        type=float,
        default=0.225,
        help="minimum normalized durability score",
    )
    filter_cmd.add_argument(
        "--max-clean",
        type=float,
        default=0.80,
        help="retain when routine probability is below this",
    )
    filter_cmd.add_argument(
        "--strict",
        action="store_true",
        help="require (anomaly AND durability) OR correction OR hook_errors OR negative external outcomes for stronger L0 pruning",
    )
    filter_cmd.add_argument(
        "--output", type=Path, required=True, help="filtered spans JSONL output"
    )
    filter_cmd.set_defaults(func=_filter)

    for name, description, stage, handler in (
        (
            "select-survivors",
            "restore source text to strong non-routine survivors",
            "l1-v2",
            _select,
        ),
        (
            "residuals",
            "rank OOD, gray-zone, refusal and confusion pools",
            "l1-v1",
            _residuals,
        ),
    ):
        command = commands.add_parser(name, help=description)
        _rubric_flag(command)
        command.add_argument(
            "--stage", default=stage, help="stage used to score the spans"
        )
        command.add_argument(
            "--scored", type=Path, required=True, help="scored spans JSONL"
        )
        command.add_argument(
            "--spans", type=Path, required=True, help="source spans JSONL with text"
        )
        command.add_argument("--output", type=Path, required=True)
        if name == "select-survivors":
            command.add_argument(
                "--min-score",
                type=float,
                default=MIN_STRONG_SCORE,
                help="minimum normalized score",
            )
            command.add_argument(
                "--min-anomaly",
                type=float,
                default=None,
                help="override minimum anomaly_probe probability (default: stage survivor_min_anomaly if declared)",
            )
        else:
            command.add_argument(
                "--top-k", type=int, default=12, help="maximum items per residual pool"
            )
        command.set_defaults(func=handler)

    disagree = commands.add_parser(
        "disagreements",
        help="offline cross-model or cross-rubric disagreement pool over two scored JSONL ledgers",
    )
    _rubric_flag(disagree)
    disagree.add_argument(
        "--stage",
        help="rubric stage to infer head names, routine labels, and score scale",
    )
    disagree.add_argument(
        "--left", type=Path, required=True, help="left scored JSONL ledger"
    )
    disagree.add_argument(
        "--right", type=Path, required=True, help="right scored JSONL ledger"
    )
    disagree.add_argument(
        "--spans", type=Path, help="optional source spans JSONL to attach excerpts"
    )
    disagree.add_argument(
        "--left-label",
        help="display label for left ledger (default: left filename stem)",
    )
    disagree.add_argument(
        "--right-label",
        help="display label for right ledger (default: right filename stem)",
    )
    disagree.add_argument(
        "--predicate",
        help="predicate question name (inferred from stage anomaly_probe if omitted)",
    )
    disagree.add_argument(
        "--choice",
        help="choice question name (inferred from stage mech_question if omitted)",
    )
    disagree.add_argument(
        "--routine-label",
        action="append",
        help="routine/negative choice label (repeatable; inferred from stage)",
    )
    disagree.add_argument(
        "--score",
        help="optional score question name (inferred from stage score_question if omitted)",
    )
    disagree.add_argument(
        "--score-max",
        type=float,
        help="maximum raw score value for normalization (inferred from stage or 2.0)",
    )
    disagree.add_argument(
        "--min-priority",
        type=float,
        default=DEFAULT_MIN_PRIORITY,
        help="minimum max(|delta_incident|, |delta_survivor|) to enter directional pools",
    )
    disagree.add_argument(
        "--head-conflict-predicate",
        type=float,
        default=DEFAULT_HEAD_CONFLICT_PREDICATE,
        help="predicate threshold for head-conflict diagnostic pool",
    )
    disagree.add_argument(
        "--taxonomy-min-incident",
        type=float,
        default=DEFAULT_TAXONOMY_MIN_INCIDENT,
        help="minimum incident mass on both sides for taxonomy_split_top",
    )
    disagree.add_argument(
        "--top-k", type=int, default=20, help="maximum items per disagreement pool"
    )
    disagree.add_argument(
        "--output", type=Path, required=True, help="output disagreement report JSON"
    )
    disagree.set_defaults(func=_disagreements)

    contrast = commands.add_parser(
        "contrast",
        help="compare normalized category incidence rates and relative risk between focal and control cohorts",
    )
    _rubric_flag(contrast)
    contrast.add_argument(
        "--stage",
        help="optional rubric stage for multi-head positive admission and default category/routine labels",
    )
    contrast.add_argument(
        "--focal", type=Path, required=True, help="focal cohort scored JSONL"
    )
    contrast.add_argument(
        "--control", type=Path, required=True, help="control cohort scored JSONL"
    )
    contrast.add_argument(
        "--focal-label",
        help="display label for focal cohort (default: focal filename stem)",
    )
    contrast.add_argument(
        "--control-label",
        help="display label for control cohort (default: control filename stem)",
    )
    contrast.add_argument(
        "--field",
        help="choice category question name (auto-detected from stage or rows if omitted)",
    )
    contrast.add_argument(
        "--positive-field",
        help="predicate/score question or numeric row field used to filter actionable positives",
    )
    contrast.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_POSITIVE_THRESHOLD,
        help=f"minimum value on --positive-field to count a row as positive (default: {DEFAULT_POSITIVE_THRESHOLD})",
    )
    contrast.add_argument(
        "--routine-label",
        action="append",
        help="routine/negative choice label to exclude (repeatable)",
    )
    contrast.add_argument(
        "--focal-sessions", type=int, help="explicit focal session count denominator"
    )
    contrast.add_argument(
        "--focal-turns", type=int, help="explicit focal turn count denominator"
    )
    contrast.add_argument(
        "--control-sessions",
        type=int,
        help="explicit control session count denominator",
    )
    contrast.add_argument(
        "--control-turns", type=int, help="explicit control turn count denominator"
    )
    contrast.add_argument(
        "--focal-manifest",
        type=Path,
        help="focal hoa history extract-manifest.json for denominator counts",
    )
    contrast.add_argument(
        "--control-manifest",
        type=Path,
        help="control hoa history extract-manifest.json for denominator counts",
    )
    contrast.add_argument(
        "--min-support",
        type=int,
        default=DEFAULT_MIN_SUPPORT,
        help=f"minimum combined positive count before non-low_support classification (default: {DEFAULT_MIN_SUPPORT})",
    )
    contrast.add_argument(
        "--amplified-rr",
        type=float,
        default=DEFAULT_AMPLIFIED_RR,
        help=f"minimum relative risk to classify as focal_amplified (default: {DEFAULT_AMPLIFIED_RR})",
    )
    contrast.add_argument(
        "--control-higher-rr",
        type=float,
        default=DEFAULT_CONTROL_HIGHER_RR,
        help="maximum relative risk to classify as control_higher (default: 2/3 ≈ 0.6667)",
    )
    contrast.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="output format (default: json)",
    )
    contrast.add_argument(
        "--output", type=Path, help="optional output path (defaults to stdout)"
    )
    contrast.set_defaults(func=_contrast)

    anchors = commands.add_parser(
        "anchor-check", help="check rubric monotonicity on locked anchors"
    )
    _endpoint_flags(anchors)
    anchors.add_argument("--baseline-stage", default="l1-v1")
    anchors.add_argument("--candidate-stage", default="l1-v2")
    anchors.add_argument(
        "--anchors",
        type=Path,
        help="optional external locked anchors JSON or JSONL file",
    )
    anchors.add_argument(
        "--min-per-class",
        type=int,
        default=1,
        help="minimum positive and negative anchors required",
    )
    anchors.set_defaults(func=_anchors)
    baseline = commands.add_parser(
        "baseline",
        help="assemble a redacted rules baseline or chunked index from target/sibling repos for l3-novelty",
    )
    baseline.add_argument(
        "--repo",
        type=Path,
        action="append",
        required=True,
        help="target repository root (repeatable)",
    )
    baseline.add_argument(
        "--sibling-repo",
        type=Path,
        action="append",
        help="sibling repository root for route_to_sibling_repo ownership (repeatable)",
    )
    baseline.add_argument(
        "--format",
        choices=("auto", "markdown", "index"),
        default="auto",
        help="output format: auto selects index for .json and markdown otherwise",
    )
    baseline.add_argument(
        "--chunk-max-chars",
        type=int,
        default=DEFAULT_CHUNK_MAX_CHARS,
        help="max chars per semantic chunk in index mode",
    )
    baseline.add_argument(
        "--digest-max-chars",
        type=int,
        default=DEFAULT_DIGEST_MAX_CHARS,
        help="max chars for shared prefix digest in index mode",
    )
    baseline.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_BASELINE_MAX_CHARS,
        help="total character budget (markdown mode)",
    )
    baseline.add_argument(
        "--per-file-chars",
        type=int,
        default=DEFAULT_BASELINE_FILE_CHARS,
        help="max chars per file (markdown mode)",
    )
    baseline.add_argument(
        "--output",
        type=Path,
        required=True,
        help="output baseline markdown or index JSON path",
    )
    baseline.set_defaults(func=_baseline)
