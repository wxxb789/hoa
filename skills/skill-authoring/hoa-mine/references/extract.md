# Extract redacted history

Read before extracting skeletons and spans, or resuming from a cutoff or cursor.
Apply the scope, redaction, and read-only gates before opening transcripts.

## Select sources

Read only the adapters for the sources you intend to mine:

| If the source is | Read |
|---|---|
| Claude Code projects, failed workflow subagents, or project memories | [Claude Code](sources/claude-code.md) |
| OMP sessions or branched continuations | [OMP](sources/omp.md) |
| Pi sessions | [Pi](sources/pi.md) |
| Codex rollouts, SQLite history, subagents, or memories | [Codex](sources/codex.md) |

For Antigravity/Orca history, use repeatable `--agy-root <path>` with the store
directory or its immediate parent. `--agy-root auto` uses `HOA_HISTORY_AGY_DIR`
if set, otherwise `~/.gemini/antigravity-cli`. If no `--agy-root` is supplied,
the CLI still uses a nonblank `HOA_HISTORY_AGY_DIR`; unset it to leave
Antigravity/Orca out of the run.

Supply only the roots in scope. Use `--allow-regex '<pattern>'` and/or
`--deny-regex '<pattern>'` when personal and work projects share a supplied root.
For additional local redaction of secrets or fixed workflow frames, add
`--redact-regex`. Do not send unredacted evidence to the endpoint.

## Run the extractor

The Bash function uses the packaged CLI via `uvx`. In a local checkout use
`uv run hoa ...` instead, or omit the function if `hoa` is installed. Adapt
variable syntax for PowerShell or other shells.

```bash
hoa() { uvx --from git+https://github.com/wxxb789/hoa hoa "$@"; }
OUT="<scratch-dir>"   # outside the worktree or confirmed gitignored

hoa history extract \
  --claude-root "<claude-projects-root>" \
  --omp-root "<omp-sessions-root>" \
  --pi-root "<pi-sessions-root>" \
  --codex-root "<codex-history-root>" \
  --agy-root "<antigravity-orca-history-root>" \
  --include-memories \
  --cursor-file "$OUT/extract-cursor.json" \
  --attach-brief \
  --min-lines 12 \
  --out-dir "$OUT"
```

Remove flags for any source you are not mining. Omit `--include-memories` when
project memories are not in scope. `--min-lines 12` skips short Claude Code and
OMP/Pi JSONL sessions up front, including one-turn probes.

OMP discovery includes nested subagent sessions under
`<project>/<session-dir>/*.jsonl` (except `changes.jsonl`) and marks them
`is_subagent: true`. Every source records `models`, `providers`, and
`stop_anomalies` per session and per span; abnormal assistant stops are pivots.
Use repeatable `--model-regex` and `--provider-regex` to keep only sessions with
at least one assistant turn matching those patterns; omitted filters change
nothing.

### Task briefs, prefix stripping, and silent-failure pivots

- `--strip-prefix-regex <pattern>` (repeatable) strips leading wrapper headers
  (for example, multi-agent dispatch preambles or static prompt-module headers)
  from user prompts before extracting the task brief or rendering user steps,
  with the surviving prompt text always passed through redaction.
- Each skeleton stores `brief_excerpt` extracted from the first real non-empty
  user instruction, bounded by `--brief-chars` (default `2400`; `0` disables).
  Pass `--attach-brief` to prepend a `[TASK_BRIEF]` block onto every emitted
  span of that session so downstream judges keep the original contract alongside
  mid/late-session spans.
- To prevent error-free silent failures from being dropped as `no_pivot`, the
  extractor marks two additional pivots automatically:
  - `settlement` — the final substantive assistant turn of each session.
  - `long_read_streak` — runs of consecutive read/search/inspect tool calls at
    or above `--long-read-streak` (default `25`; `0` disables) with no edits,
    writes, errors, or user turns in between.

### Incremental cursors

For a follow-up run, add `--since <ISO date>` to keep only sessions active since
then (JSONL file modification time; `threads.updated_at` for database-backed
Codex discovery). Alternatively use `--cursor-file <path>` to read and update an
incremental watermark automatically when `--since` is omitted:

- `.json` cursor path (v2) — persists `last_run_at` plus per-file `{size, lines,
  mtime_ns, brief_excerpt}`. Unchanged JSONL files are skipped, appended/resumed
  sessions extract incrementally from `lines + 1` while reusing the cached
  `brief_excerpt`, and truncated or rotated files reset to line 1 automatically.
- Any other extension (for example `.txt`) — legacy single ISO timestamp cursor.

The manifest records the cutoff. The extractor streams skeletons and spans to
disk as it parses sessions.

## Confirm the outputs

- `skeletons.jsonl` — one compact trajectory skeleton per session (`~300–600`
  tokens): all user turns, non-zero tool/hook errors, and assistant boundary
  claims, with clean read/edit runs folded. Includes failed workflow subagents.
- `spans.jsonl` — overlapping causal turn-windows (`--max-span-chars`, two-step
  overlap so root cause and resolution are not severed), tagged with `has_pivot`
  and exact source locators. Identical spans across branched sessions are
  deduplicated by content hash by default (`--no-dedup-spans` disables this).
- `memories.jsonl` — with `--include-memories`, redacted Claude project memories
  and scope-matched Codex memory summaries ready for `l3-novelty` scoring against
  live rules.
- `extract-manifest.json` — coverage by root, including Codex included/skipped
  threads and counts backed by JSONL or SQLite. For JSONL spans, locators use
  `file:Lstart-Lend` with physical lines. SQLite locators use
  `thread_history_1.sqlite#thread=<id>` and `rollout_ordinal` values, not file lines.

## Join external outcomes (optional)

When PR reviews, CI checks, or orchestration ledgers record failures on sessions
that looked error-free in the transcript, join a platform-agnostic JSONL ledger
(`outcomes.jsonl`) onto the extracted spans (and optionally skeletons) before L0
or L1 scoring:

```bash
hoa history enrich \
  --spans "$OUT/spans.jsonl" \
  --outcomes "$OUT/outcomes.jsonl" \
  --out "$OUT/spans-enriched.jsonl" \
  --skeletons "$OUT/skeletons.jsonl" \
  --skeletons-out "$OUT/skeletons-enriched.jsonl"
```

Each outcome row supplies `join_key` (any non-empty subset of `session_id`,
`branch`, `pr`, `commit`, `task_id`, `repo`, `project`; all provided keys must
match — `hoa history extract` natively emits `session_id` and `project`, while
`branch`/`pr`/`commit`/`task_id` match when present top-level or under
`metadata`), `outcome`, redacted `summary`, and optional `severity`,
`is_negative`, `source`, `url`, and `timestamp`. Matched outcomes attach to the
session's final settlement span with an `[EXTERNAL_OUTCOME]` block and
`external_outcomes` metadata; negative outcomes promote `has_pivot` to `true`
and force-retain the session in `hoa mine filter-spans` so silent failures
survive filtering. See [Delegation audit](delegation-audit.md) for the full
end-to-end audit loop.
