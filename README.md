# hoa — Agent Skills & Goal-Driven Delivery

> **English** · [简体中文](README.zh-CN.md) · [`llms.txt`](llms.txt) · [Skill Catalog](index.md)

[![hoa CI status](https://github.com/wxxb789/hoa/actions/workflows/ci.yml/badge.svg)](https://github.com/wxxb789/hoa/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Portable, empirically tested skills for AI coding agents — spanning daily interactive engineering and full-auto goal-driven delivery, with C++ zero-overhead opt-in packaging.**

## Why HOA? Two Engineering Modes + Zero-Overhead Guarantee

1. **Semi-Auto (Daily Interactive Engineering).** Composable, harness-agnostic skills for the hard parts of real software engineering: hermetic verification probes (`verification-probes`), fail-closed gate design (`mechanical-gate-design`), LLM & browser latency attribution (`inference-speed-attribution`, `web-performance-attribution`), pre-commit/post-incident secret-leak audits (`secret-leak-audit`), spec convergence (`spec-convergence`), and reverse-alignment checkpoints (`reverse-alignment-loop`) — paired with curated external packs (`ce-*`, `mattpocock/skills`, `backnotprop/pstack`) installed in one command via `hoa deps install`.
2. **Full-Auto GDD (Goal-Driven Delivery — Two-Rhythm Autonomous Execution).** Unlike human-in-the-loop chat loops, once you write `Goals` ([`define-goal`](skills/productivity/define-goal/SKILL.md)) and a Core Design doc, [`gdd`](docs/gdd.md) drives staged autonomous runs through fresh authoring, operator-run gates, and head-pinned scripted PR merges — paired with periodic human-steered [`gdd-consolidate`](skills/engineering/gdd-consolidate/SKILL.md) sweeps every 1–2 days for architectural deepening and anti-rot cleanup. Goal sizing adapts to model capability (`Sizing: cohesive` for frontier models vs `Sizing: sliced` for fast worker pools).
3. **C++ Zero-Overhead Guarantee.** You pay **zero** prompt tokens, runtime latency, or schema noise for anything you do not enable:
   - Install the full general catalog (`hoa`) or a single category pack (`hoa-engineering`, `hoa-productivity`, `hoa-research-writing`, `hoa-skill-authoring`) so unused packs cost **0 listing bytes**.
   - Zero unconditional context-file injection (no root `GEMINI.md` / `contextFileName`).
   - Orchestrators ([Orca](skills/engineering/gdd/scripts/adapters/orca-run.py), [Paseo](skills/engineering/gdd/scripts/adapters/paseo-run.py)), decision rubrics (`hoa decide`), and [`dsv41f-enhance`](extensions/dsv41f-enhance/README.md) (strictly scoped to **DeepSeek V4.1 Flash** — 0 tokens / 0 overhead on Claude, Gemini, GPT, or other models) are strictly opt-in.

See the [Development Paradigm](docs/development-paradigm.md) for the full Semi-Auto vs Full-Auto decision boundary.

## 30-Second Install

Pick your harness below. General skills live in source under `skills/<category>/<name>/` (4 categories); installed packages land flat at `<skills-root>/<name>/`.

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
# All general skills (skips hermes-skills/ automatically)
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

## Measured Evidence & Verification Discipline

Every major claim in HOA is backed by a checked-in eval, mutation harness, or CI gate — including honest reporting of trade-offs and `no-difference` controls:

| Surface | Measured Result | Source |
|---|---|---|
| **Held-out skill routing** | **98.0% LLM top-1 / 100.0% top-3 / 100% `none` precision & recall** on the 200-query frozen holdout (up from 95.75% / 98.75%); English BM25 top-1 63.51% (from 52.03%) | [`2026-11-20-description-distinctiveness.md`](evals/results/2026-11-20-description-distinctiveness.md) |
| **Live trigger baseline** | **60 / 60** passing cases verified offline on every CI run | [`evals/baseline.json`](evals/baseline.json) · [`evals/README.md`](evals/README.md) |
| **GDD merge-gate mutation harness** | **48 / 48** planted fail-open mutants killed (**0 survived**) across a **271-cell** verdict matrix in CI (`gdd-verdict-matrix` + `gdd-mutate-verdict-matrix`) | [`test_verdict_matrix.py`](skills/engineering/gdd/scripts/tests/test_verdict_matrix.py) · [`mutate_verdict_matrix.py`](skills/engineering/gdd/scripts/tests/mutate_verdict_matrix.py) |
| **GDD real-goal orchestration study** | Caught & fixed **3 defects (2 real bugs)** inside the workflow vs 0 in single-shot native run on the same frozen commit, at ~10x wall time/tokens (case study, `n=1`) | [`2026-11-20-b8-orchestration.md`](evals/results/2026-11-20-b8-orchestration.md) |
| **Skill necessity & controls** | Three-arm (`none` / `terse` / `skill`) runner with explicit `no-difference` reporting | [`evals/results/RESULTS.md`](evals/results/RESULTS.md) |
| **`dsv41f-enhance` cross-language parity** | Deterministic pre-tool shell lexer & guards (`L27`/`L28`/`L34`) verified across Node, Bun, TypeScript, and Python exclusively for **DeepSeek V4.1 Flash** sessions | [`extensions/dsv41f-enhance/README.md`](extensions/dsv41f-enhance/README.md) |
| **Single-command repo gate** | `uv run --locked python .harness/check.py` enforces contract graph, frontmatter & Turn-1 byte budgets, doc/skill hygiene, privacy scan, wheel exclusion, and manifest/index drift | [`.harness/README.md`](.harness/README.md) · [CI gate map](docs/architecture.md#what-ci-runs) |

## Curated Skill Packs Overview

Browse the full generated catalog and sibling install commands in [`index.md`](index.md) (or machine-readable [`llms.txt`](llms.txt)):

- **`hoa-engineering` (`skills/engineering/`)** — Autonomous delivery (`gdd`, `gdd-consolidate`, plus local CLI routes `gdd-route-*`), fail-closed gates (`mechanical-gate-design`), hermetic probes (`verification-probes`), performance & latency attribution (`inference-speed-attribution`, `web-performance-attribution`, `measurement-campaign-evidence`), security & release hygiene (`secret-leak-audit`, `package-release-verification`, `upstream-tree-carry`, `git-auto-sync-pipelines`), delegation & host ops (`delegated-work-acceptance`, `harness-engineering`, `privileged-host-handoff`, `tmux-agent-control`, `dotnet-repo-workflow`).
- **`hoa-productivity` (`skills/productivity/`)** — Upstream clarity & alignment (`spec-convergence`, `define-goal`, `reverse-alignment-loop`, `contract-bound-deliverables`, `review-revision-candidates`), cross-harness config & operating contracts (`agent-harness-settings-parity`, `agent-operating-contract-evolution`), plus explicit-only decision rubrics and anti-spin controls (`rubric-judge`, `rubric-tune`, `spin-breaker`).
- **`hoa-research-writing` (`skills/research-writing/`)** — Sourced analytical writing & verification (`evidence-backed-analytical-writing`, `evidence-boundary-discipline`, `report-claim-audit`, `llm-corpus-structuring`, `research-stream-consolidation`, `writing`, `ghc-search`).
- **`hoa-skill-authoring` (`skills/skill-authoring/`)** — Full skill lifecycle (`hoa-skill-create`, `hoa-skill-review`, `hoa-skill-port`, `hoa-skill-curate`, `hoa-skill-set-audit`) and explicit-only retrospectives (`hoa-practice-mine`, `hoa-practice-retro`, `hoa-repo-reckoning`).

### Also in This Repository

- **Reference library:** [`agents/`](agents/), [`orchestration/`](orchestration/), [`prompts/`](prompts/), and [`workflows/`](workflows/) — small reusable templates (see [library guide](docs/library.md)).
- **Opt-in runtime extensions:** [`extensions/dsv41f-enhance`](extensions/dsv41f-enhance/README.md) (DeepSeek V4.1 Flash only) and [`paseo-plugins/gdd-observer`](paseo-plugins/gdd-observer/README.md) (read-only Paseo observer).
- **Upstream reference catalog:** Maintained separately in [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills) (zero git submodules here).
- **Hermes operator skills (opt-in):** [`hermes-skills/`](hermes-skills/) lives outside `skills/` and is excluded from all default installs, plugin manifests, and `llms.txt`; Hermes operators install it explicitly via `npx skills add wxxb789/hoa/hermes-skills -g -s '*' -y`.

## License & Project Links

[MIT license](LICENSE) · [Changelog](CHANGELOG.md) · [Skill Catalog](index.md) · [`llms.txt`](llms.txt) · [Development Paradigm](docs/development-paradigm.md) · [GDD Guide](docs/gdd.md) · [Architecture](docs/architecture.md) · [Contributing](docs/contributing.md)
