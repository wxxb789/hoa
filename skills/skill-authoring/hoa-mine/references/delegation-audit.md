# Model-Specific Delegation Audit Mode

Use this workflow to audit a delegated worker model (for example `model-a`)
against a baseline reference model (`reference-model`), catch silent failures
that produced zero tool errors inside the transcript, and separate model-specific
weaknesses from shared repository or environment friction.

All paths, endpoints, and models below are placeholders. Configure your endpoint
through `--provider openai|gemini|typesafe`, `--base-url`, `--model`, `HOA_*`
environment variables, or XDG config (see
[endpoint configuration](endpoint-configuration.md)).

## 1. Extract focal and reference cohorts with preserved task briefs

Extract each cohort with the same scope filters, wrapper-prefix stripping,
attached task briefs, and a persistent v2 JSON line-offset cursor paired with a
per-run output directory (each extraction writes that run's incremental delta
into `--out-dir`):

```bash
BASE="<scratch-dir>"   # outside the worktree or confirmed gitignored
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$BASE/$RUN_ID"

for cohort in focal control; do
  if [ "$cohort" = "focal" ]; then
    MODEL_RE='^model-a$'
  else
    MODEL_RE='^reference-model$'
  fi

  hoa history extract \
    --omp-root "<omp-sessions-root>" \
    --pi-root "<pi-sessions-root>" \
    --allow-regex '<in-scope-repo-pattern>' \
    --deny-regex '<out-of-scope-pattern>' \
    --model-regex "$MODEL_RE" \
    --strip-prefix-regex '(?s)^You are working inside .*?=== TASK ===\s*' \
    --attach-brief \
    --brief-chars 2400 \
    --cursor-file "$BASE/$cohort-cursor.json" \
    --min-lines 12 \
    --out-dir "$OUT/$cohort"
done
```

- OMP discovery automatically recurses into nested subagent transcripts
  (`<project>/<session-dir>/*.jsonl`, excluding `changes.jsonl`) and marks them
  `is_subagent: true`.
- `--strip-prefix-regex` removes fixed orchestration preambles before extracting
  `brief_excerpt`, and `--attach-brief` prepends `[TASK_BRIEF]` to every span so
  downstream judges see the real task contract alongside late-session behavior.
- Silent-failure pivots (`settlement` on the final substantive assistant turn
  and `long_read_streak` via `--long-read-streak`) keep error-free sessions from
  vanishing before L1.

## 2. Join external review, CI, and orchestration outcomes

Transcript-only extraction misses clean-looking sessions that failed external PR
review, CI, or coordinator acceptance. Export a platform-agnostic JSONL ledger
of external verdicts (`outcomes.jsonl`), where each line has:

```json
{"join_key": {"session_id": "omp:repo:session-01"}, "outcome": "review_p1", "severity": "p1", "summary": "Missed integration check before claiming completion.", "source": "pr-review", "url": "https://example.org/org/repo/pull/42", "timestamp": "2026-12-08T10:00:00Z"}
```

- `join_key` accepts any non-empty subset of `session_id`, `branch`, `pr`,
  `commit`, `task_id`, `repo`, and `project`. When multiple keys are present,
  **all** keys must match (`pr` normalizes `#42`/`42`; `commit` allows hex SHA
  prefix matching). `hoa history extract` natively emits `session_id` and
  `project` (matched by `repo` or `project`); `branch`, `pr`, `commit`, and
  `task_id` match when present on the input spans or skeletons (top-level or
  under `metadata`), for example from an orchestrator wrapper.
- `outcome` labels such as `review_p1`, `review_p2`, `ci_failed`,
  `worker_rejected`, or `reassigned` default to negative (`is_negative: true`);
  clean verdicts (`clean_merged`, `clean`, `approved`, `review_approved`,
  `ci_passed`, `passed`) default to `is_negative: false`. Pass explicit
  `"is_negative": true|false` to override.
- `summary` (plus `outcome`, `severity`, `source`, `url`, and `timestamp`) is
  redacted through `hoa_cli.history.redact` (with URL userinfo and signed query
  parameters scrubbed) and preserved in full without tiny truncation caps.
  Re-running `enrich` with overlapping outcomes is idempotent and will not
  duplicate already-attached `[EXTERNAL_OUTCOME]` blocks.

Join outcomes onto each cohort's spans (and optionally skeletons):

```bash
hoa history enrich \
  --spans "$OUT/focal/spans.jsonl" \
  --outcomes "$OUT/outcomes.jsonl" \
  --out "$OUT/focal/spans-enriched.jsonl" \
  --skeletons "$OUT/focal/skeletons.jsonl" \
  --skeletons-out "$OUT/focal/skeletons-enriched.jsonl"
```

Matched outcomes attach to the session's final settlement span (preferring a
span marked `settlement`, otherwise the highest line/turn span), append an
`[EXTERNAL_OUTCOME]` block to `text`, and record structured `external_outcomes`.
Negative outcomes force `has_pivot: true`, add `"external_outcome"` to
`pivot_kinds`, and bypass L0 pruning in `hoa mine filter-spans` (even under
`--strict`) so every enriched span enters L1 scoring (note: L1 `select-survivors`
still evaluates the L1 judge answers, and sessions whose spans were all
deduplicated away during extraction require `--no-dedup-spans` if you want a
per-session span to enrich). Malformed JSONL, empty/unsupported `join_key`
objects, or unsafe output path aliases fail closed.

