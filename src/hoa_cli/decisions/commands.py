import argparse
import json
import sys
from pathlib import Path

from ..config import ConfigError, EndpointNotConfigured, Resolved, SUPPORTED_APIS, resolve_endpoint
from .client import evaluate_one
from .rubric import load_presets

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
        "api_key": row("api_key", secret=True),
    }


def _check(args: argparse.Namespace) -> int:
    try:
        endpoint = resolve_endpoint("rubric-judge", args.base_url, args.model, args.api, args.effort, args.workers,
                                    flag_provider=args.provider)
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
    if args.state is None and args.state_file is None:
        raise ValueError("supply exactly one of --state or --state-file")

    try:
        endpoint = resolve_endpoint("rubric-judge", args.base_url, args.model, args.api, args.effort, args.workers,
                                    flag_provider=args.provider)
    except EndpointNotConfigured:
        if args.if_configured:
            return _skip("rubric-judge is not configured (set HOA_RUBRIC_JUDGE_BASE_URL and "
                         "HOA_RUBRIC_JUDGE_MODEL, HOA_DECISION_*, or a provider shortcut to opt in)")
        raise
    if args.preset not in presets:
        raise ValueError(f"unknown preset {args.preset!r}; available: {sorted(presets)}")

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
    decide.add_argument("--rubrics-file", type=Path, help="override the bundled preset file")
    decide.add_argument("--provider", help="provider shortcut: openai, gemini, or typesafe")
    decide.add_argument("--base-url", help="decision endpoint base URL")
    decide.add_argument("--model", help="endpoint model identifier")
    decide.add_argument("--api", choices=SUPPORTED_APIS, help="wire API (default: decisions)")
    decide.add_argument("--effort", help="chat-completions reasoning effort (default: low)")
    decide.add_argument("--workers", type=int, help="configured endpoint worker count")
    decide.add_argument("--check", action="store_true",
                        help="print resolved endpoint provenance without calling the endpoint")
    probe = decide.add_mutually_exclusive_group()
    probe.add_argument("--probe", action="store_true",
                       help="with --check, send one predicate to the endpoint and report latency")
    probe.add_argument("--dry-run", action="store_true",
                       help="with --check, validate configuration offline (the default)")
    decide.set_defaults(func=_decide)
