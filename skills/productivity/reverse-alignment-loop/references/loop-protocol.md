# Loop protocol

Conditional detail for a reverse-alignment round: how deep to go, what to ask, how to recover from a
label-only answer, and where the verdict is written.

## Depth tiers

Pick the tier from the work, not from the person's confidence in it.

| Tier | Work | Probe budget | What is tested |
|---|---|---|---|
| Skip | Typos, formatting, a rename, a value copied from a config the person set | 0 | nothing; end normally |
| Standard | A bounded fix, a helper, a routine refactor, a decision with one obvious alternative | 1–2 | the causal mechanism and the edge case that motivated it |
| Full | A new abstraction, an algorithm, a concurrency or lifecycle change, auth or security, a performance claim, a rejected alternative | 2–3 | the mechanism, the failure it prevents, the invariant it relies on, the rejected option |

Stop early when the first answer shows first-principles command of the mechanism; do not spend the
budget to be thorough. A tier is a ceiling, not a quota.

## Question archetypes

Rotate across archetypes instead of asking for definitions. One archetype per probe.

- **Teach-back.** Explain the mechanism in plain words, without the domain's vocabulary, as if to
  someone who does not know the codebase. Vocabulary that arrives before the mechanism is the gap.
- **Break-it probe.** Change one constant, clock source, ordering, or assumption and ask what breaks
  in practice. Good for invariants that only fail outside the happy path.
- **Toy trace.** Hand over a tiny concrete state — three entries, two callers, one boundary value —
  and ask for the resulting state or output. Good for off-by-one and ordering questions.
- **Trade-off and provenance.** Ask why the alternative was not taken, or what a reviewer would
  reject about this approach. Good for decisions that arrived from the model rather than the person.

## Diagnosing an answer

| Answer | Verdict | Next move |
|---|---|---|
| Mechanism in the person's own words, including the edge case | `aligned` | Affirm in one sentence, write the ledger line, end the round |
| Mostly right, one detail blurred | `gap` (partial) | Clarify that detail in one or two plain sentences, ask one fresh probe on it |
| Labels only, wrong prediction, or cause and effect flipped | `gap` | Remediation ladder below |
| `skip` / `defer <reason>` | `deferred` | Stop immediately, write the debt line, end the round without arguing |

## Remediation ladder

At most two rungs per concept, then record debt instead of drilling.

1. Name the single missing link in one sentence: not the whole topic, only the piece the answer
   skipped.
2. Give one concrete micro-step — the two operations that interleave, the two quantities compared,
   the one input that crosses the boundary — and re-ask a fresh probe on that same link.
3. If the answer still does not reach the mechanism, stop. Write the debt line with the link that is
   missing, and let the person or a later session pick it up. Drilling further converts the loop into
   an interrogation and produces agreement rather than understanding.

## Ledger format

One line per round, one block per open debt, appended to the ledger path from `SKILL.md`.

```markdown
## Rounds

| date | concept | verdict | note |
|---|---|---|---|
| 2026-01-04 | retry backoff | aligned | explained why jitter is required, named the thundering-herd case |
| 2026-01-04 | token bucket refill | gap | could not say which two quantities are compared |

## Open debt

- token bucket refill — since 2026-01-04: the comparison between bucket level and requested tokens
  was never explained; the round ended at the label "rate limiting".
```

A verdict is one of `aligned`, `gap`, `deferred`. A debt line stays open until a later round flips
it to `aligned`; delete it only then. Reading the ledger at the start of a loop is what makes the
process a loop rather than a series of quizzes: mastered concepts leave the probe budget, open debt
gets its next probe.

## Worked example

The change: a rate limiter reads the clock through a monotonic source instead of wall-clock time.

- Probe (break-it archetype): "The limiter now reads `monotonic()`. Say what a caller would observe
  if the service kept reading wall-clock time and NTP stepped the clock back by five seconds."
- Label-only answer: "Because monotonic is safer." → remediation rung 1: the missing link is *which
  quantity becomes negative and what the comparison then returns*. Rung 2: one micro-step — the
  stored timestamp is five seconds in the future, so `now - stored` is negative, and the window check
  reads that as a full window again. Re-ask on that link.
- Mechanism answer: "The window comparison goes negative, so every caller in that window is admitted
  again — a burst of double traffic right after the clock step." → `aligned`, one ledger line.

## Related skills

- An undecided *requirement* is not a comprehension gap: converge it with `spec-convergence` before
  the work, and keep this loop for the work that already exists.
- If the round is being used to avoid deciding what to build next, that is a spin symptom, not
  calibration.
- Claims about a third party's evidence are audited by their own skills; this loop tests the person,
  not the source.

## Provenance

The reverse-grill pattern — socratic probing of a developer's own explanation, with labels rejected as
answers and skips recorded — was observed in the public repository `Mola-maker/knowledge_alignment`
(2026-11). Its host-specific stop hook, endorsement summary and model-self-scored indices are
deliberately not adopted here, and the text above is rewritten rather than copied; that repository's
`LICENSE` is modified from its upstream text, so nothing from it is reproduced. The framing this skill
is named for — direction from "reverse alignment", mechanism from "loop" — came from the operator's
own definition of the capability.
