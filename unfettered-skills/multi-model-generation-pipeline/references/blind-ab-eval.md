# Blind A/B eval harness

Use when one artifact exists in two versions (a persona/voice layer, a prompt, a report) and the question
is "is the new one better?" — a controlled generation step plus a pairwise blind judgement, scored by a
script so the arithmetic is not yours.

## Layout

    eval/
      items.jsonl          # one {"id","cls","user","channel"} per line — the fixed prompt set
      harness.py           # gen | judge | all
      out/gen/<id>.{A,B}.txt
      out/judge/<id>.json
      report.md

Keep `items.jsonl` fixed across runs so A and B see byte-identical prompts and the comparison stays
reproducible.

## Isolation: the system prompt is the only variable

- One model generates every cell; the only difference between the A cell and the B cell is the system
  prompt (the two candidate artifacts). Anything else that moves defeats the test.
- For a *text-only* generation eval, strip the ambient context
  (`pi -p --no-tools --no-session --no-skills --no-context-files --mode text`) so skill files and repo
  context cannot leak into one arm. Never strip it for a lane that must read the repo (see SKILL.md,
  "Running one named model"). Some models stall on the stripped bundle: if a cell comes back empty, rule
  out throttling first (the tail-clustering tell in SKILL.md), then retry that arm without the `--no-*`
  flags.

## Generation: retry, never publish an empty cell

- Minimum byte count `>= 20`; retry each cell on the same model with exponential backoff (3-5 attempts)
  and never write an empty file. Cap concurrency at 2 and space the calls.
- Idempotent on that threshold: skip a cell only if it already clears the minimum, so a killed or failed
  run resumes for free and only the missing cells cost calls.

## Judgement

- Randomize A/B into 回复1/回复2 per item, store the flip flag, and un-flip when counting.
- Strong, cross-family judge (a deepseek generator is judged by e.g. `gpt-6.2-sol` through the configured relay); ask
  for per-criterion 0-5, a winner, and a quoted reason.
- Skip any item whose A or B side is missing or under-minimum — never judge empties.
-  Extract the JSON with a regex over the whole reply and fall back to a parse-fail stub, so one malformed
  reply does not kill the batch.
- Ping the judge id's route with one one-word call before the batch: every id belongs to exactly one
  provider sibling name (a `<provider>` vs `<provider>-chat` pair) and naming the wrong one fails the
  whole judge pass *after* the generation spend (SKILL.md, "Running one named model").

## Variants and re-runs

- The incumbent version is arm A and the rewrite is arm B; keep arm A byte-identical across variants so
  every comparison stays anchored to the same baseline.
- **Parameterize the harness by variant instead of forking it**: an env var picks the arm-B content plus
  the output dir and report name (`out-<variant>/`, `report-<variant>.md`), so a follow-up question ("does
  the additive variant beat the incumbent?") reuses the same items, retry logic and judge, and a failed
  variant's report is not overwritten by the next one.

## Report

- Count only judged-complete items and print the skip count beside the win counts.
- Per-criterion A-mean vs B-mean table with a "regressed" flag (B < A − 0.2).
- One line per item: id, class, winner, the judge's quoted reason.

## Running it

    python3 harness.py all      # idempotent; safe to rerun after any failure

Launch it in the background with `notify_on_complete` — the batch is minutes, not seconds, and a foreground
call can outlive the turn budget.

## Killing a stuck harness

`pkill -f 'harness.py'` also matches the shell running the pkill (its own command line contains the
string) and takes that call down with SIGTERM. Use the bracket trick — `pkill -f '[h]arness.py'` — or kill
by the recorded pid/unit (`hermes-operations`, rule 22).
