# Native Orca adapter

This reference applies only to `scripts/adapters/orca-run.py`. The
[launcher contract](transport.md#launcher-contract) still applies, and it is
read only when this adapter is selected.

`HOA_ORCA_BIN` overrides the executable, then `ORCA_BIN`, then `orca` on PATH.
An executable path or a JSON argv array is accepted; only the executable is
resolved, never the remaining literal arguments. Every optional knob is
`HOA_ORCA_*`:

| Variable | Meaning | Default |
|---|---|---|
| `HOA_ORCA_ENVIRONMENT` | Orca server selector passed to every verb; `local` pins this machine | `local` |
| `HOA_ORCA_AGENT` | Orca agent id for direct adapter use; the dispatcher's resolved `GDD_AGENT` wins, then `omp` | `omp` |
| `HOA_ORCA_ITEM` | `--item N` for a worker started from a bot's own chat | none |
| `HOA_ORCA_RUN` | `--run R` to bind the worker to an existing Run | none |
| `HOA_ORCA_KEEP_OPEN` | `1`/`true`/`yes`/`on` keeps the worker's chat after it finishes | off |

Each key resolves through the shared gdd chain: environment, then
`[gdd]` in `<repo>/.hoa/skills.{toml,json,yaml,yml}` or
`$XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}` (fallback `~/.config/hoa/skills.toml`), then
the default. `ORCA_BIN` is an environment-only legacy alias for `HOA_ORCA_BIN`.

- **Dispatch:** `worker-start --environment <env> --spec-file prompt.md
  --worktree path:<cwd> --agent <agent>` plus `--model`/`--effort` only when a
  model is set (`--effort` requires `--model` on Orca). The prepared worktree is
  reused: `--worktree path:<cwd>` and no `--repo`, and no worktree creation flag
  such as `--name`, which Orca rejects for an existing worktree. The run name is
  passed as `--task-title`. A requested thinking level without a model warns
  and is not forwarded. `--max-time` is refused: Orca's `--timeout-ms` bounds
  only the start wait. Raw receipts are appended to `cli.ndjson`.
- **Identity:** `state.json` records `execution_owner: "external"`,
  `backend: "orca"`, `dispatch_id`, `task_id`, `run_id`, `terminal`, `cwd`,
  `environment` and the executable prefix. A start whose outcome Orca cannot
  confirm (`outcome_unknown`) is recorded as `unknown` and is never resent; a
  failed start records its dispatch identity and fails the launch, and a refusal
  that returns no dispatch identity is recorded as `failed` so it does not
  reserve the worktree. While its monitor lives, `gdd.py stage --wait` keeps
  polling an unconfirmed start instead of reporting it ended.
- **Lifecycle:** `status` and the detached monitor call
  `worker-show --dispatch ID --json`. `starting`/`ready`/`stopping` are
  `running`; `succeeded` is `done`; `failed` is `failed`; `stopped` and
  `abandoned` are `killed`; `start_unknown` and `stop_unknown` are `unknown`.
  A running worker whose liveness is `exited` or `unverifiable` stays `unknown`
  until Orca records an outcome. An unreachable server or a missing, mismatched
  dispatch, or a workspace path that disagrees with the requested `cwd` is
  `unknown`, never success.
- **Human waits:** `worker-show --json` reports Orca's `waitingOnHuman` summary
  of `observation.agentWait`; a string is recorded as `waiting_on_human` and
  `unknown` (never evaluated) is not. A worker parked on a prompt only a human
  can answer is healthy `running`, not `failed`.
- **Answer:** `worker-read --environment <env> --dispatch ID --source auto
  --limit 100 --json` supplies the final
  assistant text: the last transcript message carrying text, else the terminal
  tail. It is written to `answer.md`; `--schema` validation writes `result.json`
  when valid; `finalized` is written only on a terminal state. An unreadable
  answer stays absent and `answer` exits nonzero with the exact `worker-read`
  argv.
- **Kill:** `worker-stop --dispatch ID --json` fences the worker and its helpers
  and never deletes the worktree. A confirmed stop captures the final output and
  finalizes killed/143; `stop_unknown` stays `unknown` and the command exits
  nonzero so the operator can retry. A worker that settled first keeps its own
  outcome.
- **Claim:** a persistent `refresh` kernel lock serializes observations. One CLI
  call times out in 60 seconds; one claim attempt waits 30. Contention does not
  update state.
