"""Register local-history extraction and raw evidence commands."""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from .agy import AGY_DIR_ENV, default_agy_dir
from .enrich import enrich_history
from .steps import DEFAULT_BRIEF_CHARS, DEFAULT_LONG_READ_STREAK
from .trajectory import DEFAULT_MAX_SPAN_CHARS, SpanNotFound, extract_all, show_evidence


def _resolve_agy_roots(raw_roots: list[Path] | None) -> tuple[Path, ...]:
    if raw_roots:
        return tuple(default_agy_dir() if str(p) == "auto" else p for p in raw_roots)
    if (os.environ.get(AGY_DIR_ENV) or "").strip():
        return (default_agy_dir(),)
    return ()


def _extract(args: argparse.Namespace) -> int:
    summary = extract_all(
        args.out_dir,
        claude_roots=args.claude_root or (),
        omp_roots=args.omp_root or (),
        pi_roots=args.pi_root or (),
        codex_roots=args.codex_root or (),
        agy_roots=_resolve_agy_roots(args.agy_root),
        include_codex_subagents=args.include_codex_subagents,
        include_memories=args.include_memories,
        dedup_spans=not args.no_dedup_spans,
        min_lines=args.min_lines,
        cursor_file=args.cursor_file,
        allow_regex=args.allow_regex,
        deny_regex=args.deny_regex,
        model_regex=args.model_regex or (),
        provider_regex=args.provider_regex or (),
        redact_regexes=args.redact_regex or (),
        extra_high_signal=args.high_signal_regex or (),
        strip_prefix_regexes=args.strip_prefix_regex or (),
        attach_brief=args.attach_brief,
        brief_chars=args.brief_chars,
        long_read_streak=args.long_read_streak,
        since=args.since,
        max_span_chars=args.max_span_chars,
        omp_eval_telemetry=args.omp_eval_telemetry,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _show(args: argparse.Namespace) -> int:
    try:
        for line in show_evidence(
            args.spans,
            args.ids,
            context=args.context,
            max_line_chars=args.max_line_chars,
            output_format=args.format,
        ):
            print(line)
    except SpanNotFound as exc:
        print(f"show: {exc}", file=sys.stderr)
        return 1
    return 0


def _enrich(args: argparse.Namespace) -> int:
    summary = enrich_history(
        args.spans,
        args.outcomes,
        args.out,
        skeletons_path=args.skeletons,
        skeletons_out_path=args.skeletons_out,
        redact_regexes=args.redact_regex or (),
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    group = subparsers.add_parser(
        "history", help="extract and inspect local session history"
    )
    history = group.add_subparsers(dest="command", required=True)

    extract = history.add_parser(
        "extract", help="extract redacted L0 skeletons and L1 causal spans"
    )
    extract.add_argument(
        "--claude-root",
        type=Path,
        action="append",
        help="Claude Code projects root (repeatable)",
    )
    extract.add_argument(
        "--omp-root", type=Path, action="append", help="OMP sessions root (repeatable)"
    )
    extract.add_argument(
        "--pi-root", type=Path, action="append", help="Pi sessions root (repeatable)"
    )
    extract.add_argument(
        "--codex-root",
        type=Path,
        action="append",
        help="Codex history root (repeatable)",
    )
    extract.add_argument(
        "--agy-root",
        type=Path,
        action="append",
        help=f"Antigravity/Orca history root (repeatable; pass 'auto' or set {AGY_DIR_ENV} for default)",
    )
    extract.add_argument(
        "--include-codex-subagents",
        action="store_true",
        help="include all Codex subagent roles",
    )
    extract.add_argument(
        "--include-memories",
        action="store_true",
        help="also extract redacted Claude and Codex project memories into memories.jsonl",
    )
    extract.add_argument(
        "--no-dedup-spans",
        action="store_true",
        help="disable content-hash deduplication of identical spans across branched sessions",
    )
    extract.add_argument(
        "--min-lines",
        type=int,
        default=2,
        help="skip JSONL sessions with at most this many raw lines (default: 2)",
    )
    extract.add_argument(
        "--cursor-file",
        type=Path,
        help="read/update an incremental cursor (.json = v2 line-offset cursor, other = ISO timestamp)",
    )
    extract.add_argument(
        "--allow-regex",
        help="include matching project names or Codex working directories",
    )
    extract.add_argument(
        "--deny-regex",
        help="exclude matching project names or Codex working directories",
    )
    extract.add_argument(
        "--model-regex",
        action="append",
        help="keep sessions with an assistant turn whose model matches (repeatable; any pattern matches)",
    )
    extract.add_argument(
        "--provider-regex",
        action="append",
        help="keep sessions with an assistant turn whose provider matches (repeatable; any pattern matches)",
    )
    extract.add_argument(
        "--redact-regex", action="append", help="extra regex to redact before output"
    )
    extract.add_argument(
        "--high-signal-regex",
        action="append",
        help="keep output for additional matching tool commands",
    )
    extract.add_argument(
        "--strip-prefix-regex",
        action="append",
        help="regex stripped from the start of user prompts before extracting the task brief or user steps (repeatable)",
    )
    extract.add_argument(
        "--attach-brief",
        action="store_true",
        help="prepend a [TASK_BRIEF] block from the first real user instruction onto every emitted span",
    )
    extract.add_argument(
        "--brief-chars",
        type=int,
        default=DEFAULT_BRIEF_CHARS,
        help=f"max chars for extracted brief_excerpt and [TASK_BRIEF] (default: {DEFAULT_BRIEF_CHARS}; 0 disables)",
    )
    extract.add_argument(
        "--long-read-streak",
        type=int,
        default=DEFAULT_LONG_READ_STREAK,
        help=f"consecutive read-only tool calls required to emit a long_read_streak pivot (default: {DEFAULT_LONG_READ_STREAK}; 0 disables)",
    )
    extract.add_argument(
        "--since",
        type=datetime.fromisoformat,
        help="ISO date or datetime (naive = local time); keep sessions last modified at or after it",
    )
    extract.add_argument(
        "--max-span-chars",
        type=int,
        default=DEFAULT_MAX_SPAN_CHARS,
        help="target max chars per L1 span",
    )
    extract.add_argument(
        "--omp-eval-telemetry",
        action="store_true",
        help="collect opt-in OMP eval/PTC adoption and bash inline-script bypass telemetry",
    )
    extract.add_argument(
        "--out-dir", type=Path, required=True, help="scratch output directory"
    )
    extract.set_defaults(func=_extract)

    show = history.add_parser(
        "show", help="print the raw session lines or Codex SQLite items behind span ids"
    )
    show.add_argument(
        "--spans",
        type=Path,
        required=True,
        help="spans JSONL containing the ids (spans.jsonl or l1-candidates)",
    )
    show.add_argument(
        "--context", type=int, default=0, help="extra lines or ordinals on each side"
    )
    show.add_argument(
        "--max-line-chars", type=int, default=2000, help="truncate each printed line"
    )
    show.add_argument(
        "--format",
        choices=("raw", "readable"),
        default="raw",
        help="raw JSONL lines or readable user/assistant/error text (default: raw)",
    )
    show.add_argument(
        "ids",
        nargs="+",
        help="span ids, as printed in residual pools and scored ledgers",
    )
    show.set_defaults(func=_show)

    enrich = history.add_parser(
        "enrich",
        help="join external review/CI/orchestration outcomes onto extracted spans",
    )
    enrich.add_argument(
        "--spans",
        type=Path,
        required=True,
        help="input spans JSONL (for example spans.jsonl)",
    )
    enrich.add_argument(
        "--outcomes", type=Path, required=True, help="external outcomes JSONL"
    )
    enrich.add_argument(
        "--out", type=Path, required=True, help="output enriched spans JSONL"
    )
    enrich.add_argument(
        "--skeletons",
        type=Path,
        help="optional input skeletons JSONL to enrich alongside spans",
    )
    enrich.add_argument(
        "--skeletons-out",
        type=Path,
        help="output enriched skeletons JSONL (requires --skeletons)",
    )
    enrich.add_argument(
        "--redact-regex",
        action="append",
        help="extra regex to redact from outcome text before output",
    )
    enrich.set_defaults(func=_enrich)
