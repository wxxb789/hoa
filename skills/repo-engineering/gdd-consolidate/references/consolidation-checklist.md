# Post-Batch Consolidation Checklist

Use these four buckets during Phase 1 triage of `gdd-consolidate` after running `scripts/batch_audit.py`.
Keep every accepted item behavior-preserving unless the human explicitly approves a contract change.

## 1. Deepen Shallow Modules & Collapse Cross-Goal Duplication

- **Split > 1,000 LOC files along deep-module seams:** pull out cohesive sub-responsibilities with
  narrow interfaces instead of creating pass-through forwarding wrappers.
- **Unify cross-goal helpers:** when 3+ goals modified the same file or copied similar parsing,
  normalization, or path-resolution helpers across modules, collapse them to one canonical producer.
- **Eliminate competing representations:** keep one authoritative schema/data model per domain concept
  and migrate all callers cleanly (no compatibility shims or alias layers).

## 2. Prune AI Slop, Defensive Bloat & Excuse Comments

- **Delete impossible-state checks & speculative knobs:** remove redundant validation for invariants
  already enforced at the boundary, single-caller wrapper classes, and unused config flags.
- **Prove dead code mechanically:** require zero-caller reference search or coverage/instrumentation
  evidence before deleting branches or helpers — never delete a guard on intuition alone.
- **Apply the comment ratchet:** delete restating comments, narrative change logs, and excuse
  comments (`# keep for now`, `# just in case`, `# workaround for ...` without an active upstream
  link). Keep only concise "why" invariants that code and types cannot express.

## 3. Compress & Harden Test Debt (C1 Mutation Safety)

- **Table-drive duplicated goal tests:** collapse repeated copy-pasted test setups into compact
  parameterized / table-driven cases while keeping failure messages specific to the failing row.
- **Prove zero assertion weakening (C1):** whenever existing assertions or fixture rows are removed
  or restructured, prove that each distinct predicate mutant still turns a named test row red with
  its own unique red log. Any mutation check that gives each mutant its own red log will do. When
  installed, gdd's `probe_mandate.py` selects and checks in two steps but runs no mutant:
  1. `probe_mandate.py --repo <repo> --base <base> --head HEAD` reports which probe classes the
     committed diff triggers. C1 covers removed or changed assertion and fixture lines in existing
     test files; the match is heuristic, so a missing C1 report does not waive the proof.
  2. Write one proof record per mutant from your mutation runs and check them with
     `probe_mandate.py --verify-c1 <proof.json>`. Each record needs `guarantee`, `named_test_row`,
     `valid_input_verified: true`, `failure_phase: "assertion"`, and exit codes from the old (`base`)
     and compressed (`head`) tests: unmutated runs pass (`base_normal_rc` and `head_normal_rc` are 0),
     mutant runs fail (`base_mutant_rc` and `head_mutant_rc` are non-zero). Put all records in one
     JSON array. With two or more, each also needs its own `mutant_id` (or `mutant_diff`) and red log
     (`red_output`, which must name the test row, or `red_log_sha256`); one-record files are never
     compared with each other.
- **Isolate slow or coupled fixtures:** replace redundant subprocess/disk setups with shared hermetic
  fixtures where behavior is unchanged.

## 4. Reconcile Core Design & Promote Repeat Defects to `.harness/`

- **Update `docs/core-design.md` (and `AGENTS.md` if needed):** document newly added public modules
  and settled invariants, repair any broken relative Markdown links, and remove obsolete notes.
- **Encode repeat defects in code:** when the same bug class recurred across multiple goals in the
  batch, add one mechanical `.harness/` lint, parser, or AST check and delete the prose rule it
  replaces.
