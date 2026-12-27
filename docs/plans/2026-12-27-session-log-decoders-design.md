# Design — Session Log Format decoders and the 2026-12 deepening review

Vocabulary: [`GLOSSARY.md`](../../GLOSSARY.md) (**Host**, **Session**, **Subagent Session**,
**Session Log Format**, **Session Event**).
Status: decisions agreed 2026-12-27; goal contracts not yet written.

This record keeps the decisions reached while reviewing `src/hoa_cli/` and `.harness/` for shallow
modules, with the facts that settled each one. It does not specify interfaces; the goal contracts
do that.

## 1. Session log reading

Today three consumers parse each **Host**'s logs separately: mining trajectories (`history/` step
readers), usage records (`history/usage_*`), and Mirror profiles (`mirror/profile_*`). A fourth
decoder renders `history show --format readable`. Their rules have drifted apart.

### 1.1 Intent, in priority order

1. Coverage: every consumer supports every **Session Log Format** whose records hold the facts it
   needs.
2. Change locality: a **Host** schema change touches one module.
3. Fact consistency: one **Session** yields the same user turns, tool errors, and model in every
   consumer.
4. Performance: not a goal; keep current memory and streaming behaviour.

### 1.2 Shape

- One decoder per **Session Log Format**, not per **Host**. Pi and OMP share a JSONL lineage but
  diverge in 12 places; Codex writes a rollout and a SQLite thread store.
- A decoder reads one record and emits **Session Events** with a `file:line` locator. Consumers
  aggregate events themselves: mining redacts, windows, and cuts spans; usage dedupes and prices;
  Mirror counts corrections and retries.
- Tool call ↔ result pairing is one shared aggregation. Each format declares its pairing key: an id
  where the schema has one, record order where it does not (Antigravity).
- Decoders live under `history/`. `cli.py` imports `history` eagerly and the Mirror lazy-load test
  forbids any other `hoa_cli.mirror.*` import at startup. The Mirror AST guard forbids `urllib`, so
  Antigravity's `file:` URI parsing stays outside the decoder.

### 1.3 Scope rules

- Latest schema only for each **Host**. Legacy branches are deleted. Append-only logs keep their
  original version, but locally the older Codex and Claude vocabularies are subsets of the latest.
- **Session** identity is `{host}:{native_session_id}`. A **Subagent Session** adds
  `:agent:{agentId}` and is attached to its parent. Existing span ids and mining cursors are
  invalidated once; record this in `CHANGELOG.md`.
- A consumer that cannot get a fact from a format reports `unsupported: <format> lacks <fact>`.
  It never skips silently or fabricates.
- Every behaviour change is listed in its PR. Each PR adds a cross-consumer test: one synthetic
  fixture run through mining, usage, and Mirror, asserting they agree.
- The scope is logs written by **Hosts**. Data HOA writes itself (cursors, decision cache, snapshot
  manifests, prefs store) is out of scope.

### 1.4 Format rules

| Format | Rule |
|---|---|
| Claude JSONL | Read session files only; a `stream-json` stdout capture is unsupported, and the `result` usage and cost fallback goes with it. A user turn is `type:user`, without `isMeta` or `isCompactSummary`, not a `tool_result`, with `origin` absent or `origin.kind=="human"`, and text not starting with `<tag` or `[Request interrupted by user`. `queued_command` prompt attachments also count. Tool error: `is_error` only. Assistant error: `isApiErrorMessage`; `system/api_error` is a retry notice. Usage: last record per `message.id`; the `<synthetic>` model is not a model. Read every `subagents/**/agent-<id>.jsonl`; link plain subagents by `.meta.json` `toolUseId` and workflow agents by run id. Delete the `isSynthetic`/`isReplay` branches (SDK stream fields, absent on disk). |
| OMP / Pi JSONL | Session files contain only `type:"message"`; `message_end` is json-mode stdout, so a stdout capture is unsupported. A user turn is `attribution=="user"` and not `synthetic`. Tool error: `isError`. Usage sources: assistant messages, Pi `usage`/`compaction`/`branch_summary` entries, OMP `model_usage`. OMP `reasoningTokens` is part of output. Model per turn: the assistant's `provider`/`model`. Emit `id`/`parentId`/`activeLeafId` and boundary events; consumers walk back from the leaf. A `parentSession` header does not by itself make a subagent. |
| Codex rollout | Read `.jsonl` and `.jsonl.zst` (Codex compresses older rollouts). Paginated history: take tool events and user input from `item_completed` only. Usage: `token_usage_record` per response. Errors: `task_complete.error`, `turn_aborted`. Subagents: `session_meta.source.subagent.thread_spawn.parent_thread_id`; only the `session_meta` whose id matches the thread counts. |
| Codex `state_5.sqlite` | `tokens_used` repeats the rollout's last `token_count`. Never add both. |
| Codex exec stream | Not a **Session Log Format**: GDD no longer saves **Host** stdout (§3). Delete the exec-stream parsers in usage and Mirror profile and the rollout ↔ exec reconciliation. A stdout capture passed to a consumer is reported `unsupported`. |
| Antigravity | Read only `brain/<cid>/.system_generated/logs/transcript_full.jsonl`. Usage: top-level ints on `PLANNER_RESPONSE`; cache is additive to input. Tool results pair by order. Step status: `ERROR` is failure; `CANCELED`, `INTERRUPTED`, `HALTED` are interruption. Subagent link: `unsupported` until a sample exists. |
| Cursor | Not supported. HOA's current Cursor usage format has no upstream source. Delete `parse_cursor_root` and `--cursor-root`. |

