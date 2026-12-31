# HOA Development Paradigm & Workspace Path Contract

> **English** · [简体中文](development-paradigm.zh-CN.md) · [Repository home](../README.md)

This document defines HOA's unified, runtime-agnostic AI-driven development paradigm and the
configurable workspace path contract that keeps every git working tree clean.

## 1. Two Development Paradigms

Every piece of engineering work falls into one of two operating modes. Pick the lightest mode that
matches the risk and duration of the increment.

### 1.1 Semi-Auto Mode (default, ~80% of daily work)

Human-in-the-loop, code/prototype/empirical-driven engineering built from HOA's curated external
skill set ([`catalog/external-skills.yaml`](../catalog/external-skills.yaml)) plus HOA's workspace
and hygiene guards.

Typical lifecycle (use only the stages the problem actually needs):

1. **Frame & sharpen**: `reframe` / `sharpen` / `grilling` (or HOA `spec-convergence`) to cut
   ambiguous requirements down to falsifiable acceptance criteria.
2. **Design & explore**: `architect` / `arena` (competing designs) + `domain-modeling` /
   `codebase-design` / `improve-codebase-architecture`.
3. **Implement & verify**: `tdd`, `ce-debug`, `figure-it-out`, `blast-radius`, `statechart`, and
   `benchmark-checklist` / `ce-optimize`.
4. **Simplify & interrogate**: `ce-simplify-code` + `interrogate` (blocking review findings require
   a concrete reproduction or `file:line` evidence — never speculative nitpicks).
5. **Single-entry project gate**: run the repository's own verification entry point (typecheck,
   lint, tests, hygiene check) on the final tree.
6. **PR & feedback loop**: `ce-babysit-pr` / `ce-resolve-pr-feedback` until CI is green and every
   valid comment is resolved.
7. **Encode lessons & keep docs live**:
   - `correct`: turn repeat mistakes into architecture, types, lints, or tests — and delete prose
     that the code now enforces.
   - `no-prose`: audit agent-facing prose and ablate rules that do not change behavior.
   - `technical-writing` + `perfect-docs` + `why` / `how`: keep user-facing and architecture docs
     checked against real code and exports.

### 1.2 Full-Auto Mode — GDD (~20% of work)

For high-risk, multi-hour, or unattended milestone delivery where the operator delegates end to end
under a written contract. See [GDD delivery and transport guide](gdd.md) and
[`skills/change-delivery/gdd/SKILL.md`](../skills/change-delivery/gdd/SKILL.md).

Pipeline: `define-goal` → `gdd` fixed stage machine:

```
contract → implement → verify → [simplify → apply] → review → fix → gates → PR → babysit → merge → reset
```

Key invariants:

- **Stage ledger & scope sealing**: every stage records its base SHA, head SHA, and changed-file
  purposes; `gdd.py commit` seals the index and verifies the exact shipping SHA.
- **Independent verification & repro-gated review**: every blocking finding requires concrete
  reproduction or `file:line` evidence; exit 0 is not proof.
- **Exact-subject merge gate**: `pr-merge-check.py` requires `--verified-head` to match the exact
  commit SHA that passed both CI gates and machine review.
- **Workspace hygiene guard**: `gdd.py commit` rejects forbidden repo-internal scratch/temp/worktree
  directories introduced into the working tree and prints the resolved legal path.
- **Evidence-Driven Modes (`Explore`, `Design`, `Deliver`, `Learn`)**: replace fixed calendar
  cadences with transitions driven by uncertainty and signals — `north-star` for a project's
  starting point, problem challenging and low-cost prototypes/spikes (`Explore`/`Design`), `define-goal` for
  verification-first rolling-wave decomposition (`Design`), `gdd` for strict exact-head delivery
  (`Deliver`), and evidence-triggered `gdd-consolidate` / `reverse-align` / `Reflect` (`Learn`)
  only when shared churn, recurring defect families, LOC growth, or disproved assumptions warrant.
  Signals never authorize action on their own (quietly retain ordinary ideas, surface material
  evidence at natural checkpoints, pause only affected work immediately when a premise breaks).
