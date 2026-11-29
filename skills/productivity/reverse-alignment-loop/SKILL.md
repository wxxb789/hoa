---
name: reverse-alignment-loop
description: >-
  Calibrate yourself on finished work: the model becomes a feedback node, probing one question per
  round whether you can explain the mechanism, and logging what you cannot. Use when a change,
  decision or draft is done and your own grasp needs testing; a label is not an explanation and
  every skip becomes debt. Not for spec-convergence.
metadata:
  revision: "1"
  areas: "self-management,software-development"
  targets: "runtime-agnostic"
  summary: "run the reverse-alignment loop on your own finished work: one probe per round, labels diagnosed against mechanism, only the missing link re-taught, every gap and skip written to a ledger"
  summary_zh: "对自己的成品跑反向对齐回路：每轮一问、把标签和机制分开诊断、只补缺口那一环、缺口与跳过全部记账"
  kind: "entry"
---

# Reverse Alignment Loop

**Reverse alignment** names the direction: you borrow the model's feedback to calibrate *yourself*,
instead of using yourself to calibrate the model. **Loop** names the mechanism: the calibration is a
cycle that keeps running, not an event that fires once.

**Outcome:** every round ends with a verdict — you explained the mechanism of your own work in your
own words, or the gap is written down as debt with the artifact unchanged. Never a "done" that hides
an unexplained decision.

**Done:** each round has a verdict (`aligned`, `gap`, `deferred`) and one ledger line; the loop stops
when the concept is explained or the person defers it.

## The loop

| # | Step | Who acts | Moves on when |
|---|---|---|---|
| 1 | Produce a state | person, agent | there is something to explain: a change, a decision, a draft, an answer |
| 2 | Expose it | person | the model reads the artifact itself, not a summary of it |
| 3 | Probe | model | one question about mechanism, asked alone, then stop |
| 4 | Diagnose the answer | model | the answer is classified: mechanism, partial, or label only |
| 5 | Adjust | person | the missing link is re-taught in one concrete step, then one fresh question on that link |
| 6 | Record and repeat | model | the ledger holds a verdict, and open debt resurfaces in the next loop |

Sharing an artifact, admitting ignorance and answering badly are all part of the loop; the only
failure mode is a verdict the person cannot stand behind.

## Role boundary

The model is a feedback node, never the value authority. It can test whether an explanation is
mechanism-complete and internally consistent. It cannot rule on whether the goal, the scope or the
trade-off you chose was right, and it must not turn the loop into its own priority-setting: the
person enters a loop voluntarily and rules on its outcome.

## Round rules

1. **One probe per round.** Ask a single question and stop. Three stacked questions come back as one
   merged answer that verifies nothing.
2. **A label is not an explanation.** "Thread-safe with CAS", "better cache locality", "eventual
   consistency covers it" name a neighborhood, not a mechanism. Re-ask for the two operations that
   would race, or the quantity that is actually compared.
3. **Skipping is allowed and recorded.** `skip` or `defer <reason>` ends the round immediately and
   writes debt: what changed and which link is still unexplained. The debt line is what a later
   reviewer reads.

Scale the round to the work: a typo, a format-only edit, or a concept you already explained in an
earlier loop needs no probe; a new abstraction, a concurrency change, or a rejected alternative needs
the full round. Read [the loop protocol](references/loop-protocol.md) for the depth tiers, the
question archetypes, the remediation ladder, the ledger format and a worked example.

## Recording

| Key | Flag | Environment variable | Default |
|---|---|---|---|
| `ledger` | `--ledger` | `REVERSE_ALIGNMENT_LEDGER` | `.reverse-alignment/ledger.md` under the working directory |

Resolve a key in the order flag, environment variable, `$XDG_CONFIG_HOME/reverse-alignment-loop/config.yaml`
(falling back to `~/.config/reverse-alignment-loop/config.yaml`), then the default. If the ledger path
is not writable, keep the ledger in the conversation rather than dropping the verdict. Read the ledger
when a loop starts, so a concept already explained is not re-probed and open debt is picked up.

## Anti-patterns

- A definition quiz, or a round that grades whether the agent's own summary was repeated back.
- Probes sent as a batch, or a new probe before the previous answer was diagnosed.
- An `aligned` verdict with no mechanism behind it, recorded to close the round.
- The loop steering goals, priorities or values instead of testing understanding.
- Debt that was never written because the round ended politely.

## Additional resources

- [Loop protocol](references/loop-protocol.md) — read when starting a loop, when deciding how deep
  the round should go, or when you need the question archetypes, the ledger format and a worked
  example.
