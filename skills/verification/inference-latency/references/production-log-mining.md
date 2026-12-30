# Mining per-call inference speed from production logs

## Which surface answers which question

| Surface | Carries | Limits |
|---|---|---|
| Per-call API log (e.g. `<runtime-state>/logs/agent.log` + rotated `.1 .2 ...`) | One line per model call with timestamp, model ID, token counts, and `latency=<s>` | Size-based rotation often retains only ~2 days on busy hosts — inspect the oldest file's first timestamp before claiming a week |
| Usage database / metrics table (e.g. `session_model_usage`) | Per-session x model aggregates: call count, input, output, **reasoning**, cache-read tokens, first/last seen | Aggregates only — no per-call latency, so it cannot compute p50/p90 |
| Tool / hook activity logs | Tool executions, not model API calls | Not an inference speed source |
| Per-profile runtime directories | Independent logs and usage stores per profile/worker | A quiet default directory is not the fleet; scan every active profile directory |

Latency questions come from per-call logs; volume and reasoning ratios come from the usage store.
Use the usage store to cross-check a log parse, never as a latency source.

## Coverage check — run before any period claim

For every log file included, print its first timestamp, last timestamp, and matched line count per
model. The usable window is the union over files actually inspected per profile. If the oldest file
starts after the asked period, report the coverage gap and narrow the claim.

## Extraction

- Write matched raw records to JSONL evidence and aggregate in code — never tally by hand or
  re-parse with a different rule for the summary.
- Parse each value from its labeled field position (`latency=`, `input=`, `output=`). Greedy numeric
  patterns pull timestamps and comma-separated counts into token totals.
- Count HTTP errors strictly as whole status tokens (`429`, `5xx`) on error lines, not arbitrary
  digit substrings.
- **Cross-check the parse:** sum parsed output tokens per day and compare against the usage store
  for the same model and day. Disagreement means a parse bug or window mismatch, not a model change.

## Normalization — bucket match vs two-parameter fit

Bucket match (clearest to quote):

```text
input band (e.g. >= 120k) x output band (e.g. 400-800)
per period: n, p50/p90 latency, p50 out/latency
```

Two-parameter fit (more stable when samples are thin):

```text
latency ~= F + out / R   over a wide input band
R = steady-state decode rate; F = fixed part (queue + prefill + overhead)
```

Report both `out/latency` (user-perceived rate including prefill) and `R` (steady-state decode)
alongside `F`. If `R` swings wildly across adjacent periods, quote the bucket match instead.

## Short-window comparison (minutes to hours)

When asked about "the last 30 minutes vs before":

- **Pin the cut to the last observed call timestamp**, not wall-clock *now*, so log flush lag does
  not create empty trailing buckets. Compare `[cut - 30m, cut]` against `[cut - 60m, cut - 30m]`.
- **Count long generations (`out > 10k`).** A 30-minute p90 covers only dozens of calls, so one
  40k-token output shifts p90 by seconds without any serving regression. Report long-call count and
  max output/latency alongside percentiles.
- **Check input p50 before blaming decode.** Higher input p50 raises fixed overhead `F` (prefill);
  print input p50 next to latency columns.
- **Compare one fixed `input x output` cell** when both windows are populated; otherwise fit
  `latency ~= F + out / R` per input band to separate `F` growth from `R` degradation.

## Reasoning accounting

`total_decode_volume = out * (1 + reasoning / out)`, so a visible-content-only metric understates
decode throughput by that factor. Compute `reasoning / out` per period (and daily) from the usage
store, and quote rates both ways when comparing against a probe run at a different effort level.
