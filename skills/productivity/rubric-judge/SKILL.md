---
name: rubric-judge
description: >-
  Run opt-in structured rubric checks through OpenAI `/v1/decisions`, Google Gemini
  `/v1beta/decisions`, TypeSafe `/v1/systemone`, or an explicit `/v1/chat/completions`
  fallback, with `--provider` shortcuts for all three native backends. Use when a
  parent workflow or operator explicitly opts in to fast predicate, choice, or score
  triage across bundled presets (claim-audit, ci-triage, tool-risk, skill-review,
  memory-curation, pr-feedback-triage, citation-entailment, model-escalation,
  spec-readiness, alignment-checkpoint). Not a substitute for deterministic gates,
  artifact inspection, or primary agent sign-off. Use rubric-tune for iterative
  rubric optimization.
disable-model-invocation: true
metadata:
  revision: "9"
  areas: "software-development,work-management"
  targets: "runtime-agnostic"
  summary: "opt-in native decisions, Gemini Decisions, System One, and chat-completions rubric classifier with 10 bundled presets"
  summary_zh: "按需启用（opt-in）的原生 decisions、Gemini Decisions、System One 与 chat-completions 结构化 Rubric 分类器，内置 10 大日常预设"
  kind: "mechanism"
---

# rubric-judge

Opt-in structured rubric classifier for fast `predicate`, `choice`, and `score`
checks (`0 output tokens` on native decision models, or explicit
`--api chat-completions` mode when no native endpoint is available).

## Gates

- **Opt-in only.** If neither `--base-url`/`--model`/`--provider`, `HOA_RUBRIC_JUDGE_*`,
  `HOA_DECISION_*`, nor a skill or shared config file is configured, `hoa decide
  --if-configured` prints JSON with `"skipped": true` and a reason, then exits `0`
  (or exits `2` on direct required calls). `--api chat-completions` is an explicit
  backend choice, not an automatic transport fallback. A non-loopback endpoint
  requires an API key; loopback gateways may stay unauthenticated. Parent workflows
  must distinguish `skipped`, `refusal` answers (which still exit `0`), and answered
  verdicts, and must never treat exit `0` alone as approval.
- **Verify the route before spending.** `hoa decide --check` prints provider, base
  URL, model, API, and auth provenance without secret values; add `--probe` for one
  live predicate with measured latency.
- **Advisory triage, never sole acceptance.** A decision model does not run commands,
  inspect the filesystem, or prove a claim. Always re-derive numbers and run
  deterministic repository gates independently.
- **Atomic criteria.** Keep custom questions single-step (`predicate`, mutually
  exclusive `choice`, or `score` with 2–10 levels) and branch in code rather than
  asking for multi-hop reasoning.
- **Multi-head gating over bare predicate cutoffs.** Native `/v1/decisions`
  backends differ in probability resolution (smooth continuous floats vs. coarse
  `0.01` quantized steps), and `/v1/chat/completions` emits hard `0`/`1`
  indicators (`confidence: 1.0`). Never treat a bare `predicate` probability as a
  calibrated threshold or sole admission gate: combine `choice` with `predicate`
  and/or `score` whenever a preset exposes multiple heads, and treat low-confidence
  or near-tied `choice` answers as verify/escalate gray zone.

## Usage

Run the `hoa` CLI via `uvx` as shown below. In a local checkout use
`uv run hoa decide ...`, or use `hoa decide ...` if installed via `uv tool install`.
Only if a command fails, read [references/troubleshooting.md](references/troubleshooting.md).

```bash
# List bundled presets
uvx --from git+https://github.com/wxxb789/hoa hoa decide --list-presets

# Run a preset only when the operator has configured rubric-judge (exits 0 with {"skipped": true} otherwise)
uvx --from git+https://github.com/wxxb789/hoa hoa decide --if-configured --preset claim-audit --state-file state.json

# Explicit one-shot call; set the URL and model to those approved by the operator
uvx --from git+https://github.com/wxxb789/hoa hoa decide --preset pr-feedback-triage \
  --base-url "$DECISION_BASE_URL" \
  --model "$DECISION_MODEL" \
  --api decisions \
  --state '{"finding":"...", "evidence":"...", "candidate":"..."}'

# Provider shortcut, resolved endpoint, and one live probe
uvx --from git+https://github.com/wxxb789/hoa hoa decide --check --provider gemini
uvx --from git+https://github.com/wxxb789/hoa hoa decide --check --provider gemini --probe

# Concurrent batch JSONL scoring with SHA-256 disk caching (no default truncation)
uvx --from git+https://github.com/wxxb789/hoa hoa decide --preset ci-triage \
  --input-jsonl records.jsonl \
  --output-jsonl scored.jsonl \
  --cache-dir .cache/decide \
  --concurrency 16
```

### Batch JSONL mode

Pass `--input-jsonl <path>` with `--output-jsonl <path>` instead of `--state` /
`--state-file` to score a JSONL corpus concurrently using the shared batch
client (exponential backoff + `Retry-After`, refusal classification, loopback
support, and optional `--cache-dir` SHA-256 disk caching). Configure input
columns with `--text-field` (default `text`) and `--id-field` (default `id`,
normalized to unique strings). Full input payloads are preserved by default;
pass `--max-chars <N>` only when an endpoint imposes a hard context ceiling.
Each output row preserves non-reserved pass-through fields alongside `id`, `ok`,
`refusal`, `answers` (or `error`), and the CLI prints a summary JSON with
`calibration_profile` diagnostics to stdout (`summary.ok` counts non-refused
succeeded rows while refused rows are counted in `summary.refused` and emitted
with `ok: true, refusal: true`). With `--if-configured`, an unconfigured or
completely unreachable endpoint returns `{"skipped": true}` and exits `0`.

