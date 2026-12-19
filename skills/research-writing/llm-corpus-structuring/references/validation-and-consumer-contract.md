# Validation, consumer contracts, and pitfalls

Detailed operational checks for steps 6–8 of `llm-corpus-structuring`.

## 1. Evidence containment and anchoring

- **Check against the exact shipped page body**, not raw pre-cleaned OCR; if the judging text and
  rendered text differ, valid quotes fail containment and skew the pilot grade.
- **Order comparisons properly:** require a minimum quote length, test exact substring against raw
  page text first, then whitespace-normalized quote against whitespace-normalized page text.
  Flattening only one side causes false negatives whenever a verbatim quote crosses a line break.
- **Anchor quotes mechanically:** match tokens with a sliding window (full token list -> 12 -> 9 ->
  7 -> 5 words joined by `\W+`) and store the verbatim slice from the page bytes. If matching fails,
  leave the item unreviewed rather than lowering the minimum length.

## 2. Closing the loop with the consuming importer

- **Never invent placeholder prose to appease a validator.** If the source lacks a field the
  importer demands (for example per-option explanations when the answer key explains only the right
  option), escalate to the owner: either generate explicitly-marked drafts for human review, or make
  absence first-class in the schema (e.g. `option_reasoning_missing: ["B", "C"]`). Keep placeholders
  out of stored records while the decision is pending.
- **Re-import into a fresh store after schema changes.** Incremental importers skip already-loaded
  keys and leave old placeholder rows intact; reload into a clean temporary database and inspect the
  consumer's actual rendered output.
- **Match unit boundaries to consumer holdout semantics.** Keep passage-sets intact as one unit so
  items are never separated from their source passage or scored independently by mistake.
- **Watch for exposure-mutating list commands.** Read holdout pool counts *before* invoking
  `list`/`show`/`questions` commands, and run exploratory listings against a throwaway copy of the
  store.
- **Reconcile per unit inside the database**, not just from loader totals (`added 222, failed 62`
  hides which unit lost records to a field rejection).

## 3. Common pitfalls

- **Salvaging a failed page-level extraction:** keep the cleaned page text if useful, but discard
  page-level extracted items outright — re-pairing page-local item indexes onto unit-level answers
  rarely converges.
- **Per-page section labels flap across adjacent pages**; rely on the whole-corpus structure pass.
- **Re-run only weak units:** clear ledger rows and outputs for failing units and re-grade instead
  of burning tokens re-running the whole corpus or shipping known-weak units hidden inside a 90%
  corpus average.
- **Transient HTTP 504 on slow endpoints:** handle per-unit retries with backoff inside the batch
  runner rather than aborting or restarting completed units.
