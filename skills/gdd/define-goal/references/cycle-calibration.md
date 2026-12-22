# Full-Cycle Calibration — Observed Tails vs Planning Assumptions

Read this when calibrating whether a candidate Goal genuinely fits inside the **1-day (24h)
maximum full cycle** (implementation + simplify + verify + independent review/fix + CI + merge).

## 1. Observed Aggregate Reference Patterns (Sanitized)

The summary below aggregates sanitized public/local repository timing distributions from three
different engineering codebases (**HOA** — public Python/skills/harness repo, **Cohort B** — a
multi-tier protocol/daemon/frontend repo, and **Cohort C** — a TypeScript proxy/CLI repo; 51–58
recent non-bot merged PRs per repo, plus 15 local multi-stage GDD ledger runs). All repository-
private identifiers, user handles, and host details are omitted.

| Sanitized Cohort | Measured Window | Median | p75 | p90 | Tail Driver Observed |
|---|---|---:|---:|---:|---|
| **HOA** (non-bot PR open -> merge, `n=58`) | PR lifecycle (review + fix + CI) | `0.47h` | `1.50h` | `8.34h` | Multi-subsystem PRs (>= 2,000 LOC, 20–47 files) drove 6/6 PRs >= 8h (up to `25.2h`) via repeated review/fix rounds |
| **Cohort B** (multi-tier protocol/daemon/frontend, non-bot PRs, `n=52`) | PR lifecycle (review + fix + CI) | `0.56h` | `0.93h` | `1.86h` | Cross-layer protocol/conformance PRs reached `3.9h–9.1h`; a small PR waited `36.4h` on external/human hold (not active work) |
| **Cohort C** (TypeScript proxy/CLI, non-bot PRs, `n=51`) | PR lifecycle (review + fix + CI) | `0.14h` | `0.50h` | `0.98h` | Tightly scoped single-seam PRs stayed <= `2.84h`; automated dependency PRs sat >150h in external wait |
| **GDD ledger runs** (`implement -> done`, `n=8` multi-stage runs with >1 stage) | Full active stage span | `9.8h` | `13.6h` | `17.8h` | Repeated `fix` rounds (6–15 events) on broad slices dominated wall time, whereas sliced follow-ups (`0033a`, `0033b`) finished in `2.2h–3.3h` |

### What the Observed Data Actually Proves

1. **Review/fix tails dominate oversized slices.** Implementation is rarely the sole driver of
   over-day runs; PRs spanning many files or multiple failure classes repeatedly stretch to `8–25h`
   across review/fix rounds and CI reruns.
2. **Small verifiable slices close in 2–4h.** Across all three cohorts, single-seam increments with
   clear positive + must-fail proof routinely completed full review + CI + merge within `0.5–3.5h`.
3. **External wait mimics overruns if not separated.** Bot/human pauses (`36h–900h`) occurred even
   on tiny diffs; mixing external wait with active engineering time hides real bottlenecks and
   triggers wrong reslicing decisions.

## 2. Explicit Planning Assumptions (Not Observed Measurements)

Treat the following heuristics as **planning assumptions** to recalibrate against each target
repository's own history, never as universal laws:

- **2–4h normal target** assumes a single verifiable vertical slice with existing CI and clear
  invariants. First-time harness/platform bring-up or slow external CI increases the review tail.
- **8–24h justified band** assumes one inseparable risk boundary (e.g. a cross-process state machine
  or migration cutover) where halving scope would leave an unverifiable half-state.
- **24h hard cap** is a **governance stop-and-replan boundary**, not an accuracy target: a slice
  predicted to take >24h including review/fix + CI is too risky to launch as `ready`, regardless of
  how fast initial coding looks.

## 3. Fast Sizing Checklist (Before Marking `Status: ready`)

1. **Count total loop cost, not coding time:** add implementation + simplify + verify + expected
   1–2 review/fix rounds + CI duration.
2. **Check the halving question:** can we ship half the behavior with its own positive + must-fail
   proof today and leave the rest `provisional`?
3. **Flag review-tail multipliers:** touching >15 files, mixing unrelated refactor + feature,
   introducing new cross-platform CI paths, or lacking a local fast verifier multiplies tail time.
   Split first when two or more multipliers appear together.
4. **Separate external waits:** if an external approval, runner outage, or third-party review blocks
   progress, record it under `external wait` rather than burning active retry budget.
