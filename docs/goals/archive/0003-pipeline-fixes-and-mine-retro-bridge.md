# Goal 0003 — Decision Pipeline Defect Fixes, Usage/Cache/Docs/Eval Gaps & Mine-to-Retro Bridge

Status: provisional — refine before activation
Sizing: cohesive
Prerequisite: 0001, 0002
Core Design: [`docs/core-design.md`](../../core-design.md)

## Purpose & Intended Advance

Eliminate every confirmed mechanical defect and schema disconnect in HOA's existing Decision Model
and mining/retro pipeline so downstream product experiences (`Mirror`, `Learn`, `Reflex`,
`Sentinel`, `Discover`, `Radar`, `Evolve`, `Time Machine`) sit on clean, verified plumbing.

## Intended Scope (Provisional)

- Fix `src/hoa_cli/rubrics/reconcile.py` `_TAXONOMY_HINTS` 0% key-overlap bug against
  `src/hoa_cli/data/mining.json` (`l1-v1`, `l1-v2`, `l0`) with regression tests proving BM25
  expansion hits every active taxonomy class.
- Fix `src/hoa_cli/rubrics/mining.py` usage/telemetry drop: retain `usage` (including
  `cached_tokens` / `cache_write_tokens`), `elapsed_ms`, and `cached` flag in scored JSONL outputs;
  capture prompt-cache fields in `src/hoa_cli/decisions/client.py` (opt-in `prompt_cache_key` /
  `prompt_cache_options` / structured `input_json` support without breaking existing wire contracts
  or expanding providers for their own sake).
- Close documented drift & eval gaps: sync `workers=6` and `--agy-root` documentation, add missing
  `alignment-checkpoint` benchmark case in `evals/decision-cases.json`, and upgrade disk cache
  durability (SQLite WAL option/default with backward-compatible migration or clean cache dir).
- Build deterministic, local **incident identity** (`incident_id`, `origin_fingerprint`, single-key
  `locator`, `evidence_hash`), **outcome linkage**, and **decision feedback ledger**
  (`decisions.jsonl` consumption + suppression/dedup).
- Build the read-only **`hoa mine` -> `hoa-retro` bridge** (converting mined signals + evidence
  slices into valid `hoa-retro` Retrieval Bundle format passing `hoa-retro/scripts/audit.py`
  without re-scanning raw sessions).

## Provisional Basis for Acceptance & Refinement Needed Before Activation

- Refine exact SQLite WAL vs JSON cache compatibility policy and `decisions.jsonl` shared location
  after Goals `0001` and `0002` settle personal state paths and usage record schemas.
- Must include must-fail controls for `_TAXONOMY_HINTS` drift, usage/cache field loss, duplicate
  incident inflation, and invalid `hoa-retro` bundle locators.
