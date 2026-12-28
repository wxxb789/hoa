# Goal 0019 — OMP and Pi decoders

Status: ready (revalidated 2026-12-29: upstream OMP `docs/session.md` gained only the optional `model_usage.conversationReadAt`; Pi `session-format.md` and `message-types.md` are unchanged since 2026-12-27)
Cycle Budget: 8-16h (justified: the two formats share a tree model and dedupe rule, and proving one without the other leaves the shared branch-boundary aggregation unverified; max 24h full cycle)
Prerequisite: 0015
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../plans/2026-12-27-session-log-decoders-design.md)

## Purpose & Intended Advance

Move OMP and Pi onto the Session Event seam as two **Session Log Formats**. They share a JSONL
lineage but differ in 12 places. Fix the facts consumers get wrong today:

- Agent-attributed messages count as user turns.
- Usage dedupes on a `message.id` the schema does not have, so forked copies count twice.
- OMP `model_usage` and Pi's other usage entries are missed, and so are OMP reasoning tokens.
- Fork headers make sessions look like subagents.
- Mirror profile treats every `parentId` change as a branch.

## Provisional Acceptance Basis

- The design record's OMP/Pi row governs:
  - session files contain only `type:"message"`;
  - a user turn is `attribution=="user"` and not `synthetic`;
  - `isError` is the tool error;
  - the full usage sources apply, with OMP `reasoningTokens` inside output;
  - the per-turn model is the assistant's `provider`/`model`;
  - branch events are emitted for consumers to walk back from the leaf.
- One synthetic OMP session and one synthetic Pi session give the same facts in mining, usage, and
  Mirror profile. Each has a fork, a subagent (OMP), an inactive branch, `model_usage`, and
  agent-attributed user messages.
- Must-fail controls:
  - counting an agent-attributed user message turns the test red;
  - counting a fork copy twice turns it red;
  - so does reading `message_end` as a session record: a stdout capture is reported
    `unsupported`.

## Revalidate before activation

- The latest upstream OMP `docs/session.md` and Pi `session-format.md` / `message-types.md`.
- Whether the two formats have converged or diverged further since 2026-12-27.
