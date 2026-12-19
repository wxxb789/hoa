#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Measure TTFT and decode rate of a chat-completions model you control.

Streams with include_usage, timestamps the first delta of each kind (reasoning + content),
and reports total tokens/s and content-only tokens/s excluding TTFT. Credentials are read
strictly from the named environment variable and never printed or logged.

Configuration resolution order:
    CLI flag -> HOA_INFERENCE_PROBE_* env var -> ~/.config/hoa/skills.{toml,json,yaml,yml}
    [inference-speed-attribution] -> default.

Usage:
    uv run scripts/probe_stream_speed.py --url "$RELAY" --key-env "$KEYVAR" --model "<id>" --ctx 2000
    uv run scripts/probe_stream_speed.py ... --ctx 2000 66000 130000
    uv run scripts/probe_stream_speed.py ... --effort high --concurrency 8
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import tomllib
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from collections.abc import Callable, Iterable

FILLER = (
    "The quick brown fox jumps over the lazy dog while the archive is rebuilt in the "
    "background and nobody reads the log. "
)

CONFIG_SECTION = "inference-speed-attribution"
CONFIG_STEM_SUFFIXES = (".toml", ".json", ".yaml", ".yml")


class ConfigError(ValueError):
    """Raised when HOA user skill configuration is malformed or ambiguous."""


def _parse_simple_yaml_section(text: str, path: Path) -> dict[str, object]:
    """Parse top-level [section]: scalar-mapping YAML using stdlib only."""
    data: dict[str, dict[str, object]] = {}
    current: str | None = None
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent == 0:
            if ":" not in stripped:
                raise ConfigError(f"{path}:{lineno}: invalid YAML line")
            key, _, rest = stripped.partition(":")
            key = key.strip().strip("'\"")
            rest = rest.strip()
            if rest and not rest.startswith("#"):
                current = None
                continue
            current = key
            data.setdefault(current, {})
        elif current is not None:
            if ":" not in stripped:
                raise ConfigError(f"{path}:{lineno}: invalid YAML mapping entry")
            k, _, v = stripped.partition(":")
            k = k.strip().strip("'\"")
            v = v.strip()
            if not v or v.startswith("#"):
                continue
            if (v.startswith('"') and v.endswith('"')) or (
                v.startswith("'") and v.endswith("'")
            ):
                val: object = v[1:-1]
            else:
                val = v.split("#", 1)[0].strip()
            data[current][k] = val
    return data


def _resolve_config_file(config_path: Path | None) -> Path | None:
    if config_path is not None:
        return config_path if config_path.is_file() else None
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    cfg_dir = base / "hoa"
    present = [
        cfg_dir / f"skills{suffix}"
        for suffix in CONFIG_STEM_SUFFIXES
        if (cfg_dir / f"skills{suffix}").is_file()
    ]
    if len(present) > 1:
        names = ", ".join(p.name for p in present)
        raise ConfigError(
            f"{cfg_dir}: multiple skills config formats present ({names}); keep only one"
        )
    return present[0] if present else None


