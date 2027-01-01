# Goal 0033 — Skills suggest a hidden sibling instead of telling the model to use it

Status: provisional — revalidate before activation
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

Every skill ships hidden (#386), so a model cannot invoke a sibling by name. Some lines still tell it
to. #386 fixed others with the form "suggest the user run `<skill>`; the model cannot invoke it".

Lines found at `8234ed9e` by reading those that name a sibling in backticks, all paths under
`skills/`:

| File | Line about |
|---|---|
| `verification/inference-latency/SKILL.md` | browser timing: "Use `web-perf-audit`" |
| `verification/web-perf-audit/SKILL.md` | LLM latency: "Use `inference-latency`" |
| `verification/web-perf-audit/SKILL.md` | a ship gate: "Pair §1 with `bench-evidence`" |
| `practice-reflection/hoa-mine/references/l1-residuals.md` | "hand deeper refinement off to `rubric-tune`" |
| `change-delivery/reverse-align/references/loop-protocol.md` | "halt it with `spin-breaker`" |
| `repo-engineering/gdd-consolidate/SKILL.md` | not for: "use `hoa-reckon`", "use `gdd`" |

## Material Scope & Non-Goals

- In scope: rewrite those lines. Raise `metadata.revision` of each changed package and
  `project.version` once, and regenerate the manifests.
- Non-goals: lines that only say which skill owns a subject ("belongs in `spec-convergence`", "see
  `gdd`", "Not for X (`y`)"); new links or dependencies between packages; any test or gate that reads
  skill prose.

## Provisional Acceptance Basis

- None of the listed lines asks the model to use, pair with or hand off to a hidden sibling. Each
  keeps its routing condition and says that the user runs it.
- `uv run --locked python .harness/check.py` passes, including `skill-revisions` in pull-request mode.
- The review reads each listed line in the PR diff against the first point. The base text is the
  known-bad case: every listed line breaks it.
- Must-fail control, for the packaging only: leaving the revision of any one changed package at its
  base value makes `uv run --locked python .harness/version.py check-revisions` exit 1 and name that
  package.

## Revalidate before activation

- No gate can fail on the wording, because the repository does not test prose. So the first point has
  no must-fail proof. The owner decides one of two: accept the review as its only judge and mark this
  goal `ready`, or make the edit directly, without a goal, as `define-goal` prefers for small wording
  fixes.
- That the listed lines are still there.
