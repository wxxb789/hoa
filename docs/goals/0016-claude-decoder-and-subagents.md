# Goal 0016 — Claude Code decoder and Subagent Sessions

Status: ready (revalidated 2026-12-29 on key names and counts: local Claude Code logs still write `origin.kind` `task-notification`, `isCompactSummary`, `queued_command` attachments, `isApiErrorMessage`, `<synthetic>`, and `subagents/[workflows/wf_*/]agent-<id>.jsonl` with `.meta.json` `toolUseId`; kept as one goal because the fixture proves both rules together)
Cycle Budget: 8-16h (justified: the user-turn rule and subagent discovery change the same records and cannot be verified apart; max 24h full cycle)
Prerequisite: 0015
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../plans/2026-12-27-session-log-decoders-design.md)

## Purpose & Intended Advance

Move Claude Code onto the Session Event seam and fix the facts its consumers get wrong:

- Mining reads no **Subagent Session**. Its journal heuristic matched none of the journal lines it
  scans.
- Task notifications and compaction summaries count as user turns.
- The `<synthetic>` model counts as a model.
- Forked copies double-count usage.

## Provisional Acceptance Basis

- The design record's Claude row governs:
  - the user-turn rule, including `queued_command` attachments;
  - `is_error` as the tool error;
  - `isApiErrorMessage` as the assistant error;
  - last record per `message.id`;
  - reading every `subagents/**/agent-<id>.jsonl`, linked by `.meta.json` `toolUseId` or workflow
    run id;
  - session files only: a `stream-json` stdout capture is reported `unsupported`, and the `result`
    usage and cost fallback is deleted.
- One synthetic fixture with a main transcript, a plain subagent, a depth-2 subagent, and a
  workflow agent gives the same user turns, tool errors, models, and **Subagent Session** parents in
  mining, usage, and Mirror profile.
- Must-fail controls:
  - counting a `task-notification` origin as a user turn turns the test red;
  - skipping `subagents/` turns the test red;
  - so does keeping the `isSynthetic`/`isReplay` branches without a fixture that needs them;
  - so does taking usage or cost from a `result` record.

## Revalidate before activation

- The Session Event vocabulary as shipped by Goal 0015.
- Whether Claude Code 2.1.x still writes the observed record shapes. Check key names and counts
  only.
- Whether the 8-16h budget still holds. If the subagent link and the user-turn rule can be verified
  apart, split them.
