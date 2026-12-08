# Pi history adapter

Read when extracting from a Pi sessions root or resolving a Pi transcript.

Pass the configured sessions directory via `--pi-root` (conventional location:
`.pi/agent/sessions` under the home directory). Filters match the child
`--<encoded-cwd>--` directory name. Classify these directories before opening
transcripts.

Pi writes the same JSONL lineage as OMP, so the `--omp-root` parser handles both;
the adapters differ only in the `model_change` record shape.

- Sessions: `--<encoded-cwd>--/*.jsonl`; the `type == "session"` line carries
  `id`, `timestamp`, `cwd`, and an optional `parentSession` for continuations.
- Model selection: `type == "model_change"` uses `provider` plus `modelId`;
  older builds may use `model: "<provider>/<id>"` as OMP does. Both shapes are
  accepted, and the model is also read from each assistant message, so a session
  that never emits `model_change` still reports its models.
- Key records:
  - `type == "message"` with `message.role == "user"`: `message.content[].text`
    (strip injected `<system-reminder>` / `<system-notice>` wrappers when indexing
    human intent).
  - `type == "message"` with `message.role == "assistant"`: `message.content[]`
    contains `text` and `toolCall` (`id`, `name`, `arguments`), alongside
    `provider`, `model`, `stopReason`, `thinkingLevel`, and `usage`.
  - `type == "message"` with `message.role == "toolResult"`: `toolCallId`,
    `toolName`, `isError`, and `content[].text`.
- Stop anomalies: an assistant `stopReason` of `error`, `length`, `max_tokens`,
  or `aborted`, or any `errorMessage`, is preserved as `stop_anomalies` and
  marks the assistant step (`ASST` / `ASST_STOP`) as a pivot so L1 span pruning
  cannot silently drop a truncated or failed turn from a surviving session.
- `type == "thinking_level_change"` and other metadata records are not steps;
  they never become transcript samples.

Extraction records `models`, `providers`, and `stop_anomalies` on every session
skeleton and span. `--model-regex` and `--provider-regex` keep a session only
when at least one assistant turn matches both supplied patterns.

JSONL evidence locators are physical line numbers.
