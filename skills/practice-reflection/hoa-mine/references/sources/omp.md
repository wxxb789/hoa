# OMP history adapter

Read when extracting from an OMP sessions root or resolving a branched session.

Pass the configured sessions directory via `--omp-root` (conventional location:
`.omp/agent/sessions` under the home directory). Filters match the child
`<encoded-cwd>` directory name. Classify these directories before opening
transcripts.

- Main sessions: `<timestamp>_<session-uuid>.jsonl` (`type == "session"` line
  carries `cwd` and optional `parentSession` for branched continuations).
- Subagent sessions: `<project>/<session-dir>/<SubagentName>.jsonl`, discovered
  recursively and marked `is_subagent: true`; `changes.jsonl` and metadata files
  with no conversation steps in the same directory are excluded. A nested session normally
  carries its main session path in `parentSession`.
- Key records:
  - `type == "model_change"`: `model: "<provider>/<id>"` (Pi uses `provider` +
    `modelId`; both shapes share one parser).
  - `type == "message"` with `message.role == "user"`: `message.content[].text`
    (strip injected `<system-reminder>` / `<system-notice>` wrappers when indexing
    human intent).
  - `type == "message"` with `message.role == "assistant"`: `message.content[]`
    contains `text` and `toolCall` (`id`, `name`, `arguments`), alongside
    `provider`, `model`, `stopReason`, and `thinkingLevel`. Abnormal stop reasons
    (`error`, `length`, `max_tokens`, `aborted`) and `errorMessage` are counted in
    `stop_anomalies` and marked as pivots.
  - `type == "message"` with `message.role == "toolResult"`: `toolCallId`,
    `toolName`, `isError`, and `content[].text`.

Extraction records `models`, `providers`, and `stop_anomalies` on skeletons and
spans; `--model-regex` / `--provider-regex` filter sessions by assistant turns.
JSONL evidence locators are physical line numbers.
