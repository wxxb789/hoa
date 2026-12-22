# Living Core Design Contract

Read this when creating or reconciling a repository's living Core Design document
(`docs/core-design.md`, or the repo's established convention).

## 1. Purpose: Concise Living Anchor, Zero Template Bloat

A Core Design document exists so humans and downstream agents share the same product intent,
invariants, interfaces, and reality across many Goals — without turning into an unread encyclopedia.
Include only sections that earn their space for the actual product; omit empty boilerplate.

## 2. Required Traceability Spine

Keep a visible thread from user pain to verified capabilities:

```text
pain -> outcomes -> behavior -> decisions -> invariants -> verification -> capabilities
```

- **Pain & outcomes:** who hurts today, why existing workarounds fail, and what measurable or
  observable real-world change defines product success (distinct from "code shipped").
- **Behavior & journeys:** concrete user/caller interactions and boundary conditions.
- **Decisions & rejected alternatives:** key architectural and product choices made, *why* they
  won, and which materially distinct alternatives were rejected (so later agents don't loop back).
- **Invariants, domain, ownership & interfaces:**
  - Domain vocabulary (consistent terms across docs and code),
  - Module/subsystem ownership boundaries and public interfaces/schemas,
  - Critical failure modes and explicit recovery rules (fail-closed defaults, rollback, idempotency),
  - Explicit **non-goals** (what this system refuses to own),
  - **Testing seams** (the public boundaries where positive and must-fail proofs attach).
- **Capabilities & verification status:** track capabilities progressively across three explicit
  states so no one confuses plans with reality:
  - `shipped` — merged and verified against real behavior (link proof/PR),
  - `hypothesis` — designed or prototyped, awaiting real usage or empirical proof,
  - `validated-success` — confirmed by real product/user outcome evidence after shipping.

## 3. Separate Stable From Revisable

Structure the document into two clearly marked zones so agents know what they may evolve quietly vs
what requires owner approval:

| Zone | Contains | Change Rule |
|---|---|---|
| **Stable (Commitments & Invariants)** | Core thesis, principles, non-negotiable invariants, ownership boundaries, public interface contracts, critical failure/recovery rules, explicit non-goals, testing seams | **Prevent accidental drift.** Changes require concrete counter-evidence (disproved assumption, real user/production failure, new constraint) AND explicit owner approval. |
| **Revisable (Decisions, Hypotheses & Evolution)** | Reversible technical decisions, rejected alternatives log, active hypotheses, prototype learnings, emerging opportunities, open questions, capability roadmap | **Invite intentional evolution.** Log ordinary ideas/opportunities quietly; revisit at natural checkpoints when new evidence arrives. |

## 4. Evolution & Reconciliation Rules

- **Never silently drift:** when delivery uncovers a contradiction between code and Core Design,
  classify whether the *code has a defect* (fix code) or a *design premise broke* (pause affected
  work, surface evidence, get owner ruling before editing Stable commitments).
- **Distinguish shipped vs intended:** when a capability lands partially or with known limits,
  record exact shipped behavior and residual limits rather than writing aspirations in present tense.
- **Reconcile after material learning:** update the capability map and move confirmed learnings
  from `hypothesis` to `shipped` or `validated-success` (or retire disproved hypotheses with what
  was learned) so the document stays truthful and short.
