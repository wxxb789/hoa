# gdd: Goal-driven delivery and agent routes

> **English** · [简体中文](gdd.zh-CN.md) · [Repository home](../README.md)

Use the [gdd protocol](../skills/change-delivery/gdd/SKILL.md) when a written goal defines one
machine-checkable repository increment. It coordinates fresh authoring runs per
stage, operator-run gates, a scripted merge check, and a resumable ledger.
The [goal contracts directory](goals/README.md) shows where this repo keeps its
active contracts.

For a written, bounded task handed to one external coding CLI, use
[lightweight delegation](../skills/change-delivery/gdd/SKILL.md#lightweight-delegation).
Run it in an isolated worktree and verify the result independently; it needs
no stage ledger, PR, merge gate, or merge.

## External skill dependencies

GDD's review, simplification, and quality-gate stages pair cleanly with HOA's curated
external skill packs (`EveryInc/compound-engineering-plugin` `ce-*` and
`backnotprop/pstack`, declared in [`catalog/external-skills.yaml`](../catalog/external-skills.yaml)).
Install them alongside `gdd` in one command:

```sh
hoa deps install --source compound-engineering-plugin --source pstack
# Or without installing hoa globally:
uvx --from git+https://github.com/wxxb789/hoa hoa deps install --source compound-engineering-plugin --source pstack
# Preview manual `npx skills add ...` commands:
hoa deps install --source compound-engineering-plugin --source pstack --dry-run
```

Check installed vs missing external skills at any time with `hoa deps status`.

## Local-first headless runs

The default transport is local headless: the bundled
[`agent_run.py`](../skills/change-delivery/gdd/scripts/agent_run.py) runner starts the
selected CLI in this repository. It needs no daemon, server, or orchestrator
state; exit status and artifacts are files under `GDD_RUN_ROOT`, and the ledger
is the `GDD_STATE_FILE` file. The default path reads none of the orchestration
transport documentation.

Operators who maintain a concise worker guidance file may opt in via
`GDD_WORKER_GUIDANCE_FILE` (in the environment or `[gdd]` in `hoa/skills.toml`, or
`--guidance-file` on `gdd.py stage`): when set, `gdd.py stage` validates that
the file exists and is readable, and injects a `Read first` pointer into
authoring prompts (`implement`, `apply`, `fix`); read-only stages (`review`,
`simplify`) ignore the env/config key and reject explicit `--guidance-file`,
and leaving it unset keeps prompts byte-identical.

`GDD_AGENT` selects the CLI (default `omp`). All eight standard CLI routes ship
built into `gdd` under `scripts/routes/<agent>.py`, so installing `gdd` alone
works out of the box with zero extra route installs. Optional custom sibling `gdd-route-<agent>/scripts/route.py` overrides (plus
the legacy `gdd-route-cc` directory name for `claude`) remain supported via
`GDD_SKILLS_ROOT`.

| Agent | `GDD_AGENT` | Built-in route module | Route notes |
|---|---|---|---|
| OMP | `omp` | `scripts/routes/omp.py` | [omp.md](../skills/change-delivery/gdd/references/routes/omp.md) |
| DeepSeek Harness | `dsh` | `scripts/routes/dsh.py` | [dsh.md](../skills/change-delivery/gdd/references/routes/dsh.md) |
| Codex | `codex` | `scripts/routes/codex.py` | [codex.md](../skills/change-delivery/gdd/references/routes/codex.md) |
| Claude Code | `claude` | `scripts/routes/claude.py` | [claude.md](../skills/change-delivery/gdd/references/routes/claude.md) |
| Pi | `pi` | `scripts/routes/pi.py` | [pi.md](../skills/change-delivery/gdd/references/routes/pi.md) |
| OpenCode | `opencode` | `scripts/routes/opencode.py` | [opencode.md](../skills/change-delivery/gdd/references/routes/opencode.md) |
| Omo | `omo` | `scripts/routes/omo.py` | [omo.md](../skills/change-delivery/gdd/references/routes/omo.md) |
| GitHub Copilot | `copilot` | `scripts/routes/copilot.py` | [copilot.md](../skills/change-delivery/gdd/references/routes/copilot.md) |

See the [transport contract](../skills/change-delivery/gdd/references/transport.md) for configuration,
answer retrieval, completion rules, and platform evidence.

## Native Orca adapter (opt-in)

Point `GDD_LAUNCHER` at
[`adapters/orca-run.py`](../skills/change-delivery/gdd/scripts/adapters/orca-run.py)
to run each stage as an Orca worker instead of a local process. The adapter
shells out to the `orca` CLI, so it needs a reachable Orca server plus that CLI;
reachability never changes the selected launcher automatically.

| Setting | Meaning | Default |
|---|---|---|
| `HOA_ORCA_BIN` | `orca` executable path or JSON argv array | `orca` on `PATH` |
| `HOA_ORCA_AGENT` | Orca agent for stages; `GDD_AGENT` wins | `omp` |
| `HOA_ORCA_ENVIRONMENT` | Orca environment passed to `worker-start` | `local` |
| `HOA_ORCA_ITEM`, `HOA_ORCA_RUN` | Orca item or run to attach the worker to | none |
| `HOA_ORCA_KEEP_OPEN` | Keep the worker terminal open (`1`, `true`, `yes`, `on`) | off |

Each key resolves from the environment, then `[gdd]` in
`$XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}` (fallback `~/.config/hoa/skills.toml`), then the default (operator-only; `<repo>/.hoa/skills.*` cannot supply `HOA_ORCA_*`); `ORCA_BIN` is an
environment-only alias for `HOA_ORCA_BIN`. The adapter records `cli.ndjson` and
its state under `GDD_RUN_ROOT`; `--model` and `--thinking` (whose defaults are
`GDD_MODEL` and `GDD_THINKING`) reach `worker-start` when supplied, and a
thinking level without a model is ignored with a warning because Orca rejects
`--effort` without `--model`.

## Native Paseo adapter (opt-in)

[`adapters/paseo-run.py`](../skills/change-delivery/gdd/scripts/adapters/paseo-run.py)
runs stages as Paseo agents. It needs a reachable Paseo daemon and the `paseo`
CLI; `PASEO_BIN` overrides the executable. It is independent of the Orca
adapter: select exactly one with `GDD_LAUNCHER`. Both adapters are optional, and
the transport contract documents native and headless platform evidence
separately.

## Optional Paseo GDD Observer

The [GDD Observer](../paseo-plugins/gdd-observer/README.md) is read-only and
neither launches runs nor changes the selected transport. It is not installed
by `npx skills`. The sidebar footer's **GDD runs** row opens the global
`runs` screen; the plugin also has a separate settings screen.

Read the plugin guide for installation, settings, observed artifacts, trust,
development checks, and removal. The
[integration guide](../paseo-plugins/gdd-observer/HOA-INTEGRATION.md) explains
the shared `GDD_RUN_ROOT` and route integration. Review the source before
installing: plugins execute trusted, unsandboxed code in the Paseo daemon
and client. Registration and runtime settings stay local.