Error detection uses schema fields only. Delete the `EXIT_ERR_RE` text heuristic: every format has
a structured error field, and upstream sets it on non-zero exit.

### 1.5 Evidence

The rules above were checked on 2026-12-27 against upstream `openai/codex@f8cc658d`,
`earendil-works/pi@99807607`, `can1357/oh-my-pi@af39403e`, `@anthropic-ai/claude-agent-sdk@0.3.358`,
and the Antigravity 1.6.4 binary's proto enums. Local checks used key names, enum values, and
counts only, never log content.

The same check found 27 places where current HOA behaviour contradicts the latest schemas. The goal
contracts track them one by one. The most damaging:

- Codex `.jsonl.zst` rollouts are never read. On the review machine that was 844 of 1,038
  rollouts.
- No Claude subagent transcript reaches mining. The journal heuristic matched 0 of 1,155 lines.
- 1,450 Claude task-notification records count as user turns.
- OMP/Pi usage dedupes on a `message.id` the schema lacks, so forked copies count twice.
- Antigravity usage is lost: four copies per session, and nested-dict lookup of top-level ints.

## 2. Other agreed changes

- Strict JSON: every HOA strict JSON reader rejects `NaN`, `Infinity`, and overflow such as `1e999`,
  with `path:line` diagnostics. Delete the legacy `choice`/`score` answer fallbacks; answers carry
  `value`.
- Python: raise `requires-python` and CI to 3.14 and read `.zst` with stdlib `compression.zstd`.
  Audit PEP 723 headers in curated skills in the same PR.
- Deletions: the `BOUNDARY` check status, including `.harness/README.md` and the harness-engineering
  `harness-standard.md` (bump that skill's revision); the CI-parity self-mutation tests and the
  Actions-matrix re-implementation; the single-caller `.harness/lib/privacy_scan.py` split.
- The other verified deepening findings ship as separate PRs: check report and adapters,
  generated-file sync, catalog, rubric stage, `io` strict decode and output-alias guard, decision
  wire adapters, managed entry, outcome linking, Markdown document, runner policy as data.

## 3. GDD run records

Decided 2026-12-27: GDD no longer saves a dispatched **Host**'s stdout (`events.ndjson` and its
rotated `events.1.ndjson`). Every **Host** keeps its own session history, so the copy is
redundant. A run keeps `state.json` (including `session_id`), `answer.md`, `result.json`, and
`stderr.log`; the **Host**'s own log is the history.

Facts behind the decision, checked on the review machine:

- 370 of 372 OMP runs and the one Copilot run record a `session_id` that names a native session
  file. The other two OMP runs failed with zero turns before a session existed.
- Saved streams take 1,997 MiB; every other run file together takes 7 MiB.
- Streams were truncated in 235 of 373 runs, so a crash refold would already read partial data in
  most runs.
- One run in 373 needed crash recovery.
- No HOA reader finds a GDD-saved stream on its own: usage reads only `state.json` from GDD runs,
  and Mirror profile reads only the files passed to it.

Readers of the stream today, and what changes:

- `agent_run` folds stdout in memory and writes progress to `state.json` every 2 s. A runner that
  dies keeps the last written counters, marked partial, instead of refolding the stream.
- The runner's in-memory fold also records the open tool and its intent, the last event time, and a
  bounded list of recent one-line activity summaries in `state.json` (Goal 0022). `tail` and the
  Paseo `gdd-observer` read them there (Goal 0023).
- The Orca and Paseo adapters stop writing their status-change lines (Goal 0024).
- The `GDD_RUN_EVENTS_MAX_BYTES` knob, rotation, and the `events_*` byte fields are deleted.
- `review-receipt.py` validates a receipt in a session directory the operator chooses; it does
  not depend on GDD saving stdout.
- HOA readers parse native **Host** logs only (§1.4). Goals 0016, 0018, and 0019 delete the
  stdout branches.
