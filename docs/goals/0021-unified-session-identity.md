# Goal 0021 — Unified Session identity and schema-only error detection

Status: ready — revalidated 2026-12-29 after Goals 0016–0019 (every format has a native session id)
Cycle Budget: 4-8h (justified: both changes invalidate existing span ids and cursors, so landing them together means users rescan once; max 24h full cycle)
Prerequisite: 0016, 0018, 0019
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../plans/2026-12-27-session-log-decoders-design.md)

## Purpose & Intended Advance

Finish the consolidation with the two changes that invalidate existing mining output. Doing both at
once means users rescan once, not twice.

- Every consumer identifies a **Session** as `{host}:{native_session_id}`. A **Subagent Session**
  adds `:agent:{agentId}`. Today mining invents its own ids, while usage and Mirror profile use
  native ones.
- Tool errors come only from schema fields. Delete the `EXIT_ERR_RE` text heuristic, which flags
  file contents and echoed output as failures.

## Provisional Acceptance Basis

- Mining span ids, mining cursors, usage records, and Mirror profile evidence all use the same
  identity for one fixture **Session** and its **Subagent Sessions**.
- `CHANGELOG.md` states that span ids and cursors are invalidated once and how to rescan.
- No production module references `EXIT_ERR_RE`.
- Must-fail controls:
  - A consumer building its own id format turns the cross-consumer identity test red.
  - Reintroducing a text-based error heuristic turns red a test whose fixture has
    `is_error=false` and output containing "Exit code 1".

## Revalidate before activation

- Every consumer that stores or joins on session ids, including outcome join keys, `rubrics/bridge`,
  and the Mirror digest evidence, as they stand after Goals 0016–0019.
- Whether any format added later lacks a native session id. If one does, decide its identity rule
  before activation.
