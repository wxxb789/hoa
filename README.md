# hoa — Agent Skills & Goal-Driven Delivery

> **English** · [简体中文](README.zh-CN.md) · [`llms.txt`](llms.txt) · [Skill Catalog](index.md)

[![hoa CI status](https://github.com/wxxb789/hoa/actions/workflows/ci.yml/badge.svg)](https://github.com/wxxb789/hoa/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Portable, empirically tested skills for AI coding agents — spanning daily interactive engineering and full-auto goal-driven delivery, with C++ zero-overhead opt-in packaging.**

## Why HOA? Two Engineering Modes + Zero-Overhead Guarantee

1. **Semi-Auto (Daily Interactive Engineering).** Composable, harness-agnostic skills for the hard parts of real software engineering: hermetic verification probes (`verification-probes`), fail-closed gate design (`mechanical-gate-design`), LLM & browser latency attribution (`inference-latency`, `web-perf-audit`), pre-commit/post-incident secret-leak audits (`secret-leak-audit`), spec convergence (`spec-convergence`), and reverse-alignment checkpoints (`reverse-align`) — paired with curated external packs (`ce-*`, `mattpocock/skills`, `backnotprop/pstack`) installed in one command via `hoa deps install`.
2. **Full-Auto GDD (Mode-Driven Goal Delivery: `Explore` / `Design` / `Deliver` / `Learn`).** Pair active product/engineering design ([`core-design`](skills/gdd/core-design/SKILL.md)) and verification-first rolling-wave Goals ([`define-goal`](skills/gdd/define-goal/SKILL.md), `<= 1 day` max full cycle) with [`gdd`](docs/gdd.md) for staged autonomous runs, operator-run gates, and head-pinned scripted PR merges — triggering [`gdd-consolidate`](skills/gdd/gdd-consolidate/SKILL.md) on measured churn/duplication evidence rather than a fixed calendar.
3. **C++ Zero-Overhead Guarantee.** You pay **zero** prompt tokens, runtime latency, or schema noise for anything you do not enable:
   - **Default-lean base:** only six entry skills (`core-design`, `define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`, `verification-probes`) are model-visible out of 44; the other 38 HOA skills are hidden (`disable-model-invocation: true` + Codex sidecar) yet remain explicitly invocable by name and readable on demand via `Read ../<skill>/SKILL.md`.
   - Install the full general catalog (`hoa`) or a single category pack (`hoa-gdd`, `hoa-engineering`, `hoa-productivity`, `hoa-research-writing`, `hoa-skill-authoring`) so unused packs cost **0 listing bytes**.
   - Zero unconditional context-file injection (no root `GEMINI.md` / `contextFileName`).
   - Orchestrators ([Orca](skills/gdd/gdd/scripts/adapters/orca-run.py), [Paseo](skills/gdd/gdd/scripts/adapters/paseo-run.py)), decision rubrics (`hoa decide`), and [`dsv41f-enhance`](extensions/dsv41f-enhance/README.md) (strictly scoped to **DeepSeek V4.1 Flash** — 0 tokens / 0 overhead on Claude, Gemini, GPT, or other models) are strictly opt-in.

See the [Development Paradigm](docs/development-paradigm.md) for the full Semi-Auto vs Full-Auto decision boundary.

## 30-Second Install

Pick your harness below. General skills live in source under `skills/<category>/<name>/` (5 categories); installed packages land flat at `<skills-root>/<name>/`.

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

Or install only the category packs you want (zero listing bytes for unused packs):

```sh
/plugin install hoa-gdd@hoa
/plugin install hoa-engineering@hoa
/plugin install hoa-productivity@hoa
/plugin install hoa-research-writing@hoa
/plugin install hoa-skill-authoring@hoa
```

</details>

<details>
<summary><strong>Cursor</strong> (native plugin marketplace)</summary>

Add `https://github.com/wxxb789/hoa` via Cursor's Plugin Marketplace (`.cursor-plugin/marketplace.json` + `.cursor-plugin/plugin.json`), then enable **`hoa`**. For selective per-skill installs in Cursor, use `npx skills add wxxb789/hoa -g -a cursor -s <name>`.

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

For `omp` or selective installs by skill name:

```sh
npx skills add wxxb789/hoa -g -s '*' -y
```

</details>

<details>
<summary><strong>Gemini CLI</strong> (native <code>gemini skills install</code> — zero unconditional <code>GEMINI.md</code> injection)</summary>

```sh
gemini skills install https://github.com/wxxb789/hoa.git --path skills/gdd
gemini skills install https://github.com/wxxb789/hoa.git --path skills/engineering
gemini skills install https://github.com/wxxb789/hoa.git --path skills/productivity
gemini skills install https://github.com/wxxb789/hoa.git --path skills/research-writing
gemini skills install https://github.com/wxxb789/hoa.git --path skills/skill-authoring
```

Install only the category packs you need, or install all general skills in one command via `npx skills`:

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
# Install the hoa CLI (Python 3.13+, uv)
uv tool install git+https://github.com/wxxb789/hoa

# Install all curated external skill dependencies in one command
hoa deps install          # or: uvx --from git+https://github.com/wxxb789/hoa hoa deps install
hoa deps status           # inspect installed vs missing skills
hoa deps install --dry-run  # preview exact `npx skills add` commands
```

Optional decision-model setup (only needed for `hoa decide` / `rubric-judge` / `hoa-practice-*`): set `HOA_DECISION_PROVIDER=openai|gemini|typesafe` plus the matching API key and run `hoa decide --check`.

</details>

## Personal Skill Base & Default-Lean Discovery

The default model-visible HOA base is six entry skills: `core-design`, `define-goal`, `gdd`,
`hoa-skill-create`, `spec-convergence`, and `verification-probes` (6 visible skills out of 44).
All other 38 HOA skills carry
`disable-model-invocation: true` plus `agents/openai.yaml`
`policy.allow_implicit_invocation: false`: hosts honoring those settings omit them from model
discovery. They remain explicitly invocable by name and readable through sibling `Read` links.

`hoa personal` creates and evolves a named, user-owned entry skill offline with no historical
data, cloud model, or manual authoring. In a checkout it can use `skills/`; the CLI wheel bundles
the six default capabilities, so the same command also works outside a checkout. Use
`--source <skills-root-or-checkout>` for a different catalog; an invalid source is an error.

```sh
skills_root=./personal-skills
hoa personal init --name my-flow --dest "$skills_root" \
  --capability gdd --capability verification-probes \
  --trigger "ship a verified change" --preference "report status in three bullets"
hoa personal check --dest "$skills_root"
hoa personal route --dest "$skills_root" --prompt "ship a verified change with a hermetic probe" --host claude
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
opts in to that skill's discovery on an isolated copy. The seven strictly explicit-only workflows
cannot be enabled.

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
| **Held-out skill routing** | **98.0% LLM top-1 / 100.0% top-3 / 100% `none` precision & recall** on the 200-query frozen holdout (up from 95.75% / 98.75%); English BM25 top-1 63.51% (from 52.03%) | [`2026-11-20-description-distinctiveness.md`](evals/results/2026-11-20-description-distinctiveness.md) |
| **Trigger-eval offline gate** | **25** curated routing cases validated offline (6 default-visible base skills, 5 visible external skills, 6 `none`; hidden HOA skills as distractors only); live judge baseline recorded on demand via `--record` | [`evals/trigger-cases.json`](evals/trigger-cases.json) · [`evals/README.md`](evals/README.md) |
| **GDD merge-gate mutation harness** | **48 / 48** planted fail-open mutants killed (**0 survived**) across a **271-cell** verdict matrix in CI (`gdd-verdict-matrix` + `gdd-mutate-verdict-matrix`) | [`test_verdict_matrix.py`](skills/gdd/gdd/scripts/tests/test_verdict_matrix.py) · [`mutate_verdict_matrix.py`](skills/gdd/gdd/scripts/tests/mutate_verdict_matrix.py) |
| **GDD real-goal orchestration study** | Caught & fixed **3 defects (2 real bugs)** inside the workflow vs 0 in single-shot native run on the same frozen commit, at ~10x wall time/tokens (case study, `n=1`) | [`2026-11-20-b8-orchestration.md`](evals/results/2026-11-20-b8-orchestration.md) |
| **Skill necessity & controls** | Three-arm (`none` / `terse` / `skill`) runner with explicit `no-difference` reporting | [`evals/results/RESULTS.md`](evals/results/RESULTS.md) |
| **`dsv41f-enhance` cross-language parity** | Deterministic pre-tool shell lexer & guards (`L27`/`L28`/`L34`) verified across Node, Bun, TypeScript, and Python exclusively for **DeepSeek V4.1 Flash** sessions | [`extensions/dsv41f-enhance/README.md`](extensions/dsv41f-enhance/README.md) |
| **Single-command repo gate** | `uv run --locked python .harness/check.py` enforces contract graph, frontmatter & Turn-1 byte budgets, doc/skill hygiene, privacy scan, wheel exclusion, and manifest/index drift | [`.harness/README.md`](.harness/README.md) · [CI gate map](docs/architecture.md#what-ci-runs) |

## Curated Skill Packs Overview

Browse the full generated catalog and sibling install commands in [`index.md`](index.md).
[`llms.txt`](llms.txt) lists core guides and the six default-visible skills, not the full catalog.

- **`hoa-gdd` (`skills/gdd/`)** — Active Core Design and Goal-Driven Delivery (`core-design`, `define-goal`, `gdd` with all 8 CLI routes built in, `gdd-consolidate`).
- **`hoa-engineering` (`skills/engineering/`)** — Fail-closed gates (`mechanical-gate-design`), hermetic probes (`verification-probes`), latency & benchmark attribution (`inference-latency`, `web-perf-audit`, `bench-evidence`), security & release hygiene (`secret-leak-audit`, `ssh-access-forensics`, `release-verify`, `upstream-tree-carry`, `git-auto-sync`, `site-media`), handoff & host ops (`accept-handoff`, `harness-engineering`, `privileged-host-handoff`, `tmux-agent-control`, `dotnet-repo-workflow`).
- **`hoa-productivity` (`skills/productivity/`)** — Upstream clarity & alignment (`spec-convergence`, `reverse-align`, `exact-deliverable`, `revise-candidate`), cross-harness config & operating contracts (`harness-parity`, `agent-contract`), plus explicit-only decision rubrics and anti-spin controls (`rubric-judge`, `rubric-tune`, `spin-breaker`).
- **`hoa-research-writing` (`skills/research-writing/`)** — Sourced analytical writing & verification (`sourced-analysis`, `claim-boundary`, `report-claim-audit`, `llm-corpus-structuring`, `merge-research`, `writing`, `ghc-search`).
- **`hoa-skill-authoring` (`skills/skill-authoring/`)** — Full skill lifecycle (`hoa-skill-create`, `hoa-skill-review`, `hoa-skill-port`, `hoa-skill-curate`, `hoa-skill-audit`) and explicit-only retrospectives (`hoa-mine`, `hoa-retro`, `hoa-reckon`).

### Also in This Repository

- **Reference library:** [`agents/`](agents/), [`orchestration/`](orchestration/), [`prompts/`](prompts/), and [`workflows/`](workflows/) — small reusable templates (see [library guide](docs/library.md)).
- **Opt-in runtime extensions:** [`extensions/dsv41f-enhance`](extensions/dsv41f-enhance/README.md) (DeepSeek V4.1 Flash only) and [`paseo-plugins/gdd-observer`](paseo-plugins/gdd-observer/README.md) (read-only Paseo observer).
- **Upstream reference catalog:** Maintained separately in [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills) (zero git submodules here).

## License & Project Links

[MIT license](LICENSE) · [Changelog](CHANGELOG.md) · [Skill Catalog](index.md) · [`llms.txt`](llms.txt) · [Development Paradigm](docs/development-paradigm.md) · [GDD Guide](docs/gdd.md) · [Architecture](docs/architecture.md) · [Contributing](docs/contributing.md)
