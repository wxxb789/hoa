import argparse
import json
import sys
from collections.abc import Mapping
from itertools import chain
from pathlib import Path
from time import perf_counter

from ..config import ConfigError, Endpoint, EndpointNotConfigured, Resolved
from ..io import loads_strict_json, read_json, write_jsonl
from .judge import EndpointCliSpec, HttpDecisionJudge
from .rubric import has_refusal, load_presets, summarize_distribution

PROBE_QUESTIONS = [
    {"name": "probe", "type": "predicate", "instructions": "Is `probe` true?"}
]
PROBE_STATE = {"probe": True}
DECIDE_ENDPOINT = EndpointCliSpec("rubric-judge", include_cache="backend")
LIVE_ENDPOINT = EndpointCliSpec(
    "rubric-judge", include_workers=False, suppress_defaults=True
)


def _skip(reason: str) -> int:
    print(json.dumps({"skipped": True, "reason": reason}))
    return 0


def _provenance(endpoint: Endpoint) -> dict[str, dict]:
    def row(key: str, *, secret: bool = False) -> dict:
        resolved = endpoint.sources.get(key) or Resolved(None, "none", None)
        data = {"source": resolved.source}
        if resolved.detail is not None:
            data["detail"] = resolved.detail
        if not secret:
            data["value"] = resolved.value
        return data

    return {
        "provider": row("provider"),
        "base_url": row("base_url"),
        "model": row("model"),
        "api": row("api"),
        "effort": row("effort"),
        "workers": row("workers"),
        "max_rps": row("max_rps"),
        "api_key": row("api_key", secret=True),
    }


