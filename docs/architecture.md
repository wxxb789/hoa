# Repository architecture

> **English** · [简体中文](architecture.zh-CN.md) · [Repository home](../README.md)

The [generated index](../index.md) is the inventory. This guide describes two
different things: where an artifact belongs and how a skill composes with others.

## Surfaces: Where does it go?

Classify an artifact by its primary consumption interface, not its internals.

| Surface | Put this here | Keep this elsewhere |
|---|---|---|
| [`skills/`](../skills/) | A complete capability invoked by skill or command name, installed with `npx skills` | A prompt or role meant only to be assembled by something else |
| [`paseo-plugins/`](../paseo-plugins/) | Portable source of explicitly installed Paseo plugins | Machine-specific registration or runtime settings |
| [`extensions/`](../extensions/) | Portable, opt-in multi-harness runtime extensions (such as [`dsv41f-enhance`](../extensions/dsv41f-enhance/README.md)) | Machine-specific plugin paths, credentials, or private model IDs |
| [`agents/`](../agents/) | A single-agent role, authority, and I/O contract | Vendor settings or multi-agent scheduling |
| [`orchestration/`](../orchestration/) | Patterns for who runs when, handoff, retry, continuation, termination, or aggregation | A concrete finite recipe |
| [`prompts/`](../prompts/) | One-shot task templates | Standing rules or agent personas |
| [`rules/`](../rules/) | Always-on "must" and "never" constraints | One-off task instructions |
| [`workflows/`](../workflows/) | Finite steps toward an outcome | Retry, continuation, or agent scheduling controllers |
| [`evals/`](../evals/README.md) | Repeatably scored cases, fixtures, and rubrics | Prose analysis of results |
| [`reflections/`](../reflections/) | Observations, decisions, comparisons, and retros | Runtime fixtures, configs, or datasets |
| [`catalog/`](../catalog/external-skills.yaml) | Curated external-skill manifest (`hoa deps` & drift-check source of truth; upstream reference catalog & sync script live in [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills)) | Vendored third-party skill code |
| [`.harness/`](../.harness/README.md) | Unified verification runner, catalog generation, vendoring, validation, and shared tooling | Machine-specific settings and hooks |
| [`docs/goals/`](goals/README.md), [`docs/plans/`](plans/) | Delivery contracts and planning records | Runtime inputs |

A runtime-specific stop hook belongs with runtime settings; a generic
continuation or termination pattern belongs in `orchestration/`. A multi-agent
capability invoked as a skill belongs in `skills/` even when it uses orchestration
internally. Only skills are installed by `npx skills`; Paseo plugins are manual
opt-ins. The other surfaces are for reference or repository maintenance.

## Composition layers

Each skill declares `metadata.kind` in its `SKILL.md`. This role is independent
of visibility:

| Kind | Role | Example |
|---|---|---|
| `entry` | Directly routable from a request, without a controller | `verification-probes`, `hoa-skill-create`, `spec-convergence` |
| `controller` | Routes a chain and produces only `chain-plan` | `gdd` |
| `stage` | A phase invoked by its controller, with declared inputs and outputs | No current example |
| `mechanism` | Invoked by another skill, never a routing target | `rubric-judge` |

Hidden skills are still manually invocable. See the [composition rules](../rules/skill-composition.md)
for visibility, the Codex sidecar, and one-level Read links to flat siblings.

The default-lean HOA base keeps six skills model-visible (`core-design`, `define-goal`, `gdd`,
`hoa-skill-create`, `spec-convergence`, `verification-probes`); every other curated skill is
hidden with `disable-model-invocation: true` and the Codex sidecar. `hoa personal ...`
(`src/hoa_cli/personal/`) builds a user-owned flat-sibling entry skill that reads capabilities
with one-level `../<name>/SKILL.md` links, checks lexical and physical closure, and keeps edits
reversible through `.hoa-skill-manifest.json` snapshots.

## Contract graph

