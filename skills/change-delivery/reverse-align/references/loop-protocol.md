# Loop protocol

Conditional detail for a reverse-alignment checkpoint: how to structure the increment brief, decide
depth, orient unfamiliar mechanisms, probe and diagnose answers, run optional decision-model triage,
and maintain the two-track ledger.

## Checkpoint brief (Step 2–3)

Before asking any mechanism question on an AI-authored or collaborative increment, present a compact
checkpoint brief (scannable in under 30 seconds) grounded in the actual diff or artifact:

1. **Increment result:** what observable behavior or artifact now works at the end of this step.
2. **Key decisions & rejected alternatives:** 1–3 concrete choices made in this slice, each tied to
   its file/symbol anchor and the main option not taken.
3. **Implicit assumptions & deferrable hardening:** list anything the agent assumed about urgency,
   environment, or "best practice" (e.g. security hardening, audit scaffolding, extra abstractions)
   that is **not** strictly required to get this increment running. Ask the operator to mark each
   item `keep`, `defer`, or `cut` (a one-line reply such as `1 keep, 2 defer, 3 cut` resolves all).
4. **Prior debt / overrides hit:** any open debt or overridden assumption from the ledger whose
   `scope` overlaps the files or topic touched here.

If the operator cuts or defers an assumed item, adjust the slice (or record the deferral) before
spending probe budget on something being removed.

## Depth tiers

Pick the tier from the work and familiarity, not from how confident the summary sounds.

| Tier | Work | Orientation | Probe budget | What is checked |
|---|---|---|---|---|
| Skip | Typos, formatting, a rename, a value copied from config the person set | none | 0 | nothing; end normally |
| Standard | A bounded fix, helper, routine refactor, or familiar domain change | none (unless requested) | 1–2 | key assumption check + causal mechanism and motivating edge case |
| Full | New abstraction, algorithm, concurrency/lifecycle change, auth/security, performance claim, or domain unfamiliar to the operator | on demand (when AI-authored or operator flags unfamiliarity) | 2–3 | hidden assumptions/hardening + mechanism, failure prevented, invariant, rejected option |

Stop early when the first answer shows first-principles command of the mechanism; do not spend the
budget just to be thorough. A tier is a ceiling, not a quota.

## On-demand orientation (Step 4)

Use when the increment enters territory the agent handled and the operator wants to learn or has not
built a mental model for yet. Skip when the operator authored the logic themselves or already
mastered the concept in the ledger.

Keep the orientation scannable in under 90 seconds and enforce **zero unanchored jargon** (explain
the concrete behavior in plain words first, then attach the technical term or expand the acronym in
parentheses):

1. **Why the naive approach fails (2–3 sentences):** the concrete failure mode under real constraints.
2. **Plain-language mechanism:** how this design avoids that failure, using concrete state or a
   3–5 step toy trace rather than abstract labels.
3. **Mechanism ↔ Code map:** a short table linking each plain-language step to its exact
   `file:symbol` and the trade-off / edge case it introduces.

Then move directly into one mechanism probe.

## Question archetypes

Rotate across archetypes instead of asking for definitions. One archetype per probe.

- **Teach-back.** Explain the mechanism in plain words, without the domain's vocabulary, as if to
  someone who does not know the codebase. Vocabulary that arrives before the mechanism is the gap.
- **Break-it probe.** Change one constant, clock source, ordering, or assumption and ask what breaks
  in practice. Good for invariants that only fail outside the happy path.
- **Toy trace.** Hand over a tiny concrete state — three entries, two callers, one boundary value —
  and ask for the resulting state or output. Good for off-by-one and ordering questions.
- **Trade-off and assumption probe.** Ask why the rejected alternative was not taken, or which
  assumption in this slice would hurt delivery if the real constraint turns out differently.

## Diagnosing an answer

| Answer | Verdict | Next move |
|---|---|---|
| Mechanism in the person's own words, including the edge case | `aligned` | Affirm in one sentence, write the ledger line, end the round |
| Mostly right, one detail blurred | `gap` (partial) | Clarify that detail in one or two plain sentences (no unanchored jargon), ask one fresh probe on it |
| Labels only, wrong prediction, or cause and effect flipped | `gap` | Remediation ladder below |
| Operator overrides an AI assumption or cuts/defers unasked hardening | `assumption_overridden` | Record the override in the ledger so future increments obey it; continue or close the round |
| `skip` / `defer <reason>` | `deferred` | Stop immediately, write the debt line with `scope`, print one copy-ready handoff line (`Deferred: <concept> (<scope>) — <reason>`), end without arguing |

## Remediation ladder

At most two rungs per concept, then record debt instead of drilling.

1. Name the single missing link in one sentence: not the whole topic, only the piece the answer
   skipped.
2. Give one concrete micro-step in plain words (zero unanchored jargon) — the two operations that
   interleave, the two quantities compared, the one input that crosses the boundary — and re-ask a
   fresh probe on that same link.
3. If the answer still does not reach the mechanism, stop. Write the debt line with the missing link
   and `scope` anchor, and let a later session pick it up. Drilling further turns calibration into
   interrogation and produces compliance rather than understanding.

## Opt-in decision-model triage

