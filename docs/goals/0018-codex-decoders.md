# Goal 0018 — Codex decoders: rollout (plain and zstd), thread store, exec stream fallback

Status: provisional — revalidate before activation
Cycle Budget: 8-16h (justified: rollout, thread store, and exec stream share one double-count rule that must be proven in a single fixture; max 24h full cycle)
Prerequisite: 0015, 0017
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../plans/2026-12-27-session-log-decoders-design.md)

## Purpose & Intended Advance

Move Codex onto the Session Event seam. On the review machine most Codex history was invisible:
older rollouts are `.jsonl.zst`, and HOA globs only `*.jsonl`. The fix also covers four facts that
are wrong today:

- Subagent threads inherit the wrong `session_meta`.
- Mirror profile never completes tool retries, because `item_started` is not persisted.
- Rollout and `state_5.sqlite` totals can double-count.
- The exec stream is reconciled against the rollout instead of being used only as a fallback.

## Provisional Acceptance Basis

- The design record's Codex rows govern:
  - read `.jsonl` and `.jsonl.zst`;
  - in paginated history, take tool events and user input from `item_completed`;
  - take usage from `token_usage_record`;
  - attach subagents by `thread_spawn.parent_thread_id`;
  - count only the `session_meta` whose id matches the thread;
  - never add `tokens_used` to rollout usage;
  - use the GDD-saved exec stream only for a **Session** with no native rollout.
- One synthetic fixture holds a plain rollout, a zstd rollout, a subagent rollout with an inherited
  prefix, a thread store, and an exec stream for the same thread. Mining, usage, and Mirror profile
  must agree on it.
- Must-fail controls:
  - dropping `.zst` support turns the test red;
  - adding exec-stream usage on top of the rollout turns it red;
  - so does letting a child inherit the parent's session id.

## Revalidate before activation

- The latest upstream Codex `policy.rs` persistence list and `TurnItem` variants.
- Whether rollouts on a current Codex release still match the fixture. Check key names and counts
  only.
- Whether the exec-stream fallback is still needed after the deferred GDD event-stream review.