`uv run --locked python .harness/checks/check_contract_graph.py --list` prints the graph
built from `kind`, `consumes`, and `produces`. The
[registry](../.harness/contract_graph_registry.yaml) defines `external:` inputs
such as `request` and `ci-result`, `shared:` outputs with multiple producers
(none currently), and `terminal:` outputs such as `chain-plan` and `spec` that
do not need a consumer. The checker rejects:

| Rule | Rejects |
|---|---|
| R1, R2, R7 | An unknown or missing kind, including contracts declared without a kind |
| R3 | An input without a skill producer or external registration |
| R4, R10 | A mechanism or hidden skill in a trigger case's `must_pick` |
| R5, R8 | A controller whose only output is not `chain-plan`, or whose `SKILL.md` exceeds 120 lines |
| R6 | Multiple producers for an output not registered as shared |
| R9 | An output without a consumer or a terminal registration with a reason; external outputs are exempt |
| R11 | A visible mechanism not named or linked in another skill's `SKILL.md` or references |

## Catalog metadata and labels

Curated skills live at `skills/<category>/<name>/SKILL.md` in one of the five source-only
categories — `gdd`, `engineering`, `productivity`, `research-writing`, and `skill-authoring`.
Installed packages stay flat at `<skills-root>/<name>/`. `npx skills` also
recognizes dot-prefixed layouts such as `skills/.curated/`, `skills/.experimental/`,
and `skills/.system/`. Skill frontmatter holds
`revision`, `kind`, optional `consumes` and `produces`, and the catalog fields:

```yaml
metadata:
  revision: "1"
  kind: entry
  areas: "software-development,work-management"
  targets: "runtime-agnostic"
  summary: "One line for the English catalog"
  summary_zh: "中文目录用一行"
```

- `areas`: `software-development`, `work-management`, `self-management`.
- `targets`: `runtime-agnostic`, `repo-only`, `claude-code`, `codex`,
  `opencode`, `hermes`, `pi`, `kimi-code`. Runtime names indicate the intended
  target for `npx skills --agent`.

Both labels accept comma-separated values; artifact type comes from its
folder. Library artifacts in `agents/`, `orchestration/`, `prompts/`, `rules/`,
and `workflows/` use an `<!-- index: ... -->` comment in `<name>.md` or
`<name>/README.md`. Each catalog name must be unique and each library folder
must have an artifact. Notes come from `summary` and `summary_zh`; a missing
English skill note falls back to the first sentence of its description, and a
missing Chinese note falls back to English.

After editing metadata, run `uv run --locked python .harness/generate_index.py` to
regenerate [both indexes](../index.md), and `uv run --locked python .harness/generate_manifests.py`
to regenerate the multi-harness plugin manifests, root `package.json`, `.opencode/INSTALL.md`,
and [`llms.txt`](../llms.txt). Do not edit them or other
[generated files](../rules/generated-means-generated.md) by hand.

## What CI runs

[CI](../.github/workflows/ci.yml) runs on pushes to `main`, pull requests, and
manual dispatch. A newer push to a PR cancels the earlier run. The main ruleset
requires a PR and five checks (`test`, plus `gdd-runner` and `gdd-observer`
on Linux and Windows; `windows-cli` and `dsv41f-enhance` also run on every PR/push),
blocks force-push and deletion, and allows admin
bypass. The repo uses squash merges, auto-merge, and branch deletion after merge.
Optional `workflow_dispatch` inputs (`run_macos` and `run_windows_stress`) run
macOS `gdd-runner` verification and the ten-pass Windows lifecycle stress suite
on demand and are not required. There is no release job.

