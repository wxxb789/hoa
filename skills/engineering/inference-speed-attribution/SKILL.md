---
name: inference-speed-attribution
description: >-
  Diagnose why an LLM endpoint feels slower: split decode throughput from prefill/queue TTFT and
  workload mix, account for reasoning tokens, mine normalized per-call logs, and run streaming
  context-sweep and concurrency probes. Not for browser timing (web-performance-attribution) or
  pass/fail campaigns (measurement-campaign-evidence).
metadata:
  revision: "1"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "normalize LLM workloads before comparing latency, separate prefill from decode, account for reasoning tokens, and attribute contention with a concurrency control"
  summary_zh: "LLM 推理变慢归因：先归一化工作负载、拆分 prefill 与 decode、计入思考 token、用并发对照定位拥塞"
  kind: "entry"
---

# Inference speed attribution

"The model got slower" combines three distinct claims with different owners: **decode rate**
(serving/compute), **prefill + queue** (TTFT, context length, cache hits), and **workload mix**
(input band, output band, reasoning volume, call volume). Split these before measuring — a raw mean
across a shifting mix measures the mix, not the model.

## When to Use

| You hear / see | Do |
|---|---|
| "Is this model slower than last week?" / speed regression report | §1 -> §3, then §5 |
| "Did this model slow down in the last 30 minutes / few hours?" | §1 (short-window recipe) -> §5; probe only if absolute speed is requested |
| A latency number moved and someone blamed the provider | Split the three claims above first, then §1 |
| Browser or web-page timing regressed | Use `web-performance-attribution` |

A verdict requires **period-over-period data from real calls**. A controlled probe adds the current
*absolute*; without one the verdict is relative-only and must state so. A log-only answer is valid
when requested — state plainly that no absolute decode rate was measured and keep the §1 -> §5 shape.

## 1. Production first: mine real calls

- Read per-call latency from the runtime's API-call log (e.g. `API call ... latency=<s>`) and
  aggregate token usage (input, output, **reasoning**, cache tokens) from the runtime's usage store.
- **Check coverage before claiming a period.** Log rotation bounds the window (size-based rotation
  often keeps only ~2 days on busy hosts). Scan all configured profile/log directories and name the
  exact date range covered. A window shorter than the asked period is a coverage gap, not a zero.
- **Normalize before comparing.** Bucket-match on fixed input and output bands, or fit
  `latency = F + out / R` over a wide input band; report steady-state decode `R` and fixed overhead
  `F` separately. Parse numbers by labeled field name — greedy digit patterns swallow timestamps and
  thousands separators.
- Cross-check parsed daily output totals against the usage store for the same model and day.
  Detailed queries and short-window normalization:
  [`references/production-log-mining.md`](references/production-log-mining.md).

## 2. Account for reasoning tokens before calling it slower

Reasoning tokens are generated and billed as decode volume, yet many call logs omit them from the
visible output-token field. Total decode volume is `out * (1 + reasoning / out)` (often 1.6-1.8x on
high-effort lanes).

- Compare the **reasoning/output ratio per period**: a flat ratio confirms a real speed delta; a
  rising ratio means the workload thinks longer per answer.
- On streaming chat-completions relays, visible `content` deltas stay empty until reasoning ends —
  a probe that watches only `content` deltas records no TTFT and reads as a hang.

## 3. Run a controlled streaming probe

- **Measure TTFT and decode rate separately.** Sweep >= 3 context sizes (`--ctx 2000 66000 130000`)
  to fit `TTFT ~= a + input_tokens * prefill_per_token`. Decode rate should stay flat across context
  sizes; if it drops with length, context length itself is a contention lever.
- **Match production sampling settings:** same model ID, transport, and reasoning effort. Comparing
  an unconfigured probe against an effort-high production lane invents a regression.
- **Use concurrency as the attribution control:** run the same prompt at concurrency 1, 2, 8.
  Healthy sequential speed paired with parallel degradation points to our own load/queueing first,
  then shared-relay contention.
- Re-runnable probe:
  `uv run scripts/probe_stream_speed.py --url "$HOA_INFERENCE_PROBE_URL" --key-env "$HOA_INFERENCE_PROBE_KEY_ENV" --model "<model-id>" --ctx 2000 66000 130000`
  (reads credentials strictly from the named env var and never prints them). Only if a script
  command fails (for example `uv` is not found), read
  [`references/troubleshooting.md`](references/troubleshooting.md).

## 4. Exclude cheap confounds

| Hypothesis | How to check |
|---|---|
| Failures / retry storm | Count 5xx and 429 status tokens per day from the same log |
| Workload mix shift | Bucket match (§1); print median input and output tokens per period |
| Higher reasoning volume | Compare reasoning/output ratio per period (§2) |
| Config or upstream route change | Check provider config and backup timestamps around the inflection point |
| Self-inflicted queueing | Concurrency sweep (§3) alongside call volume for the same window |

## 5. Report and configuration

- Structure: **verdict -> production numbers with `n` per period -> probe numbers -> excluded
  hypotheses -> limits (what cannot be distinguished) -> one recommended action**.
- Every number carries its population and instrument (`p50 over n=5876 matched calls`). State
  clearly that a shared relay cannot separate our load from other tenants' load.
- Write long-form reports, extracted JSONL, and charts under the configured artifacts directory
  (`HOA_ARTIFACTS_DIR` or `${XDG_CACHE_HOME:-~/.cache}/hoa/scratch/<repo>/<slug>/artifacts`).

Configuration resolution order: CLI flag -> `HOA_INFERENCE_PROBE_*` env var -> `[inference-speed-attribution]`
in `${XDG_CONFIG_HOME:-~/.config}/hoa/skills.toml` -> default:

| Key | Flag | Env var | Default |
|---|---|---|---|
| `url` | `--url` | `HOA_INFERENCE_PROBE_URL` | required |
| `key_env` | `--key-env` | `HOA_INFERENCE_PROBE_KEY_ENV` | required |
| `model` | `--model` | `HOA_INFERENCE_PROBE_MODEL` | required |
| `effort` | `--effort` | `HOA_INFERENCE_PROBE_EFFORT` | unset |
| `timeout` | `--timeout` | `HOA_INFERENCE_PROBE_TIMEOUT` | `900` |