If the operator has configured `rubric-judge`, you may run the `alignment-checkpoint` preset on
non-Skip tiers before presenting the brief (to catch unasked hardening or hidden assumptions)
and/or after a human answer when diagnosing an explanation (to guard against sycophantic pass
on label-only answers; omit `explanation_candidate` and ignore `explanation_depth` when no human
answer exists yet):

```bash
uvx --from git+https://github.com/wxxb789/hoa hoa decide --if-configured \
  --preset alignment-checkpoint --state-file state.json
```

Minimal `state.json` payload:

```json
{
  "operator_goal": "Get the workflow engine running end-to-end first; defer non-blocking hardening.",
  "increment_summary": "Added retry queue + full RBAC/admission policy bundle.",
  "decisions_and_assumptions": ["Added admission policies by default for production readiness"],
  "explanation_candidate": "Uses monotonic clock so it is safer."
}
```

Multi-head gating guidance:

- Combine `drift_signal` (`choice`) with `needs_human_override` (`predicate`) and `explanation_depth`
  (`score`); never treat a bare predicate probability as a sole gate.
- When `drift_signal` is `unasked_hardening` or `unconfirmed_assumption` (or `needs_human_override`
  is high / gray-zone), surface that item at the top of the Checkpoint brief for explicit
  `keep` / `defer` / `cut`.
- Only after a human answer is present: when `drift_signal.value` is `label_only_explanation` or
  `explanation_depth.top_label` is `label_only` (note: `explanation_depth.value` is numeric and
  `top_label` may be `null` if the backend omitted score probabilities), enter the Remediation
  ladder rather than awarding `aligned`.
- If the command prints `{"skipped": true}`, returns a `refusal` answer, or fails to reach the
  endpoint, fall back to the manual protocol unchanged rather than auto-entering remediation.
## Ledger format

Append to the `ledger` path resolved by `SKILL.md`. Keep three sections so both human comprehension
debt and corrected AI assumptions carry across increments:

```markdown
## Rounds

| date | scope | concept | verdict | note |
|---|---|---|---|---|
| 2026-01-04 | `src/limiter.py` | retry backoff | aligned | explained why jitter is required, named the thundering-herd case |
| 2026-01-04 | `src/limiter.py` | token bucket refill | gap | could not say which two quantities are compared |
| 2026-01-04 | `deploy/rbac.yaml` | admission hardening | assumption_overridden | operator deferred hardening until core pipeline runs end-to-end |

## Open debt

- token bucket refill (`src/limiter.py`) — since 2026-01-04: the comparison between bucket level and
  requested tokens was never explained; the round ended at the label "rate limiting".

## Overridden assumptions

- `deploy/rbac.yaml` (since 2026-01-04): do not add admission/RBAC hardening to the initial working
  increment; ship the observable core path first and track hardening separately.
```

Rules for maintaining the ledger:

- A verdict is one of `aligned`, `gap`, `deferred`, `assumption_overridden`.
- An `Open debt` entry stays open until a later round flips it to `aligned`; delete it only then.
- An `Overridden assumptions` entry stays active until the operator lifts or updates it; every new
  increment touching an overlapping `scope` must honor it without re-arguing.
- When `deferred`, emit a one-line handoff the operator can paste into a PR or `TODO.md`:
  `Deferred: <concept> (<scope>) — <missing link or reason>`.

## Worked examples

### Example 1 — Surfacing unasked hardening on an urgent increment

The increment: an agent wires a new service deployment and also adds a full security-hardening
policy bundle that blocks local smoke testing.

- Checkpoint brief surfaces item #2 under *Implicit assumptions & deferrable hardening*:
  `Added strict admission/RBAC policies (deploy/rbac.yaml) assuming production hardening is required before first run.`
- Operator replies: `2 defer — get the service running and observable first, track hardening in TODO`.
- Agent removes the blocking policy from this slice, records an `assumption_overridden` row and an
  `Overridden assumptions` entry for `deploy/rbac.yaml`, and proceeds to the next small increment.

### Example 2 — Mechanism probe and remediation on unfamiliar code

The increment: a rate limiter reads the clock through a monotonic source instead of wall-clock time
(`src/limiter.py`).

- Probe (break-it archetype): "The limiter now reads `monotonic()`. Say what a caller would observe
  if the service kept reading wall-clock time and NTP stepped the clock back by five seconds."
- Label-only answer: "Because monotonic is safer." → remediation rung 1: the missing link is *which
  quantity becomes negative and what the comparison then returns*. Rung 2: one plain-language
  micro-step — the stored timestamp is five seconds in the future, so `now - stored` is negative,
  and the window check reads that as a full window again. Re-ask on that link.
- Mechanism answer: "The window comparison goes negative, so every caller in that window is admitted
  again — a burst of double traffic right after the clock step." → `aligned`, one ledger line.

## Related skills

- An undecided *requirement* before work starts belongs in `spec-convergence`; this loop runs on
  verifiable increments once work is underway or finished.
- If a session is spinning in place or widening scope across turns, stop and suggest the user run
  `spin-breaker` first (the model cannot invoke it), then resume small-increment alignment.
- Claims about third-party or runtime evidence are audited by their own verification skills; this
  loop aligns the human's grasp and overrides the agent's assumptions.
- Recurring `Open debt` and `Overridden assumptions` entries are high-signal inputs for periodic
  retrospectives (`hoa-mine` / `hoa-retro`).