Python 3.13 and the Python harness dependencies are locked in root `pyproject.toml` + `uv.lock`.
Before running the local gate, [build the native PEP 723 parser](../.harness/README.md#dependencies)
with the pinned Rust toolchain and Cargo. Install Bun, then run the default gate (matching CI `test`):
`uv run --locked python .harness/check.py` (or select `--group core`, `--group evals`, or `--group dsv41f-enhance`).

| Job | Command / Scope | Protects |
|---|---|---|
| `test` | `uv run --locked python .harness/check.py` (`core`, `evals`, and `dsv41f-enhance`) | All static gates (privacy, frontmatter, contract graph, skill links, PEP 723 imports, external skills, skill & doc hygiene, catalog & vendoring drift, PR revisions), Ruff, LF EOL check, pytest suites, GDD standalone checks, trigger evals, and the Bun extension suite |
| `windows-cli` | `uv run --locked python .harness/check.py --group cli-harness` on Windows | Fast Windows coverage for `hoa_cli` and `.harness/tests` on every PR/push |
| `gdd-runner` | `uv run --locked python .harness/check.py --group gdd-runner` on Linux + Windows | Native cross-platform GDD runner/route contracts (Linux adds private tmux integration test) |
| `gdd-observer` | `pnpm install --frozen-lockfile` + `uv run --locked python .harness/check.py --group gdd-observer` on Linux + Windows | Plugin typecheck and Vitest on Linux + Windows |
| `dsv41f-enhance` | `uv run --locked python .harness/check.py --group dsv41f-enhance` plus Hermes steering pytest on Windows | Bun and Hermes steering tests on Windows (Ubuntu coverage is in `test`) |

New `test_*.py` files in the collected directories need no registration.
A standalone check outside pytest is registered in `.harness/check.py`.

## Routing eval grading and limits

Each [routing case](../evals/trigger-cases.json) has an `id`, a `request`, one
`must_pick` (an artifact name or `none`), and `distractors` that must not be picked.
The [live judge](../evals/judge_trigger_evals.py) uses a fresh context per case:

1. Build the listing from the index generator's `collect()`: show names, types,
   and full frontmatter descriptions for visible skills, English index notes
   for library artifacts, and no hidden skills.
2. Send the listing and request, but not `must_pick` or `distractors`.
3. Pass only if the stripped response exactly matches `must_pick`. Preserve
   other replies as picks; a transport or endpoint error fails that case only.

```sh
uv run --script evals/judge_trigger_evals.py --json \
  --base-url <openai-compatible-base> --model <judge-model> --effort low
```

Settings resolve from CLI flag, `HOA_EVALS_*`, `[evals]` in
`$XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}` (fallback `~/.config/hoa/skills.toml`; operator-only, never `<repo>/.hoa/skills.*`),
`HOA_DECISION_*`, `$XDG_CONFIG_HOME/hoa/decision.{toml,json,yaml,yml}`, then a `--provider` default. Keys are
`provider`, `base_url`, `model`, `api`, `effort`, and optional `api_key`; env
vars are the matching `HOA_EVALS_*` names (`HOA_EVALS_BASE_URL`,
`HOA_EVALS_MODEL`, `HOA_EVALS_API`, `HOA_EVALS_EFFORT`, `HOA_EVALS_API_KEY`).
The endpoint and model are required (exit 2 if missing) unless a provider
shortcut supplies them. `--api` selects `chat-completions` (default), `decisions`,
`gemini-decisions`, or `systemone`; effort defaults to `low` and is sent as
`reasoning_effort` in the OpenAI-compatible `POST /chat/completions`. A
non-loopback endpoint requires an API key from the skill config, the
`HOA_EVALS_API_KEY` variable, or the provider credential variable.

`--record` accepts only a full run; replacing the baseline requires `--force`.
`evals/baseline.json` (when recorded) stores case counts, model, effort, endpoint
host, timestamp, totals, and per-case results. A transport error or a pick
outside the catalog and `none` prevents recording (exit 2); a valid wrong pick
is recorded as a failure. The [offline gate](../evals/run_trigger_evals.py) checks
case IDs, allowed picks, recomputed pass flags, and totals; without a baseline
it can still validate the cases. CI never calls the live judge.

This measures discrimination on curated cases for one judge, prompt, and effort,
not routing quality in the wild or agreement among models. Keep the model,
effort, endpoint, and date with the result. For task outcomes rather than routing,
use the separate [skill necessity runner](../evals/README.md#run-a-necessity-comparison):
forced activation checks the content with load evidence; natural activation checks
whether it helps under normal discovery. Its no-skill and terse arms are controls.
