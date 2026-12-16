# Mining per-call speed from a Hermes install

## Which surface answers which question

| Surface | Carries | Limits |
|---|---|---|
| `$HERMES_HOME/logs/agent.log` (+ `.1 .2 …`) | one `API call … latency=<s>` line per model call, with the model id and the request's token counts | rotation-bounded (a few MB per file, so a busy install keeps ~2 days) — read the oldest file's first timestamp before promising a week |
| `$HERMES_HOME/state.db` → `session_model_usage` | per session × model: api_call_count, input, output, **reasoning**, cache-read tokens, first/last seen | aggregates only — no per-call latency, so it cannot answer a p50 |
| `$HERMES_HOME/logs/activity.jsonl` and hook logs | tool calls, not model calls | not a speed source |
| `$HERMES_HOME/profiles/*/` | the same surfaces for every other home | a quiet default is not the fleet; each home rotates on its own schedule |

Latency questions come from the log; volume and ratio questions from the DB. Use the DB to
cross-check a log parse, never as the latency source.

## Coverage check — do this before any period claim

For every log file you intend to use, print the first and last timestamp in it and the line count
per model. The usable window is the union over the files you actually have, per profile. If the
oldest file starts after the period you were asked about, say so and narrow the claim.

## Extraction

- Keep the matched raw lines as JSONL evidence and aggregate from that file in code — never tally by
  hand, and never re-parse with a different rule for the report than for the numbers.
- Split the line and read each field from its own labelled position (`latency=` etc.). A single
  greedy numeric pattern over the whole line pulls timestamps and thousands separators into the token
  counts and silently inflates the error rate you are about to report.
- Count errors strictly: match the status codes as whole tokens on lines that carry an error, not as
  substrings anywhere in a line.
- **Cross-check the parse**: sum parsed output tokens per day and compare against
  `session_model_usage` for the same model and day. Disagreement means the parse or the window is
  wrong, not that the model changed.

## Normalization — the two metrics, and when to use which

Bucket match (simplest, and what to quote):

    input band (e.g. ≥120k) × output band (e.g. 400–800)
    per period: n, p50/p90 latency, p50 out/latency

Two-parameter fit (more stable when samples are thin):

    latency ≈ F + out / R   over a wide input band
    R = steady-state decode rate; F = fixed part (queue + prefill + overhead)

Report both `out/latency` (what the user feels per call, prefill included) and `R` (steady-state
decode); they move together only when `F` is flat, so print `F` too and let the reader see which one
moved. A fit whose `R` swings between adjacent periods is noise — quote the bucket instead.

## Short-window comparison (minutes–hours)

When the ask is "the last 30 minutes vs before", the window is smaller than any single band cell, so
normalize harder:

- **Pin the cut to the last observed call**, not wall-clock now (the log lags; recent buckets come
  back empty otherwise). Windows are `[cut-30m, cut]` and the preceding 30m.
- **A minutes-scale p90 is a few dozen calls.** Count the long generations (`out > 10k`) and read the
  largest `out`/`latency` pair — one 40k-token generation moves the p90 by seconds and is not a
  serving regression. Report the count and the max, not just the percentile.
- **Read the input band before blaming decode.** If the window's input p50 is materially higher than
  the comparison window's, the latency and `out/latency` deltas are mostly `F` (prefill/queue), not a
  slower model. Print input p50 per window next to the latency columns.
- **Compare one fixed `input × output` cell** across both windows when both sides are populated. When
  a side is empty (an idle or differently-sized stretch), fit `latency ≈ F + out/R` over the whole
  input band for each side and compare `R` and `F` separately: `R` flat + `F` up = length/queue moved,
  not decode. Also fit **per input band** to show `F` climbing with input while `R` stays flat — that
  pair is the clean statement of "the model is not slower, the contexts are longer".
- Cross-day drift in the same fixed cell (p50 latency up, throughput down, `R` roughly flat) is the
  background contention signal, not a within-window change. Say which is which.

## Reasoning accounting

`total_decode_volume = out × (1 + reasoning/out)`, so a content-only rate understates throughput by
that factor. Compute the ratio per period from the DB rows (and per day, to show it is flat), and
quote the rate both ways when the reader will compare it against a probe that ran without effort.

A near-constant ratio is itself the evidence that "it got slower" is not "it thinks more".
