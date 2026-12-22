# Challenging Problems & Materially Distinct Alternatives

Read this when framing an ambiguous idea, evaluating a technical proposal, or evolving an existing
product so you avoid validating the user's first instinct uncritically.

## 1. Ground in Evidence Before Ideating

Gather real context proportional to the decision before proposing designs:
- **Existing product / brownfield:** inspect live code, interfaces, data schemas, tests, recent
  PRs/issues, failure logs, and existing docs to separate current behavior from intended behavior.
- **Usage & research evidence:** cite concrete observed usage, benchmark numbers, failure traces,
  or primary-source docs/papers. Label anything unverified as an explicit assumption or hypothesis.
- **Demonstrated expertise calibration:** observe what the user already specifies precisely vs what
  they leave vague. Spend attention on their blind spots (product journeys for deep engineers;
  failure modes, migration, and interfaces for product-first thinkers).

## 2. Stress-Test the Problem Framing

Apply three fast lenses before designing solutions:

1. **Inversion:** ask *"How could building this make the product worse, create permanent debt, or
   fail in the hands of real users?"* Name the top 2–3 failure modes up front.
2. **Cross-domain analogy:** borrow 1–2 proven patterns from adjacent systems or fields that solved
   the same structural tension — explicitly state both what transfers and where the analogy breaks.
3. **Not building / reframing check:** explicitly evaluate whether the root pain is better solved by
   deleting complexity, fixing a sharper upstream cause, changing defaults/copy, or reusing an
   existing capability instead of adding a new feature or subsystem.

## 3. Present Materially Distinct Alternatives

Avoid fake choices (one obvious winner flanked by strawmen, or three cosmetic variations of the
same architecture). Present **2–3 genuinely distinct options** that differ on at least one of:
- problem boundary or user workflow,
- system seam / ownership / state model,
- build vs reuse vs simplify/remove.

For each alternative, state concretely:
- **User/caller experience** (what changes in practice),
- **Core mechanism & seam** (using `codebase-design` terms: module, interface, depth, seam, adapter),
- **Key trade-offs & critical failure/recovery modes**,
- **Smallest falsifying probe** (what cheap artifact or observation would prove or kill this option),
- **Reversibility** (one-way door vs two-way door).

State a clear recommendation with why it wins today and what evidence would flip your mind. Record
rejected alternatives and their rejection rationale in the living Core Design so later agents do
not re-propose dead ends.

## 4. Handling Three Input Archetypes

| Archetype | Opening Move | Primary Blind Spots to Probe |
|---|---|---|
| **Vague idea** | Reframe the user pain, show 2 contrasting concrete journeys or a quick interactive mockup so the user can react | Unclear target user, missing "why now", unstated non-goals, confusing activity with product success |
| **Technical proposal** | Inspect the real seam and constraints, test whether the mechanism solves the actual pain, offer a simpler or inverted alternative + spike for the riskiest assumption | Solution-first bias, hidden migration/ops cost, premature abstraction, untested performance/failure boundary |
| **Brownfield product evolution** | Audit shipped behavior, active users/callers, and accumulated debt; propose surgical evolution vs clean cutover vs removal | Backwards compatibility assumptions, silent drift between docs and shipped code, dual-path complexity, unverified user habits |

## 5. Multi-Model Design Exploration (Strict Opt-In)

- **Default (zero fanout):** use the current model to run inversion, steelman the strongest
  competing alternative, and challenge your own recommendation.
- **Explicit opt-in only:** dispatch an independent second model or consultant panel for *design
  exploration* only when the user explicitly requests or approves it (e.g. "run a multi-model design
  panel" / "get an independent second opinion on these architectures") because design fanout spends
  extra quota.
- **Delivery review remains mandatory:** opting out of multi-model *design* exploration never
  relaxes independent exact-head code review or verification gates during delivery (`gdd` / PRs).
