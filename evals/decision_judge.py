#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Run an eval rubric with the HOA_EVALS_* endpoint configuration.

Resolution order: flag, HOA_EVALS_* environment, evals/config.yaml, HOA_DECISION_*
environment, ~/.config/hoa/decision.yaml, provider shortcut, default.
Uses the presets and wire protocol shared with the hoa CLI.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# PEP 723 script invocation does not install the checkout's package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hoa_cli import config  # noqa: E402
from hoa_cli.config import SUPPORTED_APIS as SUPPORTED_APIS  # noqa: E402
from hoa_cli.decisions.client import DEFAULT_EFFORT as DEFAULT_EFFORT, evaluate_one as evaluate_one  # noqa: E402
from hoa_cli.decisions.rubric import load_presets  # noqa: E402

SKILL = "evals"
KEY_BASE_URL = "base_url"
KEY_MODEL = "model"
KEY_API = "api"
KEY_EFFORT = "effort"
KEY_API_KEY = "api_key"
API_DECISIONS = "decisions"
API_CHAT_COMPLETIONS = "chat-completions"
DEFAULT_API = API_DECISIONS


def load_rubrics(path: Path | str | None = None) -> dict[str, dict]:
    return load_presets(Path(path) if path is not None else None)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--preset", required=True, help="preset name from the bundled rubrics")
    state = parser.add_mutually_exclusive_group(required=True)
    state.add_argument("--state", help="inline JSON or text state")
    state.add_argument("--state-file", type=Path, help="path to JSON or text state file")
    parser.add_argument("--rubrics-file", type=Path, help="override the bundled rubrics")
    parser.add_argument("--provider", help="provider shortcut: openai, gemini, or typesafe")
    parser.add_argument("--base-url", help="decision endpoint base URL")
    parser.add_argument("--model", help="judge model ID")
    parser.add_argument("--api", help=f"wire API: {', '.join(SUPPORTED_APIS)} (default: {DEFAULT_API})")
    parser.add_argument("--effort", help=f"reasoning effort for chat-completions (default: {DEFAULT_EFFORT})")
    args = parser.parse_args(argv)

    try:
        endpoint = config.resolve_endpoint(
            SKILL, flag_base_url=args.base_url, flag_model=args.model, flag_api=args.api,
            flag_effort=args.effort, flag_provider=args.provider, default_api=DEFAULT_API,
        )
        presets = load_rubrics(args.rubrics_file)
        if args.preset not in presets:
            raise ValueError(f"unknown preset {args.preset!r}; available: {sorted(presets)}")
        raw_state = args.state_file.read_text(encoding="utf-8") if args.state_file else args.state
    except (OSError, config.ConfigError) as error:
        print(f"decision_judge: {error}", file=sys.stderr)
        return 2

    try:
        state_value = json.loads(raw_state)
    except json.JSONDecodeError:
        state_value = raw_state

    try:
        result = evaluate_one(endpoint.base_url, endpoint.model, presets[args.preset]["questions"], state_value,
                              **endpoint.request_options())
    except (OSError, RuntimeError, ValueError) as error:
        print(f"decision_judge: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
