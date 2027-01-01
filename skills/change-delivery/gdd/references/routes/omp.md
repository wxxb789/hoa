# OMP route (`--agent omp`)

Run long OMP print-mode jobs through GDD's shared detached runner. Built into `gdd` (`scripts/routes/omp.py`).
For detachment, timeouts, cleanup, state and artifact formats, see
[GDD transport](../transport.md). Use its runner, not a bare background job.

## Dispatch

- GDD selects OMP by default when no route is configured; pass `--agent omp` for standalone
  dispatch. `OMP_BIN` overrides the executable on PATH. Use a native executable on Windows
  for multiline prompts. Set an explicit model and compatible thinking effort when they must
  be reproducible. The route forwards `--profile`, model, thinking, and the explicit resume ID;
  the prompt is last. `gdd.py stage` resolves `--profile` from the CLI flag, `roles.<stage>.profile`,
  or `GDD_PROFILE` (env/config). Results use prompted JSON, not a native schema flag.
- The adapter selects print mode, JSON events and non-interactive approval (`yolo`).
  Launch only with operator authority, an isolated worktree, bounded permissions and
  independent gates. Agent output is not authorization to publish or alter shared state.
- Stage-scoped skill loading trims Turn-1 prompt overhead: when invoked with `--stage`
  (automatically forwarded by `gdd.py stage` for the bundled OMP route), Stage 1 (`implement`,
  plus `apply`/`fix`) passes `--no-skills` by default unless opted out via `--with-skills` or
  `GDD_OMP_STAGE_SKILLS=all` (env or `[gdd]` in `~/.config/hoa/skills.toml`). For Stage 2 (`simplify`) and
  Stage 3 (`review`), pass `--skill <name-or-path>` (or configure `GDD_OMP_STAGE_SKILLS`, e.g.
  `simplify=<skill>,review=<skill>`) to emit `--no-skills --skill <exact-skill-path>`; if a
  requested skill is absent on disk, the route warns on stderr and falls back cleanly to
  `--no-skills`. OMP keeps a hidden skill (`disable-model-invocation: true` or `hide: true`) out
  of the worker's listing even under `--skill`, so the route also attaches that skill's
  `SKILL.md` to the prompt as an `@file` argument.
- The optional POSIX `scripts/omp-run.sh` (at `../../scripts/omp-run.sh` relative to this file)
  sets `GDD_AGENT=omp` and forwards to the shared runner; `OMP_RUN_SH` can override it. The
  legacy runner `--backend` is ignored with a warning; it does not select a supervisor.

Run from any working directory with `<gdd-skill-dir>` pointing to the installed `gdd` skill directory:

```text
uv run <gdd-skill-dir>/scripts/agent_run.py start --agent omp --name SLUG --prompt FILE --cwd DIR --max-time DURATION
uv run <gdd-skill-dir>/scripts/agent_run.py status SLUG
```

Only if a script command fails (for example `uv` is not found), read
[the runner troubleshooting reference](../troubleshooting.md).

## Observe and accept

1. Poll runner `status` at turn boundaries; use bounded `tail` for event progress, not raw
   NDJSON or process-name matching. Budget time for all child work; serialize heavy gates on
   constrained hosts.
2. Require the last assistant `message_end.stopReason` to be present and not `error`,
   `aborted`, or `length`. Read `answer.md` and the result; exit zero alone cannot prove
   completion, especially for empty, truncated or still-waiting answers. Require actual gate
   exit codes; a background verifier may die at runner cleanup. Re-run the repo gate yourself.
3. On `ECONNREFUSED`, check whether operator configuration or logs confirm an endpoint
   restart. If confirmed, retry once after recovery; if it fails again, report or select an
   authorized fallback rather than retrying indefinitely. Do not infer a model defect.

## Recover

A gdd stage run continues with `gdd.py stage --resume-run <run>`
([managed resume](../phases/07-ledger.md#managed-resume)). For a run gdd did not dispatch, use runner
`list` or `status` to distinguish a live run from a stale one and recover its recorded `session_id`,
then start a new named runner invocation with `--agent omp` and `--resume <id>`; the prompt should
state what remains of the interrupted work.
Do not use implicit last-session selection or TTY-only restoration for headless recovery.
For interactive steering, use the installed CLI's interactive resume on that ID only after
the headless process has stopped. Never attach two writers to one session.
