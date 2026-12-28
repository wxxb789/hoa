#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = ["pyyaml", "markdown-it-py"]
# ///
"""Judge the trigger (routing) eval suite against a configured endpoint.

Offline structure validation lives in run_trigger_evals.py. This script does the
judge pass: build the artifact catalog, ask a fresh-context judge which artifact
each request routes to, report per-case pass/fail, and optionally record a
baseline.

Configuration
-------------
No endpoint, model, effort, API mode or credential is compiled in. Every value
is resolved through hoa_cli.config in the documented order:

    CLI flag -> HOA_EVALS_* environment -> [evals] in $XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}
             (fallback ~/.config/hoa/skills.toml) -> HOA_DECISION_* environment
             -> $XDG_CONFIG_HOME/hoa/decision.{toml,json,yaml,yml} -> provider shortcut
             -> documented default

    key       flag         environment       default
    base_url  --base-url   HOA_EVALS_BASE_URL none (required)
    model     --model      HOA_EVALS_MODEL    none (required)
    effort    --effort     HOA_EVALS_EFFORT   low
    api       --api        HOA_EVALS_API      chat-completions
    api_key   (none)       HOA_EVALS_API_KEY  none (loopback only)
    provider  --provider   HOA_EVALS_PROVIDER none

`base_url` is the decision endpoint base URL. By default (`api: chat-completions`),
`/chat/completions` is appended unless the value already ends with it, and
`effort` is sent as the request's `reasoning_effort` and recorded in the
baseline. `--api decisions` (OpenAI), `--api gemini-decisions`, and
`--api systemone` (TypeSafe) append `/decisions`, `/decisions`, and
`/systemone` respectively unless the value already ends with it, and the judge
sends a single `choice` question over the visible catalog artifact names plus
`none`.

Without `base_url` and `model` the script exits 2, printing the keys it needs
and the config-file path. A malformed config file or unsupported `api` value
exits 2.
Usage
-----
    python evals/judge_trigger_evals.py [--limit N] [--json]
    python evals/judge_trigger_evals.py --record [--force]

`--record` writes evals/baseline.json only on an explicit request and only for
the full case set; an existing record is replaced only with `--force`. Before
writing, the proposed record is checked with the same rules the offline gate
applies (run_trigger_evals.baseline_errors). A run whose picks include transport
errors or non-catalog answers cannot be represented in the accepted schema, so
the file is left untouched and the script exits 2; a wrong-but-catalog pick is
an honest measurement and is recorded.

Exit codes: 0 every case passed, 1 at least one failed, 2 configuration/usage or
a record the offline gate would reject.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

EVALS = Path(__file__).resolve().parent
ROOT = EVALS.parent
sys.path.insert(0, str(ROOT / ".harness"))
sys.path.insert(0, str(ROOT / ".harness" / "lib"))
sys.path.insert(0, str(ROOT / "src"))

import generate_index as gi  # noqa: E402
import skill_metadata as sm  # noqa: E402
from hoa_cli import config  # noqa: E402
from hoa_cli.decisions.client import (  # noqa: E402
    chat_completions_url as _shared_chat_url,
    evaluate_one,
)
try:  # `python evals/judge_trigger_evals.py` puts evals/ on sys.path
    import run_trigger_evals as gate  # noqa: E402
except ModuleNotFoundError as error:  # imported as evals.judge_trigger_evals
    if error.name != "run_trigger_evals":
        raise
    from evals import run_trigger_evals as gate  # noqa: E402

SKILL = "evals"
KEY_BASE_URL = "base_url"
KEY_MODEL = "model"
KEY_EFFORT = "effort"
KEY_API = "api"
KEY_PROVIDER = "provider"
DEFAULT_EFFORT = "low"
API_CHAT_COMPLETIONS = "chat-completions"
API_DECISIONS = "decisions"
API_GEMINI_DECISIONS = "gemini-decisions"
API_SYSTEMONE = "systemone"
DEFAULT_API = API_CHAT_COMPLETIONS
SUPPORTED_APIS = config.SUPPORTED_APIS
MAX_WORKERS = 5
MAX_TOKENS = 2048
TIMEOUT = 120.0
BASELINE_PATH = EVALS / "baseline.json"
RECORDED_MODEL_LABEL = "recorded-judge"


class RecordError(ValueError):
    """A baseline record that cannot be written without losing an earlier one."""


def visible_catalog_rows(*, include_external: bool = True) -> list[tuple[str, str, str]]:
    """Return (name, type, description) for every visible runtime catalog skill."""
    rows: list[tuple[str, str, str]] = []
    for row in gi.collect():
        if row["type"] != "skill":
            continue
        targets = {part.strip() for part in str(row.get("targets", "")).split(",") if part.strip()}
        if "repo-only" in targets:
            continue
        skill_md = ROOT / row["path"] / "SKILL.md"
        _, fields = sm.parse_frontmatter(
            skill_md.read_text(encoding="utf-8"), allow_bom=True, allow_trailing_whitespace=True
        )
        if not isinstance(fields, dict) or fields.get("disable-model-invocation") is True:
            continue
        rows.append((row["name"], "skill", str(fields["description"]).strip()))
    if include_external:
        seen = {name for name, _, _ in rows}
        rows.extend(
            ext_row for ext_row in gate.external_catalog_rows(root=ROOT) if ext_row[0] not in seen
        )
    return rows


def catalog_text(*, include_external: bool = True) -> str:
    """Render visible HOA skills (plus optional external skills) using runtime descriptions."""
    return "\n".join(
        f"- {name} ({kind}): {description}"
        for name, kind, description in visible_catalog_rows(include_external=include_external)
    )


def catalog_choices(catalog: str) -> list[str]:
    """Extract artifact names from a rendered catalog_text() block, plus NO_MATCH."""
    names: list[str] = []
    for line in catalog.splitlines():
        if line.startswith("- ") and " (" in line:
            names.append(line[2:].split(" (", 1)[0])
    names.append(gate.NO_MATCH)
    return names

def build_prompt(catalog: str, request: str) -> str:
    return (
        "Route the user request to the best-fitting artifact, if any.\n\n"
        f"Catalog:\n{catalog}\n\n"
        f"User request: {request}\n\n"
        f"Reply with only the artifact name, or {gate.NO_MATCH} if no artifact applies."
    )


def chat_completions_url(base_url: str) -> str:
    """The chat-completions URL for an OpenAI-compatible base URL."""
    return _shared_chat_url(base_url)


def endpoint_host(base_url: str) -> str:
    """The recordable endpoint identity: host plus port, never userinfo/credentials."""
    parts = urlsplit(base_url)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{parts.port}" if parts.port is not None else host


def build_body(model: str, effort: str, prompt: str) -> dict:
    return {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": MAX_TOKENS,
        "reasoning_effort": effort,
    }


def route_questions(names: list[str]) -> list[dict]:
    return [{
        "name": "route",
        "type": "choice",
        "instructions": (
            "Route the user request to the best-fitting artifact, if any, "
            f"or {gate.NO_MATCH} if no artifact applies."
        ),
        "choices": [{"value": name} for name in names],
    }]


def parse_answer(payload: object) -> str:
    """Pull the artifact name out of one chat-completions reply."""
    if not isinstance(payload, dict):
        raise ValueError("response is not a JSON object")
    if payload.get("error"):
        raise ValueError(f"endpoint error: {payload['error']}")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("response has no choices")
    message = choices[0].get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise ValueError("response has no message content")
    return content.strip()


def judge_one(base_url: str, model: str, effort: str, api_key: str | None,
              catalog: str, request: str, *, api: str = DEFAULT_API) -> str:
    if api in (API_DECISIONS, API_GEMINI_DECISIONS, API_SYSTEMONE):
        state = f"Catalog:\n{catalog}\n\nUser request: {request}\n"
        result = evaluate_one(base_url, model, route_questions(catalog_choices(catalog)), state,
                              api=api, effort=effort, api_key=api_key, timeout=TIMEOUT)
        route = result["answers"]["route"]
        if route.get("type") == "refusal":
            raise ValueError("decision model refused to answer")
        return str(route["value"]).strip()
    if api != API_CHAT_COMPLETIONS:
        raise ValueError(f"unsupported api {api!r}")
    headers = {"content-type": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        chat_completions_url(base_url),
        data=json.dumps(build_body(model, effort, build_prompt(catalog, request))).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"HTTP {error.code}: request failed") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"request failed: {error.reason}") from error
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"response is not JSON: {error}") from error
    return parse_answer(payload)


def resolve_settings(args: argparse.Namespace, env: Mapping[str, str] | None = None) -> config.Endpoint:
    """Resolve the endpoint through the shared HOA_EVALS_*/HOA_DECISION_* chain."""
    environ = os.environ if env is None else env
    return config.resolve_endpoint(
        SKILL, flag_base_url=getattr(args, "base_url", None),
        flag_model=getattr(args, "model", None), flag_api=getattr(args, "api", None),
        flag_effort=getattr(args, "effort", None), flag_provider=getattr(args, "provider", None),
        default_api=DEFAULT_API, env=environ,
    )


def unconfigured_message(env: Mapping[str, str] | None = None) -> str:
    environ = os.environ if env is None else env
    path = config.config_path(SKILL, env=environ)
    rows = [
        ("base_url", "--base-url", config.env_name(SKILL, KEY_BASE_URL), None),
        ("model", "--model", config.env_name(SKILL, KEY_MODEL), None),
        ("effort", "--effort", config.env_name(SKILL, KEY_EFFORT), DEFAULT_EFFORT),
        ("api", "--api", config.env_name(SKILL, KEY_API), DEFAULT_API),
        ("provider", "--provider", config.env_name(SKILL, KEY_PROVIDER), ",".join(config.PROVIDERS)),
    ]
    lines = [
        "judge_trigger_evals: judge endpoint and model are not configured.",
        *(
            f"  {key:<9} {flag} / {variable}"
            + (f"  default: {default}" if default is not None else "")
            for key, flag, variable, default in rows
        ),
        f"config file: {path}",
        f"shared config: {config.shared_config_path(env=environ)} (HOA_DECISION_* environment)",
        "Set them in that file, in the environment, or with the flags.",
    ]
    return "\n".join(lines)

def baseline_record(cases: Sequence[object], model: str, effort: str, base_url: str,
                    results: Sequence[dict], *, api: str = DEFAULT_API) -> dict:
    return {
        "case_count": len(cases),
        "model": RECORDED_MODEL_LABEL,
        "api": api,
        "effort": effort if api == API_CHAT_COMPLETIONS else "n/a",
        "passed": sum(1 for result in results if result["passed"]),
        "total": len(results),
        "judge_endpoint_host": endpoint_host(base_url),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "per_case": [
            {"id": result["id"], "pick": result["pick"], "passed": result["passed"]}
            for result in results
        ],
    }

def record_baseline(record: dict, *, path: str | Path | None = None, force: bool = False) -> Path:
    """Write the record atomically; never replace an earlier one without force."""
    target = Path(BASELINE_PATH if path is None else path)
    if target.exists() and not force:
        raise RecordError(f"{target} already exists; pass --force to replace it")
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".baseline-",
                                         suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    return target


def load_cases() -> list[dict]:
    data = json.loads((EVALS / "trigger-cases.json").read_text(encoding="utf-8"))
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("trigger-cases.json has no non-empty cases list")
    return cases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--limit", type=int, default=0,
                        help="judge only the first N cases (0 = all cases)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable results")
    parser.add_argument("--record", action="store_true",
                        help=f"write {BASELINE_PATH.relative_to(ROOT)} for the full run")
    parser.add_argument("--force", action="store_true",
                        help="with --record, replace an existing baseline record")
    parser.add_argument("--provider", default=None,
                        help="provider shortcut: openai, gemini, or typesafe")
    parser.add_argument("--base-url", default=None,
                        help="decision endpoint base URL (flag beats env and config)")
    parser.add_argument("--model", default=None,
                        help="judge model name (flag beats env and config)")
    parser.add_argument("--effort", default=None,
                        help=f"judge effort, sent as reasoning_effort (default: {DEFAULT_EFFORT})")
    parser.add_argument("--api", default=None,
                        help=f"judge wire API: {', '.join(SUPPORTED_APIS)} (default: {DEFAULT_API})")
    parser.add_argument("--include-external", action=argparse.BooleanOptionalAction, default=True,
                        help="include visible external skills from catalog/external-skills.yaml (default: true)")
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error("--limit must be >= 0")
    if args.force and not args.record:
        parser.error("--force only applies with --record")
    if args.record and args.limit:
        parser.error("--record needs the full case set; drop --limit")
    if args.record and not args.include_external:
        parser.error("--record needs the full catalog and case set; drop --no-include-external")

    try:
        endpoint = resolve_settings(args)
    except config.EndpointNotConfigured:
        print(unconfigured_message(), file=sys.stderr)
        return 2
    except config.ConfigError as error:
        print(f"judge_trigger_evals: {error}", file=sys.stderr)
        return 2
    target = Path(BASELINE_PATH)
    if args.record and target.exists() and not args.force:
        print(f"judge_trigger_evals: {target} already exists; pass --force to replace it",
              file=sys.stderr)
        return 2

    try:
        cases = load_cases()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"judge_trigger_evals: cannot read trigger-cases.json: {error}",
              file=sys.stderr)
        return 1
    catalog = catalog_text(include_external=args.include_external)
    catalog_names = set(catalog_choices(catalog)) - {gate.NO_MATCH}
    skipped_cases: list[dict] = []
    if not args.include_external:
        cases, skipped_cases = gate.filter_cases_for_catalog(cases, catalog_names)
        if skipped_cases:
            print(
                f"judge_trigger_evals: skipped {len(skipped_cases)} external-target case(s) "
                "in HOA-only mode",
                file=sys.stderr,
            )
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("judge_trigger_evals: no cases to judge", file=sys.stderr)
        return 1
    if args.record and skipped_cases:
        print("judge_trigger_evals: cannot --record a filtered/partial case set", file=sys.stderr)
        return 2

    def run_case(case: dict) -> dict:
        try:
            pick = judge_one(endpoint.base_url, endpoint.model, endpoint.effort, endpoint.api_key,
                             catalog, case["request"], api=endpoint.api)
            passed = pick in case["must_pick"]
        except Exception as error:  # per-case failure, never aborts the batch
            pick, passed = f"error: {error}", False
        return {"id": case["id"], "pick": pick,
                "must_pick": case["must_pick"], "passed": passed}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        results = list(executor.map(run_case, cases))

    passed = sum(result["passed"] for result in results)
    if args.json:
        print(json.dumps({"passed": passed, "total": len(results), "results": results},
                         indent=2, ensure_ascii=False))
    else:
        for result in results:  # input order, not completion order
            mark = "PASS" if result["passed"] else "FAIL"
            print(f"{mark} {result['id']}: picked {result['pick']!r} "
                  f"(want {result['must_pick']})")
        print(f"\n{passed}/{len(results)} passed")

    if args.record:
        record = baseline_record(cases, endpoint.model, endpoint.effort, endpoint.base_url,
                                 results, api=endpoint.api)
        rejected = gate.baseline_errors(cases, record, catalog=catalog_names)
        if rejected:
            print("judge_trigger_evals: the run's failures cannot be represented in "
                  "the accepted baseline schema (typically transport errors or "
                  "non-catalog answers); re-run the judge instead of replacing an "
                  "earlier measurement:", file=sys.stderr)
            for error in rejected:
                print(f"  {error}", file=sys.stderr)
            print(f"judge_trigger_evals: {target} was not written", file=sys.stderr)
            return 2
        try:
            written = record_baseline(record, force=args.force)
        except (OSError, RecordError) as error:
            print(f"judge_trigger_evals: cannot record baseline: {error}", file=sys.stderr)
            return 2
        print(f"judge_trigger_evals: wrote {written}", file=sys.stderr)

    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
