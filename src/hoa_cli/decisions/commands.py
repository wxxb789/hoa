import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter

from ..config import ConfigError, EndpointNotConfigured, Resolved, SUPPORTED_APIS, resolve_endpoint
from ..io import read_jsonl, write_jsonl
from .client import CACHE_BACKENDS, evaluate_batch, evaluate_one
from .rubric import has_refusal, load_presets, summarize_distribution

PROBE_QUESTIONS = [{"name": "probe", "type": "predicate", "instructions": "Is `probe` true?"}]
PROBE_STATE = {"probe": True}


def _skip(reason: str) -> int:
    print(json.dumps({"skipped": True, "reason": reason}))
    return 0


def _provenance(endpoint) -> dict[str, dict]:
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
        endpoint = resolve_endpoint("rubric-judge", args.base_url, args.model, args.api, args.effort, args.workers,
                                    flag_provider=args.provider, flag_max_rps=args.max_rps)
    except ConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2, ensure_ascii=False))
        return 2
    report = {"ok": True, "provenance": _provenance(endpoint)}
    if args.probe:
        try:
            result = evaluate_one(endpoint.base_url, endpoint.model, PROBE_QUESTIONS, PROBE_STATE,
                                  **endpoint.request_options())
        except (OSError, RuntimeError, ValueError) as exc:
            print(json.dumps({**report, "ok": False, "error": str(exc)}, indent=2, ensure_ascii=False))
            return 1
        report["probe"] = {"elapsed_ms": result["elapsed_ms"], "model": result["model"],
                           "usage": result["usage"], "answers": result["answers"]}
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


def _prepare_batch_state(row: Mapping[str, object], text_field: str, max_chars: int | None, index: int) -> object:
    if text_field not in row:
        raise ValueError(f"input JSONL row {index} missing text field {text_field!r}")
    value = row[text_field]
    if value is None:
        raise ValueError(f"input JSONL row {index} text field {text_field!r} must not be null")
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


