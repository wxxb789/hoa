# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Measure TTFT and decode rate of a chat-completions model you control.

Streams with include_usage, timestamps the first delta of each kind, and reports what attribution
needs: total tokens/s and content-only tokens/s, both excluding TTFT. The credential is read from an
env var and never printed, logged or echoed.

  uv run probe-stream-speed.py --url $RELAY --key-env $KEYVAR --model <id> --ctx 2000
  uv run probe-stream-speed.py ... --ctx 2000 66000 130000        # context sweep; decode must stay flat
  uv run probe-stream-speed.py ... --effort high --ctx 2000      # match the production lane
  uv run probe-stream-speed.py ... --concurrency 8              # the attribution control

Context sizes are approximate filler; the reported prompt_tokens is authoritative. Read
usage_source on the first run: "deltas(approx)" means the relay sent no usage block and the token
counts are estimates.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

FILLER = (
    "The quick brown fox jumps over the lazy dog while the archive is rebuilt in the "
    "background and nobody reads the log. "
)


def make_prompt(target_tokens: int, task: str) -> str:
    pad = max(0, (target_tokens - 40) * 4)  # ~4 chars/token for English filler
    body = (FILLER * (pad // len(FILLER) + 1))[:pad]
    return body + "\n\n" + task


def stream_once(args, prompt: str, tag: str) -> dict:
    body = {
        "model": args.model,
        "max_tokens": args.max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": prompt}],
    }
    if args.effort:
        body["reasoning_effort"] = args.effort
    req = urllib.request.Request(
        args.url.rstrip("/") + "/chat/completions",
        method="POST",
        data=json.dumps(body).encode(),
    )
    req.add_header("Authorization", "Bearer " + os.environ[args.key_env])
    req.add_header("Content-Type", "application/json")

    t0 = time.monotonic()
    ttft_any = ttft_content = None
    n_content = n_reason = 0
    usage: dict = {}
    with urllib.request.urlopen(req, timeout=args.timeout) as resp:
        for raw in resp:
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
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                has_content = bool(delta.get("content"))
                has_reason = bool(delta.get("reasoning_content"))
                n_content += has_content
                n_reason += has_reason
                # Count reasoning deltas too: an effort-enabled lane emits no content until the
                # reasoning phase ends, so a content-only TTFT reads as a hang.
                if ttft_any is None and (has_content or has_reason):
                    ttft_any = time.monotonic() - t0
                if ttft_content is None and has_content:
                    ttft_content = time.monotonic() - t0
    total = time.monotonic() - t0

    if usage:
        total_tokens = usage.get("completion_tokens", 0)
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
        source = "usage"
    else:
        total_tokens, reasoning, source = n_content + n_reason, n_reason, "deltas(approx)"

    row = {
        "tag": tag,
        "prompt_tokens": usage.get("prompt_tokens"),
        "total_tokens": total_tokens,
        "reasoning_tokens": reasoning,
        "ttft_any_ms": round(ttft_any * 1000) if ttft_any is not None else None,
        "ttft_content_ms": round(ttft_content * 1000) if ttft_content is not None else None,
        "total_s": round(total, 2),
        "usage_source": source,
    }
    decode_s = (total - ttft_any) if ttft_any is not None else None
    if decode_s and decode_s > 0:
        row["total_tps"] = round(total_tokens / decode_s)
        row["content_tps"] = round((total_tokens - reasoning) / decode_s)
    return row


def main() -> int:
    p = argparse.ArgumentParser(description="measure TTFT and decode rate of a chat-completions model")
    p.add_argument("--url", required=True, help="provider base_url; '/chat/completions' is appended")
    p.add_argument("--key-env", required=True, help="env var holding the credential (never printed)")
    p.add_argument("--model", required=True)
    p.add_argument("--ctx", type=int, nargs="+", default=[2000], help="approx input sizes; swept in series")
    p.add_argument("--effort", default=None, help="reasoning_effort to send; match the production lane")
    p.add_argument("--concurrency", type=int, default=1, help="parallel copies of --ctx[0]")
    p.add_argument("--max-tokens", type=int, default=900)
    p.add_argument("--task", default="Output the integers 1 to 400 separated by single spaces.")
    p.add_argument("--timeout", type=int, default=900)
    args = p.parse_args()

    if args.key_env not in os.environ:
        print(f"env var {args.key_env} is not set — export it; never pass the key as an argument", file=sys.stderr)
        return 2

    rows: list[dict] = []
    if args.concurrency > 1:
        prompt = make_prompt(args.ctx[0], args.task)
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = [
                pool.submit(stream_once, args, prompt, f"conc{args.concurrency}-{i}")
                for i in range(args.concurrency)
            ]
            for future in futures:
                rows.append(future.result())
    else:
        for ctx in args.ctx:
            rows.append(stream_once(args, make_prompt(ctx, args.task), f"ctx{ctx}"))

    for row in rows:
        print(json.dumps(row), flush=True)

    for key in ("total_tps", "content_tps", "ttft_any_ms"):
        values = [r[key] for r in rows if r.get(key) is not None]
        if values:
            print(f"# median {key} = {statistics.median(values)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