## Bundled Presets

| Preset | Questions (`type`) | Primary parent / use case |
|---|---|---|
| `claim-audit` | `verdict` (`choice`), `action_required` (`predicate`), `risk_score` (`score`) | `delegated-work-acceptance`, `report-claim-audit` |
| `ci-triage` | `symptom` (`choice`), `root_cause_proven` (`predicate`), `triage_priority` (`score`) | CI / test / scheduled-job failure log triage |
| `tool-risk` | `tier` (`choice`), `out_of_scope` (`predicate`), `blast_radius` (`score`) | PreToolUse / permission hook shadow-mode risk classification |
| `skill-review` | `bucket` (`choice`: `change`/`verify`/`consider`), `has_direct_contradiction` (`predicate`) | `hoa-skill-review` intake and candidate grading |
| `memory-curation` | `durability` (`choice`), `relationship` (`choice`) | Pre-write memory deduplication and noise filtering |
| `pr-feedback-triage` | `resolution` (`choice`: `resolved_root_cause`/`symptom_patch`/`unaddressed`/`regression_introduced`) | `review-revision-candidates`, `ce-resolve-pr-feedback` |
| `citation-entailment` | `entailment` (`choice`: `strictly_entailed`/`temporal_or_scope_drift`/`unsupported_extrapolation`/`insufficient_evidence`) | `evidence-boundary-discipline`, `evidence-backed-analytical-writing` |
| `model-escalation` | `route` (`choice`: `stay_fast_worker`/`escalate_single_reviewer`/`escalate_dual_audit`) | `gdd` review tier routing |
| `spec-readiness` | `readiness` (`choice`: `ready_to_dispatch`/`missing_acceptance_seam`/`unbounded_scope`) | `spec-convergence`, `define-goal` pre-dispatch gate |
| `alignment-checkpoint` | `drift_signal` (`choice`), `needs_human_override` (`predicate`), `explanation_depth` (`score`) | `reverse-alignment-loop` increment assumption/hardening and anti-label triage |

## Configuration

Lookup order: flag → `HOA_RUBRIC_JUDGE_*` → `[rubric-judge]` in
`$XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}` (`~/.config/hoa/skills.toml`) →
`HOA_DECISION_*` →
`$XDG_CONFIG_HOME/hoa/decision.{toml,json,yaml,yml}` → documented default. A provider default is
inserted after the skill-scoped and fallback layers and before the shared layers;
a shared value from the provider's own or a higher-precedence shared layer still
wins, and effort and workers always use the full chain.
[references/configuration.md](references/configuration.md) describes the generic
skill-local `skill_config.py` pattern; the decision commands resolve through
`hoa_cli.config` with the `HOA_` names below. Endpoint, credential, model, effort, and
rate/worker keys are strictly operator-only and rejected if placed in `<repo>/.hoa/skills.*`.

| Key | Flag | Environment variable | Default |
|---|---|---|---|
| `provider` | `--provider` | `HOA_RUBRIC_JUDGE_PROVIDER` | none (`openai`, `gemini`, or `typesafe`) |
| `base_url` | `--base-url` | `HOA_RUBRIC_JUDGE_BASE_URL` | none without a provider (opt-in; skips under `--if-configured`) |
| `model` | `--model` | `HOA_RUBRIC_JUDGE_MODEL` | none without a provider (opt-in; skips under `--if-configured`) |
| `api` | `--api` | `HOA_RUBRIC_JUDGE_API` | `decisions`; also `gemini-decisions`, `systemone`, `chat-completions` |
| `effort` | `--effort` | `HOA_RUBRIC_JUDGE_EFFORT` | `low` (used by `chat-completions`) |
| `api_key` | — | `HOA_RUBRIC_JUDGE_API_KEY` | none; required for a non-loopback base URL, optional for loopback |

### Provider shortcuts

An explicit flag, environment value, or config value for `base_url`, `model`, `api`,
or `api_key` always wins over the provider default. Skill-scoped flags, environment
values, and config values also win. The provider default outranks the shared
`HOA_DECISION_*` / `decision.{toml,json,yaml,yml}` defaults; a shared value from the provider's own
or a higher-precedence shared layer wins when the provider itself comes from that
layer, so a stale lower-layer local endpoint cannot silently receive a vendor
credential. Vendor credential variables (`OPENAI_API_KEY`,
`GEMINI_API_KEY`/`GOOGLE_API_KEY`, `TYPESAFE_API_KEY`) are read only when the base URL
comes from the provider default; with an explicit custom base URL, set
`HOA_RUBRIC_JUDGE_API_KEY` or use a loopback gateway. The skill-scoped API key
wins even when a provider is selected, so use a separate skill config when switching
vendors. A shared `HOA_DECISION_API_KEY` is not reused when the provider comes from a
skill-scoped layer; a provider declared in the shared layer may use the shared key.

| `--provider` | `base_url` | `api` | `model` | Credential fallback when `api_key` is unset |
|---|---|---|---|---|
| `openai` | `https://api.openai.com/v1` | `decisions` | `gpt-6-luna` | `OPENAI_API_KEY` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta` | `gemini-decisions` | `gemini-decision-1` | `GEMINI_API_KEY`, then `GOOGLE_API_KEY` |
| `typesafe` | `https://api.typesafe.ai/v1` | `systemone` | `jev-latest` | `TYPESAFE_API_KEY` |

## Additional resources

- [agents/openai.yaml](agents/openai.yaml) — explicit-only invocation policy for Codex.
- [references/configuration.md](references/configuration.md) — configuration lookup order and file path.
- [references/troubleshooting.md](references/troubleshooting.md) — read only when a CLI command fails.
