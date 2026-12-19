---
name: llm-corpus-structuring
description: >-
  Turn a scanned PDF or OCR corpus into verified structured JSON records: rule-clean idempotently,
  recover document unit structure first, pair items and answers per unit under pinned prompt
  contracts, anchor verbatim evidence quotes, and validate against the importer. Not for short
  readable docs or cleanly parseable text.
metadata:
  revision: "1"
  areas: "software-development,work-management"
  targets: "runtime-agnostic"
  summary: "turn scanned/OCR corpora into verified structured JSON: structure pass first, one call per unit, anchored verbatim evidence, mechanical importer validation"
  summary_zh: "扫描/OCR 语料结构化流水线：先识别文档单元结构、按单元调用模型、锚定原文证据并对照下游导入器做机械验证"
  kind: "entry"
---

# LLM corpus structuring

Turn a scanned or OCR'd corpus (exam book, manual, forms dump) into structured records a program
can consume, with provenance strong enough that bad records are caught before shipping. The model
extracts; the operator owns structure recovery, mechanical validation, and the accept/reject line.

## When to Use

- Converting a multi-page scanned PDF or OCR dump into structured JSON records for a downstream
  program.
- Recovering item/answer pairings across pages where numbering repeats per chapter or mock set.

Not for: a handful of pages you can read directly, text that already parses cleanly with a grammar,
or drafting analytical prose (`evidence-backed-analytical-writing`).

## Procedure

1. **Settle data boundaries and importer limits first.** If the source is private, internal, or
   unlicensed, get explicit owner consent before sending pages to an external model and keep derived
   artifacts outside public repos. Read the downstream importer's parser to enumerate hard schema
   bounds (option count caps, mandatory fields, length limits) before extracting.
2. **Inventory and rule-clean idempotently (no network).** Count pages/lines, split native-text vs
   OCR pages, drop page numbers, collapse blank runs, and normalize spacing. Classify running heads
   by **page-edge position plus a structural-label whitelist** (never "repeats across pages", which
   deletes `Part A` / `Text 1`). Prove idempotency: two runs must produce identical per-page SHA-256.
3. **Recover structure before extracting anything.** Build a compact one-line-per-page overview
   (page number, item/answer counts, item numbers, first 2-3 lines) and run one model call to return
   units `{name, kind, item_pages, answer_pages, item_count, index_range}`. Sanity-check
   `units * item_count` against answer-side blocks and non-overlapping page ranges.
4. **Extract one call per unit, never per page.** Pass both the unit's item pages and answer pages
   in one prompt with `=== PAGE NNN (role) ===` markers and a pinned prompt contract:
   - Exact item count and index range;
   - Character-for-character stems and options (no translation, summarizing, or hallucinated fixes);
   - Answers only when explicitly stated in the text (otherwise `null`);
   - Verbatim `evidence` sentence from the item's own page;
   - Rejoined cross-page stems without ellipsis; variable option counts preserved.
   Prompt skeletons and validator checklist: [`references/prompt-recipes.md`](references/prompt-recipes.md).
5. **Pilot one unit, then batch with a resume ledger.** Grade one unit before running the full
   corpus. Emit per-item JSON files plus a manifest and an append-only ledger keyed on input SHA-256
   so failed units retry independently without restarting the batch.
6. **Repair and anchor `evidence` quotes in a dedicated pass.** If models paraphrase `evidence`
   while answers/stems are accurate, run a cheap quote-only repair pass per unit, then anchor each
   quote back to the shipped page text using a longest-first sliding word window (`\W+` separator)
   and store the exact substring from the page bytes. Identical quotes returned for every item in a
   unit signal a truncated unit page range — fix the structure, not the prompt.
7. **Validate mechanically and split confidence tiers.** Validate per unit (never trust corpus
   averages that hide weak units): expected vs extracted coverage, raw-then-whitespace-normalized
   evidence containment against the **shipped** page text, answer label membership in options, and
   option-type histograms. Mark only the intersection of all passing checks as auto-reviewed; hold
   everything else for human review.
8. **Close the loop on the real consumer.** Import into a fresh throwaway store (never fabricate
   placeholder strings for missing source fields — represent absence explicitly or ask the owner),
   reconcile per-unit counts inside the store, and run the consumer's primary read/render operation
   on a copy (some listing commands mutate exposure/holdout state). Detailed consumer-contract and
   re-import rules: [`references/validation-and-consumer-contract.md`](references/validation-and-consumer-contract.md).