- **Full-Auto Entry Gate & Verification-First 1-Day Max Cycle**: Full-Auto GDD requires written
  `Goals` (`define-goal`) + `Core Design` (`docs/core-design.md` or repo convention) and
  machine-checkable positive + must-fail gates — never use GDD for quick fixes or subjective tweaks
  (those stay direct/Semi-Auto). Each `ready` Goal is the smallest meaningful, independently
  verifiable, safe-to-merge advance fitting inside a **1-day (24h) maximum full cycle** (normally
  2–4h; unusual 8–24h justified; predicted >24h refused as ready; active elapsed vs external wait
  separated). Optional `Sizing:` / `--tier` presets bind operator-configured run plans with zero
  hardcoded model IDs in tracked contracts.

## 2. Orchestrators Are Strictly Opt-In (Layer 3)

| Layer | Responsibility | Required? |
|---|---|---|
| Layer 1 — Core workflow | Git, local CLI, tests/lints, Semi-Auto skills, or GDD scripts | **Yes** |
| Layer 2 — Coding runtime | Any modern coding agent (Claude Code, Codex, OMP, Pi, OpenCode, Cursor, etc.) | **Yes (any one)** |
| Layer 3 — Orchestrators | Orca, Paseo, Herdr (dispatch, notifications, warm worktree slots, observers) | **Strictly opt-in** |

Both Semi-Auto and Full-Auto modes work out of the box with plain `git` and a local CLI. Layer-3
orchestrators are convenience adapters, never prerequisites.

## 3. Non-Tracked Path Taxonomy (4-Way Contract)

Never drop throwaway scripts, scratch dumps, generated HTML bundles, or worktrees inside a git
working tree. Every non-tracked path belongs to exactly one of four categories:

| Category | Lifetime | Audience | Examples | Default Location |
|---|---|---|---|---|
| **`temp`** | Current command / process only; destroyed on exit | Process itself (never read by humans or next turn) | `mktemp -d`, `t.TempDir()`, one-off repro scripts | OS temp dir (`{os_temp}/hoa/{repo}`) |
| **`scratch`** | Task / PR lifetime; destroyed when task/PR closes | Humans, subsequent turns, subagents | Drafts, diffs, investigation packets, generated HTML/screenshot bundles (`artifacts`) | `${XDG_CACHE_HOME:-~/.cache}/hoa/scratch/{repo}/{slug}` (Windows: `%LOCALAPPDATA%/cache/hoa/scratch/{repo}/{slug}`) |
| **`worktree`** | Branch / task checkout lifetime | Git isolated worktrees | Feature / review / GDD worktrees | `{repo_parent}/.wt/{repo}/{slug}` |
| **`state`** | Durable across tasks | Controllers and ledgers | GDD ledger, task metadata, launcher run records | `${XDG_STATE_HOME:-~/.local/state}/hoa/gdd` |

### Forbidden inside any git working tree

The following directories are forbidden inside a git repository working tree (even if git-ignored)
unless explicitly allowlisted for a justified fixture:

- `.tmp`, `tmp`, `temp`
- `.scratch`, `scratch`
- `.context`
- `.tmp-artifacts`
- `.claude/worktrees`

In addition, ad-hoc sibling directories at `{repo_parent}` matching `wt-*`, `scratch-*`, or
`tmp-*` clutter the workspace root and are flagged by `--check-parent`; use
`{repo_parent}/.wt/{repo}/{slug}` instead.

### Configuration & Resolution Order

Every path is 100% configurable with zero hardcoded personal paths. Resolution order follows HOA's
standard [`.harness/shared/skill_config.py`](../.harness/shared/skill_config.py) chain:

```
CLI flag  →  environment variable  →  $XDG_CONFIG_HOME/hoa/workspace.{toml,json,yaml,yml} (fallback ~/.config/hoa/workspace.toml)  →  portable OS/XDG default
```

Supported keys (also resolvable via `uv run --locked python .harness/shared/workspace_paths.py`):