def load_skill_config(config_path: Path | None = None) -> dict[str, object]:
    """Read optional [inference-speed-attribution] keys from HOA user skills.{toml,json,yaml,yml}."""
    resolved = _resolve_config_file(config_path)
    if resolved is None:
        return {}
    try:
        raw_text = resolved.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError(f"{resolved}: failed to read config ({exc})") from exc

    suffix = resolved.suffix.lower()
    try:
        if suffix == ".toml":
            data: object = tomllib.loads(raw_text)
        elif suffix == ".json":
            data = json.loads(raw_text)
        elif suffix in (".yaml", ".yml"):
            data = _parse_simple_yaml_section(raw_text, resolved)
        else:
            raise ConfigError(f"{resolved}: unsupported config format {suffix!r}")
    except (tomllib.TOMLDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{resolved}: invalid {suffix} config ({exc})") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"{resolved}: top-level config must be a mapping")
    if CONFIG_SECTION not in data:
        return {}
    section = data[CONFIG_SECTION]
    if not isinstance(section, dict):
        raise ConfigError(
            f"{resolved}: section [{CONFIG_SECTION}] must be a table/mapping"
        )
    return section


def resolve_setting(
    cli_value: str | None,
    env_name: str,
    config: dict[str, object],
    config_key: str,
    default: str | None = None,
) -> str | None:
    if cli_value is not None and str(cli_value).strip():
        return str(cli_value).strip()
    env_val = os.environ.get(env_name, "").strip()
    if env_val:
        return env_val
    cfg_val = config.get(config_key)
    if cfg_val is not None and str(cfg_val).strip():
        return str(cfg_val).strip()
    return default


def make_prompt(target_tokens: int, task: str) -> str:
    pad = max(0, (target_tokens - 40) * 4)  # ~4 chars/token for English filler
    body = (FILLER * (pad // len(FILLER) + 1))[:pad]
    return body + "\n\n" + task


def parse_sse_stream(
    lines: Iterable[bytes],
    *,
    tag: str,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    """Parse SSE JSON chunks from a chat-completions stream and compute TTFT/decode metrics."""
    t0 = clock()
    ttft_any: float | None = None
    ttft_content: float | None = None
    n_content = 0
    n_reason = 0
    usage: dict[str, object] = {}

    for raw in lines:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            chunk = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or {}
            if not isinstance(delta, dict):
                continue
            has_content = bool(delta.get("content"))
            has_reason = bool(delta.get("reasoning_content"))
            n_content += int(has_content)
            n_reason += int(has_reason)
            # Count reasoning deltas too: an effort-enabled lane emits no content until the
            # reasoning phase ends, so a content-only TTFT reads as a hang.
            need_any = ttft_any is None and (has_content or has_reason)
            need_content = ttft_content is None and has_content
            if need_any or need_content:
                elapsed = clock() - t0
                if need_any:
                    ttft_any = elapsed
                if need_content:
                    ttft_content = elapsed

    total = clock() - t0

    if usage:
        raw_total = usage.get("completion_tokens")
        total_tokens = int(raw_total) if isinstance(raw_total, (int, float)) else 0
        details = usage.get("completion_tokens_details")
        raw_reason = (
            details.get("reasoning_tokens") if isinstance(details, dict) else None
        )
        reasoning = int(raw_reason) if isinstance(raw_reason, (int, float)) else 0
        source = "usage"
    else:
        total_tokens, reasoning, source = (
            n_content + n_reason,
            n_reason,
            "deltas(approx)",
        )

    row: dict[str, object] = {
        "tag": tag,
        "prompt_tokens": usage.get("prompt_tokens"),
        "total_tokens": total_tokens,
        "reasoning_tokens": reasoning,
        "ttft_any_ms": round(ttft_any * 1000) if ttft_any is not None else None,
        "ttft_content_ms": round(ttft_content * 1000)
        if ttft_content is not None
        else None,
        "total_s": round(total, 2),
        "usage_source": source,
    }
    decode_s = (total - ttft_any) if ttft_any is not None else None
    if decode_s and decode_s > 0:
        row["total_tps"] = round(total_tokens / decode_s)
        row["content_tps"] = round((total_tokens - reasoning) / decode_s)
    return row


def build_endpoint_url(url: str) -> str:
    stripped = url.rstrip("/")
    if stripped.endswith("/chat/completions"):
        return stripped
    return stripped + "/chat/completions"


def stream_once(
    *,
    url: str,
    api_key: str,
    model: str,
    max_tokens: int,
    effort: str | None,
    timeout: int,
    prompt: str,
    tag: str,
) -> dict[str, object]:
    body: dict[str, object] = {
        "model": model,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": prompt}],
    }
    if effort:
        body["reasoning_effort"] = effort
    req = urllib.request.Request(
        build_endpoint_url(url),
        method="POST",
        data=json.dumps(body).encode("utf-8"),
    )
    req.add_header("Authorization", "Bearer " + api_key)
    req.add_header("Content-Type", "application/json")

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return parse_sse_stream(resp, tag=tag)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Measure TTFT and decode rate of a chat-completions model"
    )
    p.add_argument(
        "--url", default=None, help="Provider base_url; '/chat/completions' is appended"
    )
    p.add_argument(
        "--key-env", default=None, help="Env var holding the credential (never printed)"
    )
    p.add_argument("--model", default=None, help="Target model ID")
    p.add_argument(
        "--ctx",
        type=int,
        nargs="+",
        default=[2000],
        help="Approx input sizes; swept in series",
    )
    p.add_argument(
        "--effort",
        default=None,
        help="reasoning_effort to send; match the production lane",
    )
    p.add_argument(
        "--concurrency", type=int, default=1, help="Parallel copies of --ctx[0]"
    )
    p.add_argument("--max-tokens", type=int, default=900)
    p.add_argument(
        "--task", default="Output the integers 1 to 400 separated by single spaces."
    )
    p.add_argument("--timeout", type=int, default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_skill_config()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.concurrency < 1:
        print(
            f"invalid --concurrency {args.concurrency}: must be >= 1", file=sys.stderr
        )
        return 2

    url = resolve_setting(args.url, "HOA_INFERENCE_PROBE_URL", cfg, "url")
    key_env = resolve_setting(
        args.key_env, "HOA_INFERENCE_PROBE_KEY_ENV", cfg, "key_env"
    )
    model = resolve_setting(args.model, "HOA_INFERENCE_PROBE_MODEL", cfg, "model")
    effort = resolve_setting(args.effort, "HOA_INFERENCE_PROBE_EFFORT", cfg, "effort")
    timeout_raw = resolve_setting(
        str(args.timeout) if args.timeout is not None else None,
        "HOA_INFERENCE_PROBE_TIMEOUT",
        cfg,
        "timeout",
        "900",
    )
    try:
        timeout = int(timeout_raw or "900")
    except ValueError:
        print(
            f"invalid timeout {timeout_raw!r}: must be a positive integer",
            file=sys.stderr,
        )
        return 2
    if timeout <= 0:
        print(f"invalid timeout {timeout}: must be > 0", file=sys.stderr)
        return 2

    missing = [
        name
        for name, val in (("--url", url), ("--key-env", key_env), ("--model", model))
        if not val
    ]
    if missing:
        print(f"missing required setting(s): {', '.join(missing)}", file=sys.stderr)
        return 2

    assert url is not None and key_env is not None and model is not None
    api_key = os.environ.get(key_env, "").strip()
    if not api_key:
        print(
            f"env var {key_env} is not set or empty -- export it; never pass the key as an argument",
            file=sys.stderr,
        )
        return 2

    rows: list[dict[str, object]] = []
    if args.concurrency > 1:
        prompt = make_prompt(args.ctx[0], args.task)
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = [
                pool.submit(
                    stream_once,
                    url=url,
                    api_key=api_key,
                    model=model,
                    max_tokens=args.max_tokens,
                    effort=effort,
                    timeout=timeout,
                    prompt=prompt,
                    tag=f"conc{args.concurrency}-{i}",
                )
                for i in range(args.concurrency)
            ]
            for future in futures:
                rows.append(future.result())
    else:
        for ctx in args.ctx:
            rows.append(
                stream_once(
                    url=url,
                    api_key=api_key,
                    model=model,
                    max_tokens=args.max_tokens,
                    effort=effort,
                    timeout=timeout,
                    prompt=make_prompt(ctx, args.task),
                    tag=f"ctx{ctx}",
                )
            )

    for row in rows:
        print(json.dumps(row), flush=True)

    for key in ("total_tps", "content_tps", "ttft_any_ms"):
        values = [float(v) for r in rows if isinstance((v := r.get(key)), (int, float))]
        if values:
            print(f"# median {key} = {statistics.median(values)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
