# Goal 0004 — Mirror Repeat-Corrections/Waste, Learn Scoped Preferences & Skill Evolution Loop

Status: provisional — refine before activation
Sizing: cohesive
Prerequisite: 0001, 0002, 0003
Core Design: [`docs/core-design.md`](../../core-design.md)

## Purpose & Intended Advance

Deliver the full **Mirror** (repeat corrections, waste, automation candidates + cost–quality
reflection) and **Learn** (scoped preferences with conflict resolution, expiry/decay, and explicit
adoption) experiences, wired directly into the user-owned skill evolution loop from Goal `0001`.

## Intended Scope (Provisional)

- **Mirror (full experience)**: combine passive cost–quality findings (Goal `0002`) with mined
  repeat corrections, friction clusters, existing guard breach rates, and automation candidates
  (Goal `0003`) into a concise, actionable Mirror report (`hoa mirror report`) with zero default
  network calls and optional native decision model enrichment when configured.
- **Learn (scoped preference & vaccine store)**:
  - Structured preference records scoped by `{global, repo, path/stack, workflow}` with provenance,
    confidence/strength, creation/last-seen timestamps, and TTL/expiry decay.
  - Explicit conflict detection (contradictory rules in overlapping scopes) and resolution
    workflow; explicit user adoption/rejection/deferral writing back to shared `decisions.jsonl`.
  - Promotion ladder (mechanical check/lint/test > skill composition reference > scoped preference,
    never silently bloating `AGENTS.md`).
- **Closed-loop skill evolution**: connect Mirror + Learn findings to `hoa personal propose` so
  users can preview diffs against their own composed entry skill, run positive + hard-negative
  validation, adopt or reject, roll back cleanly, and track post-adoption recurrence.

## Provisional Basis for Acceptance & Refinement Needed Before Activation

- Refine preference store schema, expiry defaults, and conflict-resolution UX against the exact
  manifest and feedback formats landed in Goals `0001`–`0003`.
- Must include must-fail controls for scope leakage (repo-only preference bleeding globally),
  unresolved rule conflicts, expired preference resurrection, and silent skill mutation.
