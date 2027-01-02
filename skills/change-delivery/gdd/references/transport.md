# Transport: the launcher contract

## Choose the route explicitly

`gdd.py` resolves the launcher from `--launcher`, then `GDD_LAUNCHER` in the
environment or [configuration](configuration.md), then `scripts/agent_run.py`.
Set it to `scripts/adapters/orca-run.py` or `scripts/adapters/paseo-run.py` to
opt into that orchestrator. Paths here are relative to the installed gdd
skill. Every launcher uses uv and stdlib Python 3.14 or newer. A reachable
orchestrator does not opt in; an unreachable one does not fall back to a
headless CLI.

Read [orca-transport.md](orca-transport.md) or
[paseo-transport.md](paseo-transport.md) only for the selected adapter, before
dispatching or interpreting its state. A run an adapter owns records
`"execution_owner": "external"`: its worktree stays reserved while the
recorded state is `running` or `unknown` and no `finalized` marker exists,
whatever the local monitor reports, and the headless runner refuses to reuse
that slug. `"backend"` stays descriptive metadata (`orca`, `paseo`). A Paseo
record written before `execution_owner` existed is still treated as external.

The optional [GDD run observer plugin](https://github.com/wxxb789/hoa/blob/main/paseo-plugins/gdd-observer/README.md)
only reads artifacts; it runs trusted, unsandboxed daemon/client code when
installed. See its [integration notes](https://github.com/wxxb789/hoa/blob/main/paseo-plugins/gdd-observer/HOA-INTEGRATION.md).
After dispatch into the canonical run root, `gdd.py stage` adds a bounded
`lineage.json` with `goal` and `stage`. A launcher that writes its own lineage
fields before returning keeps them: the dispatcher merges instead of
replacing, so core never reads an adapter's environment. A sidecar write
failure does not alter the run or its ledger entry.

## Headless platform rules

| Recorded `detach` | Dispatch session | Gateway/service restart | Logout/reboot |
|---|---|---|---|
| `systemd` | Survives | Separate user unit; not a user-manager restart | No |
| `launchd` | Survives | Separate job; not a GUI-domain restart | No |
| `setsid` | Survives | No guarantee; the double fork stays in the cgroup | No |
| `windows` | Survives | Only outside the terminating job | No |
| `tmux` (POSIX, 3.2a or newer) | Survives | Only if the server is outside the terminating cgroup/job | No |
| `herdr` (latest release) | Survives | Only if the server survives | No |

- **Auto:** Linux/WSL2 probes the user manager for at most one second and
  uses a transient unit if it reports `running` or `degraded`. macOS bootstraps
  a transient LaunchAgent in the current GUI domain; legacy submit is used
  only if bootstrap is unavailable. A failed launchctl path records
  `detach_fallback` and uses double-fork plus `setsid`, also the default on
  other POSIX hosts. Systemd and launchd preserve the dispatcher's umask.
- **Windows:** the runner uses `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`,
  trying `CREATE_BREAKAWAY_FROM_JOB` first and retrying on access denied.
  `spawn.creationflags` records the actual flags. All subprocesses, including
  shims, use `CREATE_NO_WINDOW` and hidden startup info; Python children use
  `python.exe` where available. POSIX uses no terminal emulator.
- **Opt-in only:** `GDD_RUN_DETACH=tmux|herdr` must be set in the environment.
  tmux creates a detached session; Herdr creates an unfocused tab. Missing
  executables or failed requests refuse startup. Herdr sends shell input:
  the absolute interpreter path must contain only ASCII letters, digits,
  underscores, dots, slashes, colons, and hyphens (Windows backslashes are
  converted). A private entry carries argv without shell parsing and deletes
  itself. Private environment files are removed after read; Windows creates
  them with a protected current-user DACL. The `supervisor` handle lets the
  runner or a later reader clean up the job, session or tab. Use `kill` to
  stop the agent as well.
- **WSL2:** prefer native Linux binaries and a Linux-filesystem run root.
  Both launchers warn for interop `.exe` targets and run roots on a Windows
  mount (process exit, locks and renames can fail). Map the observer
  separately.

Launchd is tested with stubs. The real systemd tests require a reachable user
manager; the WSL2 double-fork test verifies session survival, not a macOS
live run. Real agent CLI smoke is opt-in via `GDD_SMOKE_AGENTS`.

## Launcher contract

```text
<launcher> start --name SLUG --prompt FILE --schema FILE [--cwd DIR] [--model M] [--thinking L] [--max-time D] [--profile P] [--lint-paths]
<launcher> list
<launcher> status SLUG
<launcher> result SLUG
<launcher> answer SLUG
<launcher> tail SLUG [N]
<launcher> kill SLUG
```

- Detach execution and its artifact monitor from the dispatching session.
- Use `<run_root>/<YYYY-MM-DD>/<SLUG>/` for `prompt.md`, `run.json`,
  `stderr.log`, `exit.code`, final `answer.md` and `state.json`. The run
  directory keeps no copy of the Host's stdout; each Host keeps its own
  session history.
  Finish old-layout runs with their old launcher before upgrading; the
  dispatcher no longer finds or reserves those runs.
- Keep `name`, `state`, `exit`, `cwd`, `started`, `ended` and `duration_s`
  current. States: `running|done|failed|killed|unknown`. Missing state is
  unknown. `GDD_RUN_ROOT` defaults to
  `${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/runs` (under the user profile,
  not LocalAppData, on Windows).
- Accept `--schema`. If checked, report `result: valid|invalid|missing` and
  write `result.json` only when valid. Mark counters that may not cover the
  whole run as partial (`tool_calls_partial`, `turns_partial`, `cost_partial`).
- A launcher that has typed evidence records `provider_failure` on a finished
  run: `{status, kind, source}` when the run did not end `done` and the model
  provider failed its last request (quota, rate limit, overload or outage), else
  null. `status` is the HTTP error status or null, `kind` the Host's own error
  kind or null (not both null), `source` the type of the parsed event that
  carried them. A status counts when it is 402, 429 or 5xx, or when the provider
  typed an exhausted quota; without a status the kind decides. Only typed event fields
  are read, never message or stderr text, nor a value the Host took from that
  text. With null or no key (an external adapter) there is no evidence, and a
  failed run that did not time out or die is an agent error.

## Headless runner (`agent_run.py`)

`--agent`, then `GDD_AGENT` (env, then config), then `omp`. An
`<AGENT>_BIN` override takes precedence over PATH. A `.py` runs through the
current interpreter; a Windows batch shim uses `%COMSPEC%` and is refused for
metacharacters (`" & | < > ^ ( ) % !` or newlines).
The Omo and Copilot routes require a native executable on Windows: set
`OMO_BIN` or `COPILOT_BIN` if PATH would only find a batch shim.
Pass `--lint-paths` to `start` to emit non-blocking stderr warnings for
absolute paths referenced in `--prompt` that do not exist on disk (useful when
briefing literal-following workers).

All eight standard CLI routes ship built into `gdd` under
`scripts/routes/<agent>.py`, so installing `gdd` alone enables `omp`, `dsh`,
`codex`, `claude`, `pi`, `opencode`, `omo`, and `copilot` with zero extra
route installs. Optional custom or override routes may still live in a sibling
`gdd-route-<agent>/scripts/route.py` (or legacy `gdd-route-cc` for `claude`)
beside the lexical path of `gdd` (or under `GDD_SKILLS_ROOT`, where env
overrides the `[gdd]` config file). A route sets `resume=True` when its argv
continues the session in `args.resume`, as all eight built-ins do;
`gdd.py stage --resume-run` refuses a route that does not.

Route documentation (configuration, input, and exit-0 success marker):

- [OMP route (`omp`)](routes/omp.md)
- [DSH route (`dsh`)](routes/dsh.md)
- [Codex route (`codex`)](routes/codex.md)
- [Claude Code route (`claude`)](routes/claude.md)
- [Pi route (`pi`)](routes/pi.md)
- [OpenCode route (`opencode`)](routes/opencode.md)
- [Omo route (`omo`)](routes/omo.md)
- [GitHub Copilot CLI route (`copilot`)](routes/copilot.md)

- **End states:** stop is killed/143; signal exit codes are kept
  (`130/137/143/-2/-9/-15`). Max time ends the run as failed/124 with a
  `max_time exceeded` state note. Kill writes `stop` and the runner
  terminates the agent group (TERM, wait five seconds,
  KILL; Windows `taskkill /T /F`). If the runner is gone, kill requires a
  verified process start time. A reused PID counts as gone; a live,
  unverifiable PID is never signalled. Zombie-only groups count as stopped.
  A `finalized` marker alone does not prove the stop: while the recorded agent
  process is alive, `kill` exits 1 and names its PID.
- **Recovery:** once startup grace expires, a reader finalizes abandoned
  running state as failed/-1 with `stale_recovered`, or killed if stop was
  requested. Dispatcher and ledger liveness reads report stale without writing,
  except that an externally owned run keeps its recorded state.
  New runs keep a private snapshot of the validated route for detached startup
  even after uninstall. Keep `GDD_RUN_ROOT` in a trusted location: these
  artifacts include executable route code.
- **Recovery:** a reader that settles a run whose runner died writes
  `stale_recovered`, keeps the counters and `session_id` from the last
  progress tick and marks them partial, and writes an empty `answer.md`. The
  Host's own session still holds the text.
- **Live view:** each progress write (every 2 s) and the final `state.json`
  carry what the run is doing, folded from the agent's stdout:
  - `current_tool`: `{name, detail, since}` for the open tool call, or `null`.
    `detail` is the call's intent or its main argument (description, command,
    path, query, ...), at most 160 characters. It is cleared by the stream's
    end event for that call. Set only on routes whose stream reports a tool
    start and its end: Claude, Codex, DSH, OMP, Pi, and Omo. OpenCode reports
    each tool once after it finished, and Copilot's end event is not
    documented, so on those routes the call appears in `activity` only.
  - `last_event_at`: the time of the last stdout line folded; it stays put
    while the stream pauses.
  - `activity`: the last 50 entries, oldest first, each `{kind, at,
    summary}`: the event type, its time, and a one-line summary of at most
    160 characters (the tool and its detail, or the first text the event
    carries).
- **`tail SLUG [N]`** prints the last N (default 20) `activity` entries from
  `state.json` as `kind: summary`.
- **Provider failures:** each built-in route reads these fields for
  `provider_failure`. A Host may fill a typed field from the wording of the
  message; such a field never decides on its own, and the failures that leaves
  unrecorded are agent errors, listed below.

  | Route | Typed fields | Not covered |
  |---|---|---|
  | `claude` | `result`: `api_error_status`, `api_error_type`, `api_error` | an exhausted balance that is neither typed `billing_error` nor a 402, 429 or 5xx (Anthropic's HTTP 400); a broken stream Claude reports as `unexpected_response` |
  | `codex` | none: `--json` errors are message text only (its session log types them in `codex_error_info`, which is not read) | every provider failure |
  | `copilot` | `session.error`: `statusCode`, `errorType`, `providerErrorType`; `model.call_final_result`: `result` | an exhausted balance the provider types as an invalid request (Anthropic's HTTP 400); an error inside a stream (it has no status) whose type the route does not list |
  | `dsh` | `final.reason.error`: `status`, and `code` (`STREAM_CLOSED` only, without a status) | other failures without a 402, 429 or 5xx status, such as a refused connection (DSH may take their code from the wording); not run against the CLI, read from its source |
  | `omo` | assistant message: `providerDiagnostic`, `diagnostics[].details.statusCode` (Anthropic API) | a quota or balance Omo reports only as its usage-limit cause; errors it leaves untyped: its OpenAI Responses API, and an error inside a stream whose code it does not know, such as `server_error` |
  | `omp` | assistant message: `errorStatus`, only when `errorId` has bit 1024 (an HTTP error response OMP will not retry, such as one that said `x-should-retry: false`) | exhausted quotas and balances, 402 included (OMP sets no bit 1024 on a usage limit); errors reported inside a stream; a 429 or 5xx response without that bit; a failure without a response, such as a refused connection |
  | `opencode` | `error.error`: `status`, `type` | a quota or balance without a 402 or 429 status; retries that reach `--max-time` (the run times out); errors reported inside a stream |
  | `pi` | assistant message: `diagnostics[].details` (Bedrock and Pi Messages APIs) | its other APIs |

- **Results:** when a route does not use a native schema flag, the stage
  prompts for JSON. Prefer structured output, then the whole answer as
  JSON, then its last JSON fence. Validation does not change run state;
  native rejection can fail the underlying turn. Keep a preceding report
  above the JSON in `answer.md` on native schema routes.

| Setting | Default / scope |
|---|---|
| `GDD_SKILLS_ROOT` | lexical sibling skills root; environment then gdd config |
| `GDD_RUN_DETACH` | `auto`; env then gdd config; also applies to an adapter's monitor |
| `GDD_RUN_START_GRACE_SECONDS` | 60 |
| `GDD_RUN_STOP_WAIT_SECONDS` | 20 |
| `GDD_RUN_DRAIN_TIMEOUT_SECONDS` | 30 (at most 5 on stop); expiry marks `stream_incomplete` |
| `GDD_RUN_MAX_MB` | 512 MiB; `off` or a nonpositive value disables automatic cleanup |
| `GDD_RUN_RETENTION_DAYS` | 7 days |
| `GDD_RUN_GC_MIN_INTERVAL_SECONDS` | 60 seconds between scans; `0` disables cooldown |
Retired runner environment keys warn.

After a successful headless or adapter start, a detached worker checks the run root.
The cleanup settings resolve from the environment, then `[gdd]` in `hoa/skills.{toml,json,yaml,yml}`, then the defaults above.
Only when the total regular-file size exceeds the budget does it remove finalized runs, oldest first,
until the root fits or no eligible runs remain. Both the `finalized` marker and the recorded `ended`
time (or `started` when `ended` is unavailable) must be strictly older than retention. Unfinalized,
live, and ledger-referenced runs are retained, and symlinks are not followed. The worker serializes
scans with `.gc.lock` and skips busy `.start.lock` or an adapter's `refresh` claim.

## Rules that come from delivery, not transport

One fresh run per stage. An interrupted turn is not resumed with a raw launcher call: reconcile the
run's partial work first (phase 7); a further attempt is a new `gdd.py stage` dispatch that spends a
round, with `--resume-run <run>` when it should continue that run's session
([managed resume](phases/07-ledger.md#managed-resume)). Poll at turn boundaries. Never attach a
second writer to a live turn. Use a separate worktree for concurrent increments; serialize heavy
gates on constrained hosts and build artifacts before checking them.

## What to read from a finished run

Read `result SLUG` and `answer.md`, then run the repository's gates yourself.
`done` means a successful CLI turn or observed native idle without pending
permissions, not proof of stage success. Native exit codes classify observed
state; an idle native agent remains resumable until explicitly deleted.
