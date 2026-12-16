---
name: hermes-inference-speed-attribution
description: "Use when a hosted model seems slower: measure, attribute."
version: "0.1.0"
tags: []
related_skills: []
metadata:
  version: "0.1.0"
  areas: "software-development,research"
  targets: "runtime-agnostic"
  summary: "normalize the workload before comparing, separate prefill from decode, account for reasoning tokens, attribute with a concurrency control"
  summary_zh: "先归一化 workload，再分 prefill/decode，扣除思考 token，最后用并发对照归因"
  kind: "entry"
---

# Inference speed attribution

"The model got slower" is three claims wearing one sentence, and they have different owners: the
**decode rate** (serving/compute), the **prefill + queue** path (TTFT, context length, cache hit),
and the **workload mix** (input band, output band, reasoning volume, call volume). Decide which one
moved before measuring anything — a raw mean across a changing mix measures the mix, not the model.

## When to Use

| You hear / see | Do |
|---|---|
| "这个模型是不是变慢了" / "过去一周 inference 速度下降了吗" / a speed report request | §1 → §3, then §5 |
| "过去 30 分钟 / 近几小时该模型变慢了吗" | §1 (short-window recipe) → §5; probe only if the absolute is asked for |
| a latency number moved and someone blamed the provider | the three-claim split above first, then §1 |
| a relay's effort→cost ladder, wire shape, or a stream that returns nothing | skill `hermes-models`, its `model-endpoint-matrix` reference |
| a browser / site perf number moved | skill `web-performance-attribution` |

A verdict needs **period-over-period data from real calls**. A probe you control adds the current
*absolute*; without one the verdict is relative-only and must say so. A log-only answer is a valid
deliverable when the user asks for it (`只从 log 拿数据，不用 probe`) — then state plainly that no
absolute decode rate was measured, and still answer the relative question in the same §1→§5 shape.

## 1. Production first: mine the real calls

- Per-call latency is in the agent log line (`API call … latency=<s>`), one per model call, under
  `$HERMES_HOME/logs/agent.log`. Token totals per session live in `$HERMES_HOME/state.db`
  (`session_model_usage`: input / output / **reasoning** / cache tokens) — aggregates only.
- **Check coverage before claiming a period.** Log rotation bounds the window (rotation is per file
  size, so a busy install keeps ~2 days). Every profile has its own home and its own logs and DB, so
  a quiet default is not the fleet: scan `$HERMES_HOME/profiles/*/` and name the home whose window
  actually covers the period. A window shorter than the claim is a coverage gap, not a zero.
- **Normalize before comparing.** Fix the input band and the output band (bucket match), or fit
  `latency = fixed + out / rate` over a band of inputs wide enough to absorb noise; report the rate
  and the fixed part separately. Parse numbers by field name — a greedy digit pattern swallows
  timestamps and thousands separators into your token counts.
- Cross-check the parse against the DB's own per-day totals for the same model. Two independent
  sources agreeing is what makes a hand-parsed log trustworthy.
- Recipe, queries and normalization code:
  [`references/production-log-mining.md`](references/production-log-mining.md).

## 2. Account for reasoning tokens before calling it slower

Reasoning is generated (and billed) as tokens but is usually absent from the log's output-token
field, so total decode volume is `out × (1 + reasoning/out)` — commonly 1.6–1.8× on an effort-high lane.

- Compare the **ratio per period**: a flat ratio means the model is not "thinking more", so a
  throughput delta is real speed; a rising ratio means the metric moved with the workload.
- On a chat-completions relay the visible `content` stream stays empty until the reasoning phase
  ends, and reasoning is charged against `max_tokens` — a probe that watches only `content` deltas
  records no first token and reads as a hang.

## 3. Then a probe you control (the current absolute)

- Measure **TTFT and decode rate separately**. TTFT ≈ `a + input_tokens × per-token prefill`: sweep
  ≥3 context sizes and fit it. **Decode rate must be flat across context sizes** — if it falls with
  length, the relay batches by length and context length is itself a lever.
- **Match the production sampling config**: same effort, same transport, same model id. A no-effort
  probe and an effort-high production lane are two different machines, and comparing them invents a
  regression.
- **The concurrency control is the attribution lever**: the same request at 1, 2, 8 parallel. If
  sequential is at full speed and parallel degrades, the endpoint is healthy and the load is ours —
  then read the call volume for the same window. Our own ramp is the first suspect; the provider is
  the second.
- Re-runnable probe: [`scripts/probe-stream-speed.py`](scripts/probe-stream-speed.py) — TTFT, decode
  rate, `--ctx`, `--effort`, `--concurrency`; takes the credential from an env var and never prints it.

## 4. Exclude the cheap confounds

| Hypothesis | How to kill it |
|---|---|
| failures / retry storm | count 5xx + 429 per day from the same log; single digits per day is not a storm |
| workload mix | bucket match (§1); print the band's median input and output per period |
| "it thinks more now" | reasoning/output ratio per period (§2) |
| config or provider switched | the provider block and its backups: compare provider name and file mtime around the change point |
| our own queueing | concurrency control (§3) plus call volume for the window |

## 5. Report

- Structure: **verdict → production numbers with `n` per period → probe numbers → excluded
  hypotheses → what this cannot distinguish → one recommended action**.
- Every number carries its population and its instrument (`p50 over n=5876 matched calls`). State the
  limit plainly: a shared relay cannot separate our load from other tenants' load, and one
  sequential probe proves the endpoint is *not* degraded — not that it is unchanged.
- Chart the delta over time: p50/p90 latency, throughput, and **call volume as its own panel** — the
  volume panel is what makes a step legible. Render with `uv run` + PEP 723 inline deps (matplotlib
  is rarely installed system-wide) and set the CJK font explicitly (`Noto Sans CJK SC`), or ZH labels
  render as tofu.
- Deliverable shape: chat gets the conclusion, the numbers and one action; the long form plus the
  extracted data, probe scripts and chart go to `~/claw/tasks/<date>/<task>/` (raw evidence in
  `evidence/`).

## Pitfalls

- Comparing two periods' raw means while the workload changed — bucket or fit first.
- Calling a minutes-scale window slower without counting its long generations: a 30-minute p90 is set
  by a few dozen calls, so a single 40k-token generation reads as a tail regression. Count `out > 10k`
  calls and read the window's input band first (recipe: `references/production-log-mining.md`).
- Pinning a "last N minutes" window to wall-clock *now* while the log lags: recent buckets come back
  empty. Pin the cut to the **last observed call timestamp**.
- Reading the log's output-token field as total decode volume; reasoning tokens are separate and may
  be the majority of it.
- Declaring a week-over-week change from a log window shorter than the week. Read each file's own
  date range and each profile's home before quoting a period.
- Probing without the production effort (or transport) and reporting the difference as a regression.
- Watching only `content` deltas on an effort-enabled stream: no TTFT is recorded and the run reads
  as a hang — count `reasoning_content` deltas too.
- Blaming the model when the sequential probe shows full speed; that result points at contention,
  and the next question is whose.
- Reporting a point estimate with no `n`, or a p50 taken from a handful of sparse-band calls.
- Scaling one observation into "the week": per-day series, or per-period aggregates that name `n`.
