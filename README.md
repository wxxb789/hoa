# hoa — Agent Skills & Goal-Driven Delivery

> **English** · [简体中文](README.zh-CN.md) · [`llms.txt`](llms.txt) · [Skill Catalog](index.md)

[![hoa CI status](https://github.com/wxxb789/hoa/actions/workflows/ci.yml/badge.svg)](https://github.com/wxxb789/hoa/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Portable, empirically tested skills for AI coding agents — spanning daily interactive engineering and full-auto goal-driven delivery, with C++ zero-overhead opt-in packaging.**

## Why HOA? Two Engineering Modes + Zero-Overhead Guarantee

1. **Semi-Auto (Daily Interactive Engineering).** Composable, harness-agnostic skills for the hard parts of real software engineering: hermetic verification probes (`verification-probes`), fail-closed gate design (`mechanical-gate-design`), LLM & browser latency attribution (`inference-latency`, `web-perf-audit`), pre-commit/post-incident secret-leak audits (`secret-leak-audit`), spec convergence (`spec-convergence`), and reverse-alignment checkpoints (`reverse-align`) — paired with curated external packs (`ce-*`, `mattpocock/skills`, `backnotprop/pstack`) installed in one command via `hoa deps install`.
2. **Full-Auto GDD (Mode-Driven Goal Delivery: `Explore` / `Design` / `Deliver` / `Learn`).** Pair a project starting point, a design doc and first goals for any project ([`north-star`](skills/change-delivery/north-star/SKILL.md)), with verification-first rolling-wave Goals ([`define-goal`](skills/change-delivery/define-goal/SKILL.md), `<= 1 day` max full cycle) with [`gdd`](docs/gdd.md) for staged autonomous runs, operator-run gates, and head-pinned scripted PR merges — triggering [`gdd-consolidate`](skills/repo-engineering/gdd-consolidate/SKILL.md) on measured churn/duplication evidence rather than a fixed calendar.
3. **C++ Zero-Overhead Guarantee.** You pay **zero** prompt tokens, runtime latency, or schema noise for anything you do not enable:
   - **Every skill ships hidden:** all 45 carry `disable-model-invocation: true` plus the Codex sidecar, so a host that honors the flag lists none of them to the model. A skill loads when you [invoke it by name](#invoke-a-skill-by-name), or when a sibling skill reads it with `Read ../<skill>/SKILL.md`.
   - So install them all: the full `hoa` catalog adds no skill listing. The category packs (`hoa-change-delivery`, `hoa-repo-engineering`, `hoa-verification`, `hoa-research-writing`, `hoa-practice-reflection`, `hoa-agent-equipment`) remain for a shorter `/` menu.
   - Zero unconditional context-file injection (no root `GEMINI.md` / `contextFileName`).
   - Orchestrators ([Orca](skills/change-delivery/gdd/scripts/adapters/orca-run.py), [Paseo](skills/change-delivery/gdd/scripts/adapters/paseo-run.py)) and decision rubrics (`hoa decide`) are strictly opt-in.

See the [Development Paradigm](docs/development-paradigm.md) for the full Semi-Auto vs Full-Auto decision boundary.

## 30-Second Install

**Install every skill**, then [invoke the one you want by name](#invoke-a-skill-by-name). Because each ships hidden, the full set adds no skill listing to your context on a host that honors the flag, and every skill that reads a sibling finds it installed. One command covers most agents:

```sh
npx skills add wxxb789/hoa -g -s '*' -y
```

Or pick your harness below for its native plugin or package. General skills live in source under `skills/<category>/<name>/` (6 functional categories); `npx skills` installs them flat at `<skills-root>/<name>/`.

<details open>
<summary><strong>Claude Code</strong> (native plugin marketplace — full catalog or opt-in category packs)</summary>

In Claude Code TUI:

```sh
/plugin marketplace add wxxb789/hoa
/plugin install hoa@hoa
```

Or from the shell CLI:

```sh
claude plugin marketplace add wxxb789/hoa
claude plugin install hoa@hoa
```

Or, for a shorter `/` menu, install only the category packs you want:

```sh
/plugin install hoa-change-delivery@hoa
/plugin install hoa-repo-engineering@hoa
/plugin install hoa-verification@hoa
/plugin install hoa-research-writing@hoa
/plugin install hoa-practice-reflection@hoa
/plugin install hoa-agent-equipment@hoa
```

The packs were reorganized on 2026-12-31, and the old `hoa-gdd`, `hoa-engineering`, `hoa-productivity` and `hoa-skill-authoring` packs were removed. The [changelog](CHANGELOG.md) maps every skill to its new pack and lists the upgrade steps.

</details>

<details>
<summary><strong>Cursor</strong> (native plugin marketplace)</summary>

Add `https://github.com/wxxb789/hoa` via Cursor's Plugin Marketplace (`.cursor-plugin/marketplace.json` + `.cursor-plugin/plugin.json`), then enable **`hoa`**, which holds every skill. With `npx skills`, use `npx skills add wxxb789/hoa -g -a cursor -s '*' -y`, or `-s <name>` for one skill.

</details>

<details>
<summary><strong>OpenAI Codex CLI &amp; App</strong> (native plugin manifest)</summary>

```sh
codex plugin marketplace add wxxb789/hoa
codex plugin add hoa@hoa
```

Or install directly into Codex via `npx skills`:

```sh
npx skills add wxxb789/hoa -g -a codex -s '*' -y
```

</details>

<details>
<summary><strong>Pi / OMP</strong> (native <code>package.json</code> <code>pi.skills</code> manifest)</summary>

```sh
pi install git:github.com/wxxb789/hoa
```

For `omp`:

```sh
npx skills add wxxb789/hoa -g -s '*' -y
```

</details>

<details>
<summary><strong>Gemini CLI</strong> (native <code>gemini skills install</code> — zero unconditional <code>GEMINI.md</code> injection)</summary>

```sh
gemini skills install https://github.com/wxxb789/hoa.git --path skills/change-delivery
gemini skills install https://github.com/wxxb789/hoa.git --path skills/repo-engineering
gemini skills install https://github.com/wxxb789/hoa.git --path skills/verification
gemini skills install https://github.com/wxxb789/hoa.git --path skills/research-writing
gemini skills install https://github.com/wxxb789/hoa.git --path skills/practice-reflection
gemini skills install https://github.com/wxxb789/hoa.git --path skills/agent-equipment
```

Run all six to install every skill, or use one `npx skills` command:

```sh
npx skills add wxxb789/hoa -g -a gemini-cli -s '*' -y
```

</details>

<details>
<summary><strong>OpenCode &amp; Any Agent (<code>npx skills</code>)</strong></summary>

```sh
# All curated skills
npx skills add wxxb789/hoa -g -s '*' -y

# Target OpenCode specifically (see .opencode/INSTALL.md)
npx skills add wxxb789/hoa -g -a opencode -s '*' -y

# One standalone skill
npx skills add wxxb789/hoa -g -s verification-probes
```

`-g` installs globally; omit `-g` for project-local scope. For skills with `../` sibling dependencies, use the generated closure command in [`index.md#install`](index.md#install).

</details>

<details>
<summary><strong>Optional: <code>hoa</code> CLI &amp; Curated External Skill Packs (<code>ce-*</code>, <code>mattpocock/skills</code>, <code>pstack</code>)</strong></summary>

HOA pairs its own skills with curated external packs declared in [`catalog/external-skills.yaml`](catalog/external-skills.yaml) (never vendored):

- **Compound Engineering (`EveryInc/compound-engineering-plugin`)**: `ce-code-review`, `ce-debug`, `ce-optimize`, `ce-pov`, `ce-simplify-code`, `ce-babysit-pr`, `ce-resolve-pr-feedback`
- **Matt Pocock (`mattpocock/skills`)**: `grilling`, `codebase-design`, `domain-modeling`, `improve-codebase-architecture`, `wizard`, `perfect-docs`, `writing-for-agents`
- **Poteto (`backnotprop/pstack`)**: `architect`, `arena`, `tdd`, `interrogate`, `correct`, `sharpen`, `reframe`, `benchmark-checklist`, `blast-radius`, and verification-skill builders

```sh
# Install the hoa CLI (Python 3.14+, uv)
uv tool install git+https://github.com/wxxb789/hoa

# Install all curated external skill dependencies in one command
hoa deps install          # or: uvx --from git+https://github.com/wxxb789/hoa hoa deps install
hoa deps status           # inspect installed vs missing skills
hoa deps install --dry-run  # preview exact `npx skills add` commands
```

Optional decision-model setup (only needed for `hoa decide` / `rubric-judge`): set `HOA_DECISION_PROVIDER=openai|gemini|typesafe` plus the matching API key and run `hoa decide --check`.

</details>

### Invoke a skill by name

No HOA skill is listed to the model, so name the one you want with your host's syntax. In Claude
Code and Codex, writing the name in an ordinary sentence does not load it.

| Host | Type, for `gdd` |
|---|---|
| Claude Code | `/gdd`; a plugin install also answers to `/hoa:gdd` |
| Codex | `$gdd`; from the `hoa` plugin, only `$hoa:gdd` |
| Pi, OMP | `/skill:gdd` |
| OpenCode | `@gdd` |
| DeepSeek Harness | `/gdd` |

Hermes ignores the flag and lists every skill. The [visibility rules](rules/skill-composition.md#visibility)
do not cover Cursor or Gemini CLI, so check what those list.

To have the model pick a skill up on its own, compose your own entry skill that reads it, or turn
it on in one skills root with `hoa personal discover --enable` (both below). Claude Code's
`skillOverrides` cannot: `"on"` leaves a hidden skill unlisted (checked on 2.1.358).

## Personal Skill Base & Hidden-by-Default Discovery

Every curated skill carries `disable-model-invocation: true` plus `agents/openai.yaml`
`policy.allow_implicit_invocation: false`: hosts honoring those settings omit it from model
discovery. It remains explicitly invocable by name and readable through sibling `Read` links.

`hoa personal` creates and evolves a named, user-owned entry skill offline with no historical
data, cloud model, or manual authoring. That entry skill is model-visible and reads hidden
capabilities on demand. In a checkout it can use `skills/`; the CLI wheel bundles six starter
capabilities (`north-star`, `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`,
`verification-probes`), so the same command also works outside a checkout. Use
`--source <skills-root-or-checkout>` for a different catalog; an invalid source is an error.

```sh
skills_root=./personal-skills
hoa personal init --name my-flow --dest "$skills_root" \
  --capability gdd --capability verification-probes \
  --trigger "ship a release" --preference "report status in three bullets"
hoa personal check --dest "$skills_root"
hoa personal route --dest "$skills_root" --prompt "ship a release with a hermetic probe" --host claude
hoa personal update --name my-flow --dest "$skills_root" --add-capability spec-convergence --preview
hoa personal update --name my-flow --dest "$skills_root" --add-capability spec-convergence --apply
hoa personal rollback --name my-flow --dest "$skills_root"
```

User and managed blocks live between `<!-- hoa:block:begin <id> owner=... sha256=... -->` markers
and are tracked in `.hoa-skill-manifest.json`. Updates preserve user-owned text and require
`--adopt` to overwrite edited managed content. Rollback restores tracked files byte-for-byte and
removes unchanged sibling packages installed by the reverted update.

Personal Markdown section targets recognize top-level ATX and Setext headings, including closing
ATX hashes. Headings inside block quotes, lists, and raw HTML are not section targets. Fenced code
is opaque: its text never counts as a heading or triggers the absorbed-heading check. Outside fences,
an absorbed heading blocks edits only if its name is exactly `Must-hold rules` or `Verification gate`
(ignoring case and runs of whitespace). This also applies inside HTML `<pre>` and comments. An
absorbed `## Security` or `## Safety` is ordinary block content, even if the same title would be
protected as a Markdown heading. This avoids blocking edits because of literal examples, but an
accidentally absorbed non-canonical gate no longer blocks edits either. To protect it as a heading,
move it outside the absorbing block and separate it with a blank line. Actual headings retain the
normal gate protections.

Personal writes coordinate through a skills-root lock; editors that do not use that lock are not
serialized. A write failure reports `not-committed` or `needs-manual-recovery`; in the latter case,
keep the reported recovery directory and inspect it before retrying. `committed-with-cleanup-failure`
means the write took effect and only cleanup failed. Successful no-op writes report `unchanged`
in the JSON `status` field. An interrupt during post-commit cleanup exits with code 130 and
reports the committed cleanup failure. This recovery covers errors and interrupts while the CLI
is running, not abrupt process termination or power loss.

Personal commands run with `--json` report `"ok": true` on success or `"ok": false` and an `error`
message on failure, in a single JSON object on stdout. Check findings, preference conflicts,
proposal preview details and write recovery fields remain available when applicable. Exit codes
still distinguish findings, errors and interrupts.

`hoa personal check --json` reports each skill's `provenance`: `personal-manifest`, `catalog`,
`legacy-metadata`, or `unknown`. A curated name alone does not establish provenance. Mutation
targets and capabilities declared in Personal manifests must still pass HOA metadata checks.
Other packages reachable from them must pass dependency checks without being treated as HOA-owned.
Personal write commands and their previews report the same resolved path when `--dest` is a link.

From a checkout, `hoa personal discover --source skills --dest "$skills_root" --enable ghc-search`
turns one skill on in that root: it copies the skill there, or rewrites an identical copy already
there, without the hidden flag. It refuses a linked entry and a copy that differs from the source,
so point `--dest` at the folder that holds the real files, and run it again when an update puts
the flag back. The seven strictly explicit-only workflows cannot be enabled.

Given a `hoa.proposal.v1` record in `proposal.json`, preview and validate before adopting it:

```sh
hoa personal propose --file proposal.json --dest "$skills_root" --name my-flow
hoa personal validate --file proposal.json --dest "$skills_root" --name my-flow
hoa personal apply --file proposal.json --dest "$skills_root" --name my-flow --apply
```

These commands also accept JSONL; use `--proposal-id` to select a record from a multi-record file.
Validation without `--dest` only checks the schema. With `--dest`, positives and hard negatives
use the same lexical matcher as `route`, not text in `Preferences`. Adoption cannot change the
parent's **Must-hold rules** and requires `--adopt` to replace an edited ownership block.
Proposed Markdown cannot include indented code blocks, including code nested inside a list.
Details and gate evidence are in
[`evals/results/2026-12-21-personal-skill-base.md`](evals/results/2026-12-21-personal-skill-base.md).

## Measured Evidence & Verification Discipline

Every major claim in HOA is backed by a checked-in eval, mutation harness, or CI gate — including honest reporting of trade-offs and `no-difference` controls:

| Surface | Measured Result | Source |
|---|---|---|
| **Held-out skill routing** | **98.0% LLM top-1 / 100.0% top-3 / 100% `none` precision & recall** on the 200-query frozen holdout (up from 95.75% / 98.75%); English BM25 top-1 63.51% (from 52.03%); measured over a listing of 37 model-visible skills, before every skill shipped hidden | [`2026-11-20-description-distinctiveness.md`](evals/results/2026-11-20-description-distinctiveness.md) |
| **Trigger-eval offline gate** | **11** curated routing cases validated offline (5 external skills, 6 `none`; HOA skills ship hidden, so they appear only as distractors); live judge baseline recorded on demand via `--record` | [`evals/trigger-cases.json`](evals/trigger-cases.json) · [`evals/README.md`](evals/README.md) |
| **GDD merge-gate mutation harness** | **48 / 48** planted fail-open mutants killed (**0 survived**) across a **271-cell** verdict matrix in CI (`gdd-verdict-matrix` + `gdd-mutate-verdict-matrix`) | [`test_verdict_matrix.py`](skills/change-delivery/gdd-pr-land/scripts/tests/test_verdict_matrix.py) · [`mutate_verdict_matrix.py`](skills/change-delivery/gdd-pr-land/scripts/tests/mutate_verdict_matrix.py) |
| **GDD real-goal orchestration study** | Caught & fixed **3 defects (2 real bugs)** inside the workflow vs 0 in single-shot native run on the same frozen commit, at ~10x wall time/tokens (case study, `n=1`) | [`2026-11-20-b8-orchestration.md`](evals/results/2026-11-20-b8-orchestration.md) |
| **Skill necessity & controls** | Three-arm (`none` / `terse` / `skill`) runner with explicit `no-difference` reporting | [`evals/results/RESULTS.md`](evals/results/RESULTS.md) |
| **Single-command repo gate** | `uv run --locked python .harness/check.py` enforces contract graph, frontmatter & Turn-1 byte budgets, doc/skill hygiene, privacy scan, wheel exclusion, and manifest/index drift | [`.harness/README.md`](.harness/README.md) · [CI gate map](docs/architecture.md#what-ci-runs) |

## Curated Skill Packs Overview

Browse the full generated catalog and sibling install commands in [`index.md`](index.md).
[`llms.txt`](llms.txt) lists core guides and links the catalog; it names no skill itself, because
none is model-visible.

- **`hoa-change-delivery` (`skills/change-delivery/`)** — Decide, hand off, steer and ship a change: design docs, specs, goal files, staged CLI runs, tmux agent panes, operator-run hosts, alignment checks, spin breaks, candidate revision, releases (`north-star`, `define-goal`, `spec-convergence`, `gdd`, `gdd-pr-land`, `reverse-align`, `spin-breaker`, `revise-candidate`, `tmux-agent-control`, `privileged-host-handoff`, `release-verify`).
- **`hoa-repo-engineering` (`skills/repo-engineering/`)** — Build or restructure code and repo machinery correctly: .NET builds and NuGet locks, static-site image pipelines, vendored upstream trees, check harnesses, scheduled Git sync, consolidation sweeps (`dotnet-repo-workflow`, `site-media`, `upstream-tree-carry`, `harness-engineering`, `git-auto-sync`, `gdd-consolidate`).
- **`hoa-verification` (`skills/verification/`)** — Verdicts and diagnoses on what already exists: hermetic probes, fail-closed gates, handoff and report audits, benchmarks, LLM and web latency, secret leaks, SSH forensics, rubric scoring and tuning (`verification-probes`, `accept-handoff`, `mechanical-gate-design`, `bench-evidence`, `inference-latency`, `web-perf-audit`, `report-claim-audit`, `secret-leak-audit`, `ssh-access-forensics`, `rubric-judge`, `rubric-tune`).
- **`hoa-research-writing` (`skills/research-writing/`)** — Find sources and write from them: web and X search, OCR corpus extraction, research-run merging, sourced analysis, claim boundaries, exact-count drafts and publishable prose (`ghc-search`, `llm-corpus-structuring`, `merge-research`, `sourced-analysis`, `claim-boundary`, `writing`, `exact-deliverable`).
- **`hoa-practice-reflection` (`skills/practice-reflection/`)** — Look back over completed work, never the current session: mine session history and memory for guardrails, retro practice across repos, reckon with one repository's practices. Reports only (`hoa-mine`, `hoa-retro`, `hoa-reckon`).
- **`hoa-agent-equipment` (`skills/agent-equipment/`)** — Skills and what agents run on: create, review, port, curate and audit skills; rewrite standing instructions, persona and permissions; keep model and approval settings equal across coding CLIs (`hoa-skill-create`, `hoa-skill-review`, `hoa-skill-audit`, `hoa-skill-curate`, `hoa-skill-port`, `agent-contract`, `harness-parity`).

### Also in This Repository

- **Reference library:** [`agents/`](agents/), [`orchestration/`](orchestration/), [`prompts/`](prompts/), and [`workflows/`](workflows/) — small reusable templates (see [library guide](docs/library.md)).
- **Opt-in Paseo observer:** [`paseo-plugins/gdd-observer`](paseo-plugins/gdd-observer/README.md) (read-only).
- **Upstream reference catalog:** Maintained separately in [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills) (zero git submodules here).

## License & Project Links

[MIT license](LICENSE) · [Changelog](CHANGELOG.md) · [Skill Catalog](index.md) · [`llms.txt`](llms.txt) · [Development Paradigm](docs/development-paradigm.md) · [GDD Guide](docs/gdd.md) · [Architecture](docs/architecture.md) · [Contributing](docs/contributing.md)