def _decide_batch(args: argparse.Namespace, questions: list[dict], endpoint) -> int:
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
        raise ValueError(f"--text-field cannot collide with reserved output field {args.text_field!r}")

    records = read_jsonl(args.input_jsonl)
    states = [
        _prepare_batch_state(row, args.text_field, args.max_chars, idx)
        for idx, row in enumerate(records, start=1)
    ]
    record_ids = [
        _normalize_record_id(row.get(args.id_field), idx, args.id_field)
        for idx, row in enumerate(records, start=1)
    ]
    if len(set(record_ids)) != len(record_ids):
        seen: set[str] = set()
        dup = next(rid for rid in record_ids if rid in seen or seen.add(rid))
        raise ValueError(f"input JSONL contains duplicate record id {dup!r}")

    workers = args.concurrency if args.concurrency is not None else endpoint.workers
    started = perf_counter()
    if states:
        if args.if_configured:
            probe = evaluate_batch(
                endpoint.base_url,
                endpoint.model,
                PROBE_QUESTIONS,
                [PROBE_STATE],
                workers=1,
                max_rps=endpoint.max_rps,
                **endpoint.request_options(),
            )[0]
            if not probe.get("ok"):
                return _skip(f"endpoint unreachable or failed: {probe.get('error') or 'probe failed'}")
        results = evaluate_batch(
            endpoint.base_url,
            endpoint.model,
            questions,
            states,
            workers=workers,
            max_rps=endpoint.max_rps,
            cache_dir=args.cache_dir,
            cache_backend=args.cache_backend,
            cache_namespace=f"decide:{args.preset}",
            **endpoint.request_options(),
        )
    else:
        results = []

    output_rows: list[dict] = []
    ok_count = refused_count = failed_count = cached_count = 0
    metadata_fields = ("model", "api", "elapsed_ms", "usage", "cached", "cache_write_error")
    reserved = {args.text_field, args.id_field, "id", "ok", "answers", "error", "refusal", "judgment",
                *metadata_fields}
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
    if args.check:
        return _check(args)
    if args.probe or args.dry_run:
        raise ValueError("--probe and --dry-run require --check")
    presets = load_presets(args.rubrics_file)
    if args.list_presets:
        listing = {name: {"description": preset.get("description", ""),
                          "questions": [q["name"] for q in preset["questions"]]}
                   for name, preset in presets.items()}
        print(json.dumps(listing, indent=2, ensure_ascii=False))
        return 0
    if not args.preset:
        raise ValueError("--preset is required unless --list-presets or --check is passed")

    has_single = args.state is not None or args.state_file is not None
    has_batch = args.input_jsonl is not None or args.output_jsonl is not None
    if has_batch and has_single:
        raise ValueError("--input-jsonl/--output-jsonl cannot be combined with --state or --state-file")
    if args.input_jsonl is not None and args.output_jsonl is None:
        raise ValueError("--input-jsonl requires --output-jsonl")
    if args.output_jsonl is not None and args.input_jsonl is None:
        raise ValueError("--output-jsonl requires --input-jsonl")
    if not has_batch and not has_single:
        raise ValueError("supply --state, --state-file, or --input-jsonl with --output-jsonl")
    if not has_batch and (
        args.cache_dir is not None or args.cache_backend is not None or args.concurrency is not None
        or args.max_chars is not None or args.text_field != "text" or args.id_field != "id"
    ):
        raise ValueError("--cache-dir, --cache-backend, --concurrency, --max-chars, "
                         "--text-field, and --id-field require --input-jsonl")
    if args.cache_backend is not None and args.cache_dir is None:
        raise ValueError("--cache-backend requires --cache-dir")
    if args.preset not in presets:
        raise ValueError(f"unknown preset {args.preset!r}; available: {sorted(presets)}")

    try:
        endpoint = resolve_endpoint("rubric-judge", args.base_url, args.model, args.api, args.effort, args.workers,
                                    flag_provider=args.provider, flag_max_rps=args.max_rps)
    except EndpointNotConfigured:
        if args.if_configured:
            return _skip("rubric-judge is not configured (set HOA_RUBRIC_JUDGE_BASE_URL and "
                         "HOA_RUBRIC_JUDGE_MODEL, HOA_DECISION_*, or a provider shortcut to opt in)")
        raise
    if has_batch:
        return _decide_batch(args, presets[args.preset]["questions"], endpoint)

    raw = args.state_file.read_text(encoding="utf-8") if args.state_file else args.state
    try:
        state = json.loads(raw)
    except json.JSONDecodeError:
        state = raw
    try:
        report = evaluate_one(endpoint.base_url, endpoint.model, presets[args.preset]["questions"], state,
                              **endpoint.request_options())
    except (OSError, RuntimeError, ValueError) as exc:
        if args.if_configured:
            return _skip(f"endpoint unreachable or failed: {exc}")
        print(f"hoa decide: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    decide = subparsers.add_parser("decide", help="classify state using a decision rubric preset")
    decide.add_argument("--list-presets", action="store_true", help="list preset names and questions and exit")
    decide.add_argument("--if-configured", action="store_true", help="emit skipped JSON if the endpoint is unavailable")
    decide.add_argument("--preset", help="rubric preset name")
    state = decide.add_mutually_exclusive_group()
    state.add_argument("--state", help="inline JSON or text state")
    state.add_argument("--state-file", type=Path, help="JSON or text state file")
    decide.add_argument("--input-jsonl", type=Path, help="input JSONL file for concurrent batch scoring")
    decide.add_argument("--output-jsonl", type=Path, help="output JSONL path for batch scoring results")
    decide.add_argument("--cache-dir", type=Path, help="optional batch cache path (JSON directory or SQLite file)")
    decide.add_argument("--cache-backend", choices=CACHE_BACKENDS,
                        help="disk cache backend (default: SQLite for .sqlite/.db files, JSON otherwise)")
    decide.add_argument("--concurrency", type=int, help="batch concurrency override (defaults to configured workers)")
    decide.add_argument("--text-field", default="text", help="input JSONL field containing the state payload (default: text)")
    decide.add_argument("--id-field", default="id", help="input JSONL field used as the record id (default: id)")
    decide.add_argument(
        "--max-chars", type=int, default=None,
        help="optional character cap per batch input (default: none; preserve full input text)",
    )
    decide.add_argument("--rubrics-file", type=Path, help="override the bundled preset file")
    decide.add_argument("--provider", help="provider shortcut: openai, gemini, or typesafe")
    decide.add_argument("--base-url", help="decision endpoint base URL")
    decide.add_argument("--model", help="endpoint model identifier")
    decide.add_argument("--api", choices=SUPPORTED_APIS, help="wire API (default: decisions)")
    decide.add_argument("--effort", help="chat-completions reasoning effort (default: low)")
    decide.add_argument("--workers", type=int, help="configured endpoint worker count (default: 6)")
    decide.add_argument("--max-rps", type=float, help="max batch requests per second across workers (default: 4; 0 disables)")
    decide.add_argument("--check", action="store_true",
                        help="print resolved endpoint provenance without calling the endpoint")
    probe = decide.add_mutually_exclusive_group()
    probe.add_argument("--probe", action="store_true",
                       help="with --check, send one predicate to the endpoint and report latency")
    probe.add_argument("--dry-run", action="store_true",
                       help="with --check, validate configuration offline (the default)")
    decide.set_defaults(func=_decide)