| Key | Env Var | Template Variables | Default |
|---|---|---|---|
| `temp_root` | `HOA_TEMP_ROOT` | `{repo}`, `{slug}`, `{repo_parent}`, `{os_temp}`, `{xdg_cache}`, `{xdg_state}` | `{os_temp}/hoa/{repo}` |
| `scratch_root` | `HOA_SCRATCH_ROOT` | same | `{xdg_cache}/hoa/scratch/{repo}/{slug}` |
| `artifacts_dir` | `HOA_ARTIFACTS_DIR` | same (plus `{scratch}`) | `{scratch}/artifacts` |
| `worktree_root` | `HOA_WORKTREE_ROOT` | same | `{repo_parent}/.wt/{repo}/{slug}` |
| `state_root` | `HOA_STATE_ROOT` | same | `{xdg_state}/hoa/gdd` |
| `repo_internal_forbidden` | `HOA_REPO_INTERNAL_FORBIDDEN` | comma-separated relative paths | `.tmp,tmp,temp,.scratch,scratch,.context,.tmp-artifacts,.claude/worktrees` |

Example `~/.config/hoa/workspace.toml` (also `.json`, `.yaml`, `.yml`; keep only one format per directory):

```toml
scratch_root = "{xdg_cache}/hoa/scratch/{repo}/{slug}"
worktree_root = "{repo_parent}/.wt/{repo}/{slug}"
artifacts_dir = "{scratch}/artifacts"
```

### CLI Tooling

```sh
# Resolve all workspace paths for the current repo and task slug
uv run --locked python .harness/shared/workspace_paths.py --repo . --slug my-task

# Show exact provenance (flag / env / config / default) for every key
uv run --locked python .harness/shared/workspace_paths.py --repo . --slug my-task --explain

# Audit the current repo (and optionally its parent directory) for hygiene violations
uv run --locked python .harness/shared/check_workspace_hygiene.py --repo . --check-parent

# Audit root AGENTS.md/CLAUDE.md line/byte budgets and relative Markdown doc citations
uv run --locked python .harness/checks/check_doc_hygiene.py --repo .
```

Every hygiene violation names both the offending path and the exact legal replacement resolved by
`workspace_paths.py`, and every document hygiene violation names the exact `file:line`, offending
target/metric, and concrete fix.

## 4. External Skills Manifest & Drift Governance

HOA tracks all four curated external skill upstreams in
[`catalog/external-skills.yaml`](../catalog/external-skills.yaml) (`pstack`,
`compound-engineering-plugin`, `mattpocock-skills`, and `noodle`). Every upstream skill is
explicitly classified as either `include` or `exclude` with a crisp reason, and tagged with
`group`, `role`, and `used_by` modes (`Semi-Auto`, `Full-Auto GDD`). The curated upstream reference
catalog (`catalog.yaml` + `scripts/sync.py`, no git submodules) lives in the companion repository
[`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills) rather than inside `hoa`.

### Installing external skill dependencies

```sh
# Automated one-command install (or `uvx --from git+https://github.com/wxxb789/hoa hoa deps install`)
hoa deps list
hoa deps status
hoa deps install

# Preview manual `npx skills add ...` commands without running them
hoa deps install --dry-run --agent codex
```

### Manifest validation & drift checks

```sh
# Validate manifest schema, disjointness, packaged data sync, and render-install determinism
uv run --locked python .harness/checks/check_external_skills.py

# Diff against live GitHub API (default) or a local wxxb789/awesome-skills checkout
uv run --locked python .harness/checks/check_external_skills.py --check-upstream
uv run --locked python .harness/checks/check_external_skills.py --check-upstream --awesome-skills-dir /path/to/awesome-skills

# Print exact manual install commands (optionally filtered by --source and --agent)
uv run --locked python .harness/checks/check_external_skills.py render-install --source compound-engineering-plugin --agent codex
```

See also: [Generated Artifacts Output](generated-artifacts.md) · [Repository Architecture](architecture.md) · [GDD Guide](gdd.md)