def _check(args: argparse.Namespace) -> int:
    try:
        endpoint = DECIDE_ENDPOINT.resolve(args)
    except ConfigError as exc:
        print(
            json.dumps({"ok": False, "error": str(exc)}, indent=2, ensure_ascii=False)
        )
        return 2
    report = {"ok": True, "provenance": _provenance(endpoint)}
    if args.probe:
        try:
            result = HttpDecisionJudge(endpoint).evaluate_one(
                PROBE_QUESTIONS, PROBE_STATE
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(
                json.dumps(
                    {**report, "ok": False, "error": str(exc)},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 1
        report["probe"] = {
            "elapsed_ms": result["elapsed_ms"],
            "model": result["model"],
            "usage": result["usage"],
            "answers": result["answers"],
        }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def _batch_distribution(rows: list[dict], questions: list[dict]) -> dict:
    predicate_q = next((q["name"] for q in questions if q["type"] == "predicate"), None)
    choice_q = next((q["name"] for q in questions if q["type"] == "choice"), None)
    score_q = next((q for q in questions if q["type"] == "score"), None)
    return summarize_distribution(
        rows,
        predicate_question=predicate_q,
        choice_question=choice_q,
        score_question=score_q,
    )


def _prepare_batch_state(
    row: Mapping[str, object], text_field: str, max_chars: int | None, index: int
) -> object:
    if text_field not in row:
        raise ValueError(f"input JSONL row {index} missing text field {text_field!r}")
    value = row[text_field]
    if value is None:
        raise ValueError(
            f"input JSONL row {index} text field {text_field!r} must not be null"
        )
    if max_chars is None:
        return value
    if isinstance(value, str):
        return value[:max_chars]
    serialized = json.dumps(value, ensure_ascii=False, indent=2)
    return serialized[:max_chars]


def _normalize_record_id(raw_id: object, index: int, id_field: str) -> str:
    if raw_id is None or raw_id == "":
        return f"row-{index}"
    if isinstance(raw_id, str):
        return raw_id
    if isinstance(raw_id, int) and not isinstance(raw_id, bool):
        return str(raw_id)
    raise ValueError(
        f"input JSONL row {index} id field {id_field!r} must be a string or integer, got {type(raw_id).__name__}"
    )


def _read_decision_rows(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8-sig") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = loads_strict_json(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{number}: invalid JSON") from exc
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{number}: expected a JSON object")
            rows.append(row)
    return rows


def _decide_batch(
    args: argparse.Namespace, rubric: dict, judge: HttpDecisionJudge
) -> int:
    if args.workers is not None and args.concurrency is not None:
        raise ValueError("pass either --concurrency or --workers, not both")
    if args.concurrency is not None and args.concurrency < 1:
        raise ValueError("--concurrency must be a positive integer")
    if args.max_chars is not None and args.max_chars < 1:
        raise ValueError("--max-chars must be a positive integer")
    if not args.text_field:
        raise ValueError("--text-field must be non-empty")
    if not args.id_field:
        raise ValueError("--id-field must be non-empty")
    if args.text_field == args.id_field:
        raise ValueError("--text-field and --id-field must name different fields")
    if args.text_field in ("ok", "answers", "error", "refusal"):
        raise ValueError(
            f"--text-field cannot collide with reserved output field {args.text_field!r}"
        )

    records = _read_decision_rows(args.input_jsonl)
    questions = rubric["questions"]
    states = [
        _prepare_batch_state(row, args.text_field, args.max_chars, idx)
        for idx, row in enumerate(records, start=1)
    ]
    # Truncation can turn text into a complete JSON record that was not detectable in the source row.
    judge.enforce_privacy(
        rubric,
        chain(records, states) if args.max_chars is not None else records,
    )
    record_ids = [
        _normalize_record_id(row.get(args.id_field), idx, args.id_field)
        for idx, row in enumerate(records, start=1)
    ]
    if len(set(record_ids)) != len(record_ids):
        seen: set[str] = set()
        dup = next(rid for rid in record_ids if rid in seen or seen.add(rid))
        raise ValueError(f"input JSONL contains duplicate record id {dup!r}")

    started = perf_counter()
    if states:
        if args.if_configured:
            probe = HttpDecisionJudge(judge.endpoint).evaluate_batch(
                PROBE_QUESTIONS, [PROBE_STATE], workers=1
            )[0]
            if not probe.get("ok"):
                return _skip(
                    f"endpoint unreachable or failed: {probe.get('error') or 'probe failed'}"
                )
        results = judge.evaluate_batch(questions, states, workers=args.concurrency)
    else:
        results = []

    output_rows: list[dict] = []
    ok_count = refused_count = failed_count = cached_count = 0
    metadata_fields = (
        "model",
        "api",
        "elapsed_ms",
        "usage",
        "cached",
        "cache_write_error",
    )
    reserved = {
        args.text_field,
        args.id_field,
        "id",
        "ok",
        "answers",
        "error",
        "refusal",
        "judgment",
        *metadata_fields,
    }
    for record_id, row, result in zip(record_ids, records, results, strict=True):
        passthrough = {k: v for k, v in row.items() if k not in reserved}
        out_row: dict[str, object] = {**passthrough, "id": record_id}
        if result.get("ok"):
            answers = result["answers"]
            refused = has_refusal(answers)
            if refused:
                refused_count += 1
            else:
                ok_count += 1
            if result.get("cached"):
                cached_count += 1
            out_row["ok"] = True
            out_row["refusal"] = refused
            out_row["answers"] = answers
            for meta_key in metadata_fields:
                if meta_key in result:
                    out_row[meta_key] = result[meta_key]
        else:
            failed_count += 1
            out_row["ok"] = False
            out_row["refusal"] = False
            out_row["error"] = result.get("error") or "request_failed"
        output_rows.append(out_row)

    write_jsonl(args.output_jsonl, output_rows)
    report = {
        "preset": args.preset,
        "total": len(output_rows),
        "ok": ok_count,
        "refused": refused_count,
        "failed": failed_count,
        "cached": cached_count,
        "elapsed_s": round(perf_counter() - started, 2),
        "output": str(args.output_jsonl),
        "calibration_profile": _batch_distribution(output_rows, questions),
    }
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    return int(failed_count != 0)


def _decide(args: argparse.Namespace) -> int:
    if args.command is not None:
        flags = [flag for flag in ("check", "probe", "dry_run") if getattr(args, flag)]
        if flags:
            options = ", ".join("--" + flag.replace("_", "-") for flag in flags)
            raise ValueError(
                f"{options} cannot be combined with the {args.command} subcommand"
            )
        return args.decide_command(args)
    if args.check:
        return _check(args)
    if args.probe or args.dry_run:
        raise ValueError("--probe and --dry-run require --check")
    presets = load_presets(args.rubrics_file)
    if args.list_presets:
        listing = {
            name: {
                "description": preset.get("description", ""),
                "questions": [q["name"] for q in preset["questions"]],
            }
            for name, preset in presets.items()
        }
        print(json.dumps(listing, indent=2, ensure_ascii=False))
        return 0
    if not args.preset:
        raise ValueError(
            "--preset is required unless --list-presets or --check is passed"
        )

    has_single = args.state is not None or args.state_file is not None
    has_batch = args.input_jsonl is not None or args.output_jsonl is not None
    if has_batch and has_single:
        raise ValueError(
            "--input-jsonl/--output-jsonl cannot be combined with --state or --state-file"
        )
    if args.input_jsonl is not None and args.output_jsonl is None:
        raise ValueError("--input-jsonl requires --output-jsonl")
    if args.output_jsonl is not None and args.input_jsonl is None:
        raise ValueError("--output-jsonl requires --input-jsonl")
    if not has_batch and not has_single:
        raise ValueError(
            "supply --state, --state-file, or --input-jsonl with --output-jsonl"
        )
    if not has_batch and (
        args.cache_dir is not None
        or args.cache_backend is not None
        or args.concurrency is not None
        or args.max_chars is not None
        or args.text_field != "text"
        or args.id_field != "id"
    ):
        raise ValueError(
            "--cache-dir, --cache-backend, --concurrency, --max-chars, "
            "--text-field, and --id-field require --input-jsonl"
        )
    cache = DECIDE_ENDPOINT.cache_options(args)
    if args.preset not in presets:
        raise ValueError(
            f"unknown preset {args.preset!r}; available: {sorted(presets)}"
        )

    try:
        endpoint = DECIDE_ENDPOINT.resolve(args)
    except EndpointNotConfigured:
        if args.if_configured:
            return _skip(
                "rubric-judge is not configured (set HOA_RUBRIC_JUDGE_BASE_URL and "
                "HOA_RUBRIC_JUDGE_MODEL, HOA_DECISION_*, or a provider shortcut to opt in)"
            )
        raise
    rubric = presets[args.preset]
    judge = HttpDecisionJudge(
        endpoint, cache_namespace=f"decide:{args.preset}", **cache
    )
    if has_batch:
        return _decide_batch(args, rubric, judge)

    raw = (
        args.state_file.read_text(encoding="utf-8-sig")
        if args.state_file
        else args.state.lstrip("\ufeff")
    )
    try:
        state = loads_strict_json(raw)
    except json.JSONDecodeError:
        state = raw
    judge.enforce_privacy(rubric, (state,))
    try:
        report = judge.evaluate_one(rubric["questions"], state)
    except (OSError, RuntimeError, ValueError) as exc:
        if args.if_configured:
            return _skip(f"endpoint unreachable or failed: {exc}")
        print(f"hoa decide: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def _print_report(report: dict) -> None:
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))


def _load_packs(refs: list[str]) -> list[dict]:
    from .packs import PACK_DIR, load_pack

    sources = refs or sorted(PACK_DIR.glob("*.json"))
    if not sources:
        raise ValueError("no bundled Decision Packs found")
    packs = []
    seen = {"pack_id": {}, "owner_surface": {}}
    for ref in sources:
        pack = load_pack(ref)
        for field, values in seen.items():
            value = pack[field]
            if value in values:
                raise ValueError(
                    f"duplicate {field} {value!r} in {values[value]} and {ref}"
                )
            values[value] = ref
        packs.append(pack)
    return packs


def _pack_validate(args: argparse.Namespace) -> int:
    packs = _load_packs(args.packs)
    _print_report({"valid": True, "packs": [pack["pack_id"] for pack in packs]})
    return 0


def _pack_eval(args: argparse.Namespace) -> int:
    from .packs import evaluate_pack, pack_fixtures

    packs = _load_packs(args.packs)
    endpoint = LIVE_ENDPOINT.resolve_live(args)
    judge = HttpDecisionJudge.for_pack(endpoint) if endpoint is not None else None
    if judge is not None:
        for pack in packs:
            judge.enforce_privacy(pack, pack_fixtures(pack))
    reports = [evaluate_pack(pack, judge=judge) for pack in packs]
    passed = all(report["passed"] for report in reports)
    _print_report({"passed": passed, "packs": reports})
    return int(not passed)


def _cascade(args: argparse.Namespace) -> int:
    from .cascade import run_cascade
    from .packs import load_pack, pack_fixtures

    pack = load_pack(args.pack)
    records = (
        _read_decision_rows(args.input_jsonl)
        if args.input_jsonl
        else pack_fixtures(pack)
    )
    first = LIVE_ENDPOINT.resolve_live(args, tier="tier1")
    second = LIVE_ENDPOINT.resolve_live(args, tier="tier2")
    report = run_cascade(
        pack,
        records,
        mode=args.mode,
        negative_sample_rate=args.negative_sample_rate,
        seed=args.seed,
        tier1=HttpDecisionJudge.for_pack(first) if first is not None else None,
        tier2=HttpDecisionJudge.for_pack(second) if second is not None else None,
        prices=read_json(args.prices) if args.prices else None,
    )
    _print_report(report)
    return 0


def _export_outcomes(args: argparse.Namespace) -> int:
    from .outcome_export import export_outcomes

    _print_report(
        export_outcomes(
            ledgers=args.ledger,
            reviews=args.review,
            decisions=args.decisions,
            output=args.output,
            snapshot=args.snapshot,
            since=args.since,
            privacy_scope=args.privacy_scope,
        )
    )
    return 0


def _live_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--live",
        action="store_true",
        help="use configured endpoints instead of offline replay",
    )
    LIVE_ENDPOINT.add_arguments(parser)


def _register_evaluated_commands(decide: argparse.ArgumentParser) -> None:
    commands = decide.add_subparsers(dest="command")
    pack = commands.add_parser("pack", help="validate and evaluate Decision Packs")
    pack_commands = pack.add_subparsers(dest="pack_command", required=True)
    validate = pack_commands.add_parser(
        "validate", help="validate portable pack schemas offline"
    )
    evaluate = pack_commands.add_parser(
        "eval", help="evaluate fixtures using offline replay by default"
    )
    for parser in (validate, evaluate):
        parser.add_argument(
            "packs",
            nargs="*",
            metavar="PACK",
            help="pack ID or JSON path (default: all bundled packs)",
        )
    validate.set_defaults(decide_command=_pack_validate)
    evaluate.set_defaults(decide_command=_pack_eval)
    _live_options(evaluate)

    cascade = commands.add_parser(
        "cascade", help="run an advisory cascade or matched dual-run shadow"
    )
    cascade.add_argument("pack", help="pack ID or JSON path")
    cascade.add_argument(
        "--input-jsonl",
        type=Path,
        default=argparse.SUPPRESS,
        help="records with id, state, and offline tier1/tier2 answers (default: pack fixtures)",
    )
    cascade.add_argument("--mode", choices=("adaptive", "shadow"), default="adaptive")
    cascade.add_argument(
        "--negative-sample-rate",
        type=float,
        default=0.05,
        help="fraction of deep auto-rejects to audit per stratum (default: 0.05)",
    )
    cascade.add_argument(
        "--seed", type=int, required=True, help="reproducible negative audit seed"
    )
    cascade.add_argument(
        "--prices", type=Path, help="JSON per-tier USD-per-million-token price table"
    )
    _live_options(cascade)
    LIVE_ENDPOINT.add_arguments(cascade, tier="tier1")
    LIVE_ENDPOINT.add_arguments(cascade, tier="tier2")
    cascade.set_defaults(decide_command=_cascade)

    export = commands.add_parser(
        "export-outcomes", help="export local outcomes and reflection evidence"
    )
    export.add_argument(
        "--ledger",
        type=Path,
        action="append",
        default=[],
        help="GDD delivery ledger (repeatable)",
    )
    export.add_argument(
        "--review",
        type=Path,
        action="append",
        default=[],
        help="review receipt (repeatable)",
    )
    export.add_argument(
        "--decisions",
        type=Path,
        action="append",
        default=[],
        help="decisions.jsonl (repeatable)",
    )
    export.add_argument("--output", type=Path, required=True, help="output JSONL path")
    export.add_argument(
        "--snapshot", type=Path, help="output reflection snapshot JSON path"
    )
    export.add_argument(
        "--since",
        type=Path,
        help="prior snapshot to omit already exported evidence (same scope for cloud-safe export)",
    )
    export.add_argument(
        "--privacy-scope",
        choices=("local_only", "cloud_safe"),
        default="local_only",
        help="include all evidence locally, or only explicitly cloud-safe records",
    )
    export.set_defaults(decide_command=_export_outcomes)


def register(subparsers: argparse._SubParsersAction) -> None:
    decide = subparsers.add_parser(
        "decide", help="classify state using a decision rubric preset"
    )
    decide.add_argument(
        "--list-presets",
        action="store_true",
        help="list preset names and questions and exit",
    )
    decide.add_argument(
        "--if-configured",
        action="store_true",
        help="emit skipped JSON if the endpoint is unavailable",
    )
    decide.add_argument("--preset", help="rubric preset name")
    state = decide.add_mutually_exclusive_group()
    state.add_argument("--state", help="inline JSON or text state")
    state.add_argument("--state-file", type=Path, help="JSON or text state file")
    decide.add_argument(
        "--input-jsonl", type=Path, help="input JSONL file for concurrent batch scoring"
    )
    decide.add_argument(
        "--output-jsonl", type=Path, help="output JSONL path for batch scoring results"
    )
    decide.add_argument(
        "--concurrency",
        type=int,
        help="batch concurrency override (defaults to configured workers)",
    )
    decide.add_argument(
        "--text-field",
        default="text",
        help="input JSONL field containing the state payload (default: text)",
    )
    decide.add_argument(
        "--id-field",
        default="id",
        help="input JSONL field used as the record id (default: id)",
    )
    decide.add_argument(
        "--max-chars",
        type=int,
        default=None,
        help="optional character cap per batch input (default: none; preserve full input text)",
    )
    decide.add_argument(
        "--rubrics-file", type=Path, help="override the bundled preset file"
    )
    DECIDE_ENDPOINT.add_arguments(decide)
    decide.add_argument(
        "--check",
        action="store_true",
        help="print resolved endpoint provenance without calling the endpoint",
    )
    probe = decide.add_mutually_exclusive_group()
    probe.add_argument(
        "--probe",
        action="store_true",
        help="with --check, send one predicate to the endpoint and report latency",
    )
    probe.add_argument(
        "--dry-run",
        action="store_true",
        help="with --check, validate configuration offline (the default)",
    )
    decide.set_defaults(func=_decide)
    _register_evaluated_commands(decide)