## 3. Prune at L0 and run parallel dual-judge scoring

Prune on enriched skeletons, select pivot spans from `spans-enriched.jsonl`, and
run `hoa mine anchor-check` once per new endpoint before using `l1-v2`. Then
score the same candidate spans independently with two decision models (avoiding
serial single-model truncation bias) while preserving generous untruncated
context:

```bash
hoa mine judge --stage l0 \
  --input "$OUT/focal/skeletons-enriched.jsonl" \
  --output "$OUT/focal/l0-scored.jsonl"

hoa mine filter-spans \
  --l0 "$OUT/focal/l0-scored.jsonl" \
  --spans "$OUT/focal/spans-enriched.jsonl" \
  --output "$OUT/focal/l1-candidates.jsonl"

# Bundled or custom stage scoring via two independent models:
hoa mine judge --stage l1-v2 \
  --provider openai --model judge-primary \
  --cache-dir "$OUT/cache" \
  --input "$OUT/focal/l1-candidates.jsonl" \
  --output "$OUT/focal/l1-primary.jsonl"

hoa mine judge --stage l1-v2 \
  --provider gemini --model judge-challenger \
  --cache-dir "$OUT/cache" \
  --input "$OUT/focal/l1-candidates.jsonl" \
  --output "$OUT/focal/l1-challenger.jsonl"

hoa mine disagreements \
  --stage l1-v2 \
  --left "$OUT/focal/l1-primary.jsonl" \
  --right "$OUT/focal/l1-challenger.jsonl" \
  --spans "$OUT/focal/l1-candidates.jsonl" \
  --top-k 20 \
  --output "$OUT/focal/disagreements.json"
```

For custom non-stage rubrics over arbitrary JSONL ledgers (including full
untruncated span text by default), use concurrent batch scoring directly:

```bash
hoa decide \
  --rubrics-file "<custom-rubrics.json>" \
  --preset "<delegation-preset>" \
  --provider openai --base-url "<custom-base-url>" --model judge-primary \
  --input-jsonl "$OUT/focal/l1-candidates.jsonl" \
  --output-jsonl "$OUT/focal/custom-scored.jsonl" \
  --cache-dir "$OUT/cache" \
  --concurrency 16
```

## 4. Contrast focal vs reference model rates

Score the `control` (`reference-model`) cohort with the same rubric and run
`hoa mine contrast` to distinguish focal-specific failure modes from shared
host/repository noise:

```bash
hoa mine contrast \
  --stage l1-v2 \
  --focal "$OUT/focal/l1-primary.jsonl" \
  --control "$OUT/control/l1-primary.jsonl" \
  --focal-manifest "$OUT/focal/extract-manifest.json" \
  --control-manifest "$OUT/control/extract-manifest.json" \
  --format markdown \
  --output "$OUT/contrast.md"
```

Focus delegation interventions on `focal_only` and `focal_amplified` buckets
with real support; route `parity_or_shared` friction to host tooling or shared
repository fixes instead of model-specific prompt rules.

## 5. Reconcile against live rules and track Existing Guard Breach Rate

Index live target rules (plus any sibling rule repo) and score surviving spans
at `l3-novelty`:

```bash
hoa mine baseline \
  --repo /path/to/target-repo \
  --sibling-repo /path/to/sibling-repo \
  --output "$OUT/baseline-index.json"

hoa mine select-survivors --stage l1-v2 \
  --scored "$OUT/focal/l1-primary.jsonl" \
  --spans "$OUT/focal/l1-candidates.jsonl" \
  --output "$OUT/focal/l3-candidates.jsonl"

hoa mine judge --stage l3-novelty \
  --baseline-file "$OUT/baseline-index.json" \
  --input "$OUT/focal/l3-candidates.jsonl" \
  --output "$OUT/focal/l3-scored.jsonl"
```

- `target_gap` and `route_to_sibling_repo` identify genuine unguarded failure
  modes; verify every candidate against raw source lines via `hoa history show`
  before proposing changes.
- `already_covered` is equally valuable: aggregate repeated `already_covered`
  hits by rule/mechanism as your **Existing Guard Breach Rate** (incidents per
  100 sessions or per 1k assistant turns) to detect prose instructions that the
  delegated model ignores in practice.

## 6. Playbook governance

Prevent delegation playbooks from turning into bloated prose lists that dilute
model compliance:

- **Escalate repeated breaches to mechanical gates.** When an `already_covered`
  prose rule keeps getting breached across independent sessions, replace or back
  it with a deterministic check (CLI wrapper validation, pre-commit/CI gate,
  linter, or scoped worktree check) rather than adding stronger wording.
- **Keep active playbooks compact and split past ~16 entries.** Once any single
  playbook or always-on delegation guide exceeds roughly 16 active entries,
  archive obsolete items, graduate mechanical checks out of prose, and split
  remaining task-specific rules into categorized on-demand modules loaded only
  for matching work.
