# GitHub Copilot CLI route (`--agent copilot`)

Requires [gdd](../../SKILL.md) and an authenticated GitHub Copilot CLI in
PATH, or an executable path in `COPILOT_BIN`. On Windows use the real
`copilot.exe`, not a batch shim.
Select `GDD_AGENT=copilot` for gdd stages, or pass `--agent copilot` to
[gdd's runner](../../scripts/agent_run.py).

The route sets the working directory through the runner and sends the prompt
with `--prompt`, stdin closed. On Windows the prompt must fit within the
Windows command-line limit along with the other arguments. It disables
`ask_user`, eager PowerShell resolution, and CLI auto-update. `--allow-all`
allows tools, paths and URLs without approval; it is not a sandbox.

- With no override, Copilot selects its own model. Optional `--model` and
  `--thinking` map to `--model` and `--reasoning-effort`, respectively.
- Fresh runs pass `--session-id UUID` (supported by Copilot CLI 1.0.129). The
  runner records the UUID in `state.json` before the child starts, so a timeout
  or interruption before the first JSONL event does not lose the ID. Pass
  `--resume ID` to the runner, not in `--extra`, using the original working
  directory and Copilot configuration. Copilot must have saved the session;
  an interruption before that point can leave an ID with nothing to resume.
- `--output-format json` selects JSONL instead of plain text. The runner
  requires both process exit 0 and a terminal `result.exitCode` of 0; it
  reads answer text from `assistant.message`, not streaming deltas.
- There is no native schema flag in this route: the stage prompts for JSON
  and the runner validates the result.

## Custom agents

`--agent copilot` selects the gdd route. To select a Copilot custom agent
from `.github/agents/` or `$COPILOT_HOME/agents/` (default `~/.copilot/agents/`),
set `GDD_COPILOT_AGENT` or `copilot_agent` under `[gdd]` in the operator's
configuration. The default is unset (Copilot's default agent). An explicit
Copilot `--agent` in the runner's `--extra` takes precedence:

```sh
uv run path/to/gdd/scripts/agent_run.py start --agent copilot --name review --cwd . --prompt brief.md \
  --extra='--agent review-only --add-dir "./shared agents"'
```

`--add-dir` can load agents and skills from an additional trusted directory.
On a fresh run, append `--trust-folder` inside `--extra` to trust the working
directory's configuration for that run only. Copilot refuses to combine it
with `--session-id` or `--resume`, so this opt-in run has no pre-assigned ID.
For early-interruption recovery, trust the reviewed directory interactively
before starting and omit `--trust-folder` on dispatch. A custom agent's tool
list constrains what Copilot offers the model; it does not sandbox the CLI.

With a BYOK provider in `$COPILOT_HOME/providers.json`, pass the runner's
`--model` explicitly. On CLI 1.0.129 the provider can reject startup with
`Error: No supported model available` before reading the custom agent's `model:`.

## MCP and telemetry

Before an MCP-dependent dispatch, start Copilot interactively in the same
directory with the same configuration. Use `/mcp show SERVER` to check the
connection and `/mcp auth SERVER` to complete browser OAuth if required. Wait
for the server to connect before dispatching; these commands need no model
turn. `copilot mcp list --json` is a configuration inventory, not proof of
authentication. The runner does not read OAuth token files or perform OAuth.

`state.json` records `observed_model` and `observed_provider` when Copilot reports
them; requested arguments are not used as observations.

To collect MCP status or billing metadata, set `GDD_COPILOT_TELEMETRY=1` or
`copilot_telemetry = true` under `[gdd]` in the operator's configuration. The
default is off; `GDD_COPILOT_TELEMETRY=0` overrides an enabled configuration.
The runner records the choice at dispatch for recovery and retains raw JSONL
in its usual event log regardless of the setting.
When enabled and reported by Copilot, `state.json` and `agent_run.py status NAME`
include a `telemetry` object:

- `mcp_server_status`: latest reported status for each server, including
  unresolved `needs-auth` or `failed`. A later `connected` replaces earlier
  statuses. Missing status is unknown; MCP status does not decide the run exit.
- `copilot_usage`: premium requests, API/session durations and code-change
  counts from terminal `result.usage`. `codeChanges.filesModifiedCount` counts
  reported files without copying their paths into run metadata. Copilot CLI
  1.0.129 does not report token counts in `result.usage`; it cannot satisfy a token cap.

See [gdd transport](../transport.md) for detach, logs and
recovery. Check the stage result and run the repository's gates independently.
