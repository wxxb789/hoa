# hoa: Agent skills and goal-driven delivery

> **English** · [简体中文](README.zh-CN.md)

[![hoa CI status](https://github.com/wxxb789/hoa/actions/workflows/ci.yml/badge.svg)](https://github.com/wxxb789/hoa/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

hoa is an open collection of skills for AI coding agents: get ready-to-use
Claude Code skills or install them for Codex, OpenCode, Pi, and other runtimes
with [`npx skills`](https://github.com/vercel-labs/skills), or use
[gdd for goal-driven delivery](docs/gdd.md).

## 60-second quick start

1. **Pick the mode.** Semi-Auto keeps you in the loop for daily, incremental work;
   Full-Auto (GDD) hands a written, machine-checkable increment to staged agent runs.
   See the [development paradigm](docs/development-paradigm.md).
2. **Install skills and the CLI.** `npx skills add wxxb789/hoa -g -s '*' -y` installs
   every general skill (`-s <name>` installs one). `uv tool install
   git+https://github.com/wxxb789/hoa` installs the `hoa` CLI
   (`uvx --from git+https://github.com/wxxb789/hoa hoa` runs it without installing).
   Then install HOA's curated external skill dependencies (`ce-*`, `mattpocock/skills`,
   `backnotprop/pstack`) in one command:
   `hoa deps install` (or `uvx --from git+https://github.com/wxxb789/hoa hoa deps install`;
   use `--dry-run` to preview commands and `hoa deps status` to check installed vs missing).
3. **Configure one decision model.** Set `HOA_DECISION_PROVIDER=openai`, `gemini`, or
   `typesafe` and the matching `OPENAI_API_KEY`, `GEMINI_API_KEY`, or
   `TYPESAFE_API_KEY`; verify with `hoa decide --check` (or
   `uvx --from git+https://github.com/wxxb789/hoa hoa decide --check`). It prints the
   resolved endpoint or fails loudly. Skills that never judge with a model need nothing here.
4. **Run GDD locally, or add an orchestrator.** GDD runs pure local headless by
   default with zero orchestrator overhead: install `gdd` plus one route skill, then
   pick the CLI with `GDD_AGENT=omp|codex|claude|pi|opencode|dsh|omo|copilot`. Orca
   (native, [`adapters/orca-run.py`](skills/engineering/gdd/scripts/adapters/orca-run.py)
   with `HOA_ORCA_*`) and Paseo
   ([`paseo-run.py`](skills/engineering/gdd/scripts/adapters/paseo-run.py)) are
   strictly opt-in adapters. See [gdd](docs/gdd.md).

## Install agent skills

Pick a skill from the [catalog](index.md#catalog), then use its generated command
in the [install guide](index.md#install). For a standalone skill, for example:

```sh
npx skills add wxxb789/hoa -g -s report-claim-audit
```

`-g` installs globally; omit it for the current project. Add `-a <agent>` to
choose a runtime. For skills with siblings, use the generated command so they
land in the same skills root: `npx skills` does not install dependencies
automatically. Installing the collection with `npx skills add wxxb789/hoa -g -s '*' -y`
installs all general skills under `skills/` and skips `hermes-skills/` automatically;
Hermes operators can install `hermes-skills/` separately.

In the source tree general skills live at `skills/<category>/<name>/` (and Hermes-only
skills live flat at `hermes-skills/<name>/`); categories are a checkout convenience only —
installs keep the flat `<skills-root>/<name>/` layout and every command stays name-based.

### External skill dependencies (`ce-*`, `mattpocock/skills`, `pstack`)

HOA's Semi-Auto and Full-Auto GDD workflows pair HOA's own skills with curated external skill
packs declared in [`catalog/external-skills.yaml`](catalog/external-skills.yaml) (never vendored):

- **Compound Engineering (`EveryInc/compound-engineering-plugin`)**: `ce-code-review`, `ce-debug`,
  `ce-optimize`, `ce-pov`, `ce-simplify-code`, `ce-babysit-pr`, `ce-resolve-pr-feedback` (Semi-Auto + Full-Auto GDD).
- **Matt Pocock (`mattpocock/skills`)**: `grilling`, `codebase-design`, `domain-modeling`,
  `improve-codebase-architecture`, `wizard`, `perfect-docs`, `writing-for-agents` (Semi-Auto).
- **Poteto (`backnotprop/pstack`)**: engineering principles, `architect`, `arena`, `tdd`,
  `interrogate`, `correct`, `sharpen`, `reframe`, and verification-skill builders (Semi-Auto + Full-Auto GDD).

Install all curated external dependencies in one command:

```sh
# With hoa CLI installed
hoa deps list            # inspect grouped external packs, reasons, and modes
hoa deps status          # check installed vs missing skills in your skills directory
hoa deps install         # install all curated external dependencies via npx skills add

# Or run directly without installing hoa
uvx --from git+https://github.com/wxxb789/hoa hoa deps install

# Preview exact manual `npx skills add ...` commands without executing them
hoa deps install --dry-run
```

Add `--source <name>` to install one pack (e.g. `compound-engineering-plugin`, `mattpocock-skills`,
`pstack`), `--agent <agent>` to target a specific runtime, or `--project` for project-local scope.
For manual installation without the CLI, run the commands printed by `hoa deps install --dry-run`
(or `uv run --locked python .harness/checks/check_external_skills.py render-install`).

## What's inside

This is a monorepo of separate parts, not a harness you have to install as a
unit. Use the parts you need; individual skills can have documented dependencies.

### Agent skill catalog

The installable [`skills/`](skills/) catalog is for people looking for reusable
agent capabilities across software development, work management, and
self-management. Start with the [generated skill catalog](index.md#catalog).

- **Evidence and verification:** audit claims, enforce evidence boundaries, and
  verify delegated work or measurement campaigns.
- **Skill lifecycle:** `hoa-skill-*` skills create, review, port, curate, and audit
  skills. There are also explicit-only practice and repository retros.
- **Writing:** draft and revise publishable prose, including analytical
  arguments backed by evidence.
- **Delivery:** define deliverables, check package releases, and close out
  project phases.
- **Other capabilities:** converge on a spec, consolidate research, and work
  across specialized workflows such as privileged handoffs and interactive setup wizards.
- **Hermes operations (opt-in, [`hermes-skills/`](hermes-skills/)):** `hermes-*` skills live
  outside `skills/` for people operating Hermes, covering model routing, Kanban, updates, and runtime repairs.

### gdd: Goal-driven delivery

For repository owners handing off a written, machine-checkable increment,
[`gdd`](skills/engineering/gdd/SKILL.md) defines the delivery protocol: goal, staged agent
runs, operator-run gates, and a scripted merge check. For a single external
CLI handoff, lightweight delegation stops at independent acceptance without
a stage ledger or merge. Install the agent route
separately. OMP (`gdd-route-omp`) is the only model-visible route; DeepSeek
Harness, Codex, Claude Code, Pi, OpenCode, Omo, and GitHub Copilot routes are hidden. The optional
[Paseo GDD Observer](paseo-plugins/gdd-observer/README.md) is a read-only plugin,
not part of skill installation.

Start with the [gdd delivery and transport guide](docs/gdd.md).

### Harness extensions

Opt-in runtime extensions live under [`extensions/`](extensions/):

- **[`dsv41f-enhance`](extensions/dsv41f-enhance/README.md):** Model-gated prompt guidance and
  deterministic pre-tool shell guardrails (`L27`/`L28`/`L34`) for DeepSeek V4.1 Flash sessions
  across `omp`, `pi`, `omo`, `opencode`, `dsh`, and `hermes` — adding zero prompt tokens or
  interception overhead to non-DSv4.1F models.

### Routing and skill necessity evals

For maintainers and evaluators: routing cases test which skill a request should
select, while the necessity runner compares task outcomes with no skill, terse
instructions, and the full skill. CI validates routing cases and the recorded
baseline offline; live comparisons are separate.

Start with the [evaluation runner guide](evals/README.md).

### Repository tooling and CI gates

For contributors maintaining hoa: [`.harness/`](.harness/README.md) runs the unified repo gate (`uv run --locked python .harness/check.py`), generates the indexes,
checks vendored files, and validates metadata, links, composition, and revisions.
[`rules/`](rules/) defines the repository's standing constraints. These are
repo-only tools and rules, not an installed runtime.

Start with the [CI gate map](docs/architecture.md#what-ci-runs).

### Small library of roles, patterns, prompts, and recipes

For people assembling their own agent workflows: [`agents/`](agents/) holds a
role contract, [`orchestration/`](orchestration/) a verification-gate pattern,
[`prompts/`](prompts/) task templates, and [`workflows/`](workflows/) a finite
recipe. This is a small reference library for manual reuse, not a package.

Start with the [library guide](docs/library.md).

### External references (`awesome-skills`)

For people studying upstream agent, skill, and harness projects, the curated
reference directory (`catalog.yaml` + on-demand `scripts/sync.py` clone/pin sync,
no git submodules) lives in the companion repository
[`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills), keeping
`wxxb789/hoa` lean and submodule-free.

### Reflections, goals, and plans

For readers tracing how hoa evolved: [`reflections/`](reflections/) holds
comparisons, decisions, and retrospectives; [`docs/goals/`](docs/goals/README.md)
and [`docs/plans/`](docs/plans/) record work contracts and plans. These are
working and historical records, not runtime inputs.

Start with the [notes and project history](docs/contributing.md#notes-and-project-history).

## Supported runtimes

Use the catalog with Claude Code, Codex, OpenCode, Pi, Kimi Code, or another
[`npx skills`-supported runtime](https://github.com/vercel-labs/skills).
Check individual skills for prerequisites and runtime-specific behavior;
Hermes operations require Hermes, and gdd routes have their own CLI requirements.
Skills that run Python scripts require uv and Python 3.13 or newer.

## License and project links

[MIT license](LICENSE) · [Changelog](CHANGELOG.md) ·
[Development paradigm](docs/development-paradigm.md) · [Architecture](docs/architecture.md) · [Contributing and skill requests](docs/contributing.md)
