# Level 3: reconcile with live rules and verify evidence

Read before baseline novelty scoring, verifying raw evidence, or reporting gaps.
Send only redacted state, including the rules baseline, to the endpoint.

Join strong non-routine Round 2 judgments back to their source spans to
restore the `text` stripped by `judge` (preserving `l1_taxonomy` for query expansion).
Build a redacted, chunked rules index JSON from the target repository (and optional
`--sibling-repo` references for `route_to_sibling_repo` routing), then score the restored spans:

```bash
hoa mine baseline --repo /path/to/target-repo --sibling-repo /path/to/sibling-repo \
  --output "$OUT/baseline-index.json"
hoa mine select-survivors --stage l1-v2 \
  --scored "$OUT/l1-r2-scored.jsonl" --spans "$OUT/l1-candidates.jsonl" \
  --output "$OUT/l3-candidates.jsonl"
hoa mine judge --stage l3-novelty --baseline-file "$OUT/baseline-index.json" \
  --input "$OUT/l3-candidates.jsonl" --output "$OUT/l3-scored.jsonl"
```

Passing a `.json` path (or `--format index`) chunks all governance docs, `docs/**/*.md`,
`skills/**/SKILL.md`, `skills/**/references/**/*.md`, and AST-extracted `scripts/check_*.py` /
`.harness/**/*.py` gates without tail truncation, pairing a compact shared digest prefix
with per-span multi-channel BM25 retrieval (`--top-k`, `--retrieval-max-chars`). Passing a
`.md` path keeps static Markdown baseline behavior (including manually curated files).

If using a custom L1 revision, pass `--rubrics <file>` to `select-survivors`.

Separate the resulting novelty judgments (and inspect `retrieval.top_chunks` plus
`coverage_grounding` when `catalog_only_match` flags a possible retrieval miss):
- `target_gap` (uncovered actionable gap belonging to `--repo`),
- `route_to_sibling_repo` (valid uncovered lesson owned by `--sibling-repo`),
- `already_covered` (specific mechanism prevented by existing docs, skills, hooks, or checks).
Re-open the raw JSONL lines or the read-only SQLite items at the cited ordinals
for every surviving gap:

```bash
hoa history show --spans "$OUT/spans.jsonl" --format readable --context 3 <span-id> [<span-id> ...]
```

`show` prints unredacted evidence for the primary agent (use `--format raw` for
verbatim JSONL lines); never forward it to a decision endpoint. If `--include-memories`
was used, also run `l3-novelty` on `$OUT/memories.jsonl` against the same live rules baseline to surface single-machine memories ready
to graduate into canonical repos. Verify each surviving memory in its source
Markdown file or read-only SQLite row. Verify current repository files before
presenting
`evidence locator -> concrete harm -> live coverage -> minimal fix -> canonical owner`.
