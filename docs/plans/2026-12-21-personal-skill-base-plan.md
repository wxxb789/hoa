# Personal skill base — Goal 0001 implementation plan

Date: 2026-12-21 · Contract: [Goal 0001](../goals/archive/0001-personal-skill-base-and-composition.md) ·
Evidence: [personal skill base](../../evals/results/2026-12-21-personal-skill-base.md)

The accepted design is [`docs/core-design.md`](../core-design.md) and Goal 0001. This record keeps
only the public shape and edge-case decisions those documents left open.

## Public shape

- **CLI:** `hoa personal init --name <slug> --dest <skills-root> [--capability ...] [--trigger ...]
  [--preference ...] [--source <skills-root-or-repo>] [--json]`; `discover --dest <skills-root>
  --source <root> [--enable <skill>...] [--host ...] [--json]`; `update --name <slug> --dest
  <skills-root> [--preview|--apply] [--add-capability ...] [--remove-capability ...] [--adopt]`;
  `rollback --name <slug> --dest <skills-root> [--snapshot <id>]`; `check --dest <skills-root>
  [--json]`; `route --dest <skills-root> --prompt <text> [--host claude|omp|pi|opencode|codex]
  [--json]`; `propose`, `validate`, and `apply` take `--file <proposal.json-or-jsonl>` and optional
  `--proposal-id` for selection. `propose` and `apply` require `--dest <root>`; `validate` without
  it checks schema only. `apply` requires `--apply` to write.
- **Manifest:** `<skill>/.hoa-skill-manifest.json` (`schema_version: hoa.personal-skill.v1`) tracks
  `base_refs`, user preferences/triggers, block ownership + sha256, snapshots, proposal adoptions,
  and recurrence counts.
- **Ownership markers:** `<!-- hoa:block:begin <id> owner=user|managed sha256=<hex> -->` body
  `<!-- hoa:block:end <id> -->`; user edits are preserved and rolled forward, managed edits require
  `--adopt` when their hash differs from the manifest.
- **Proposal schema:** exact `hoa.proposal.v1` fixture in `tests/hoa_cli/fixtures/`; `weakens_gate`
  is rejected unless boolean `false`; `proposed_markdown` cannot inject ownership markers or
  change the protected Must-hold rules section. Identical active adoptions are no-ops.
- **Visibility:** exactly five curated skills stay model-visible; all others carry
  `disable-model-invocation: true` plus `agents/openai.yaml` with
  `policy.allow_implicit_invocation: false`. `index.md`/`index.zh-CN.md` add a Visibility column.

## Edge-case semantics

- **Offline source.** An explicit source or `HOA_PERSONAL_SOURCE` must name a readable catalog.
  Otherwise, use `./skills`, the module's checkout, or the five canonical packages shipped in the
  CLI wheel. The wheel does not contain the full curated catalog.
- **Discover copies, never mutates source.** Validate the complete batch in isolation, reject
  source-overlapping destinations and reserved explicit-only names, and publish physical copies.
  Re-enabling an identical enabled copy does not write it. Source and destination footprints are
  reported separately.
- **Closure checks are lexical and physical.** `discover_skill_dirs` follows directory links so a
  linked skill is checked; lexical and physical `../<sibling>/SKILL.md` resolutions must both exist
  and hold identical content; mismatches report both paths. A personal entry cannot select a
  child that chains to another skill's `SKILL.md`. Preview validates staged additions, not just
  already-installed packages.
- **Snapshots store pre-change state.** `update --apply` and `proposal apply` snapshot tracked files
  and manifest state before writing. An unsuccessful manifest save restores files and backs out
  staged additions. Rollback verifies all tracked-file and sibling digests before restoring,
  removes only verified siblings installed by the reverted update, and retires snapshots after
  saving the manifest. Re-running an unchanged update does not create a snapshot.
- **Block collision controls.** A normal proposal appends after preserved ownership blocks in its
  target section. `--adopt` replaces the targeted block's body while retaining its markers and
  refreshing its hash; unrelated ownership hashes are not reset. `apply` without `--apply`
  prints the diff and fails without writing.
- **Trigger validation.** `route` and proposal checks match terms from the resulting description
  and `Triggers`/`When to Use` sections, never arbitrary proposal prose. `route` evaluates the
  rendered capability conditions independently and compares bytes of distinct resolved files.

## Evidence plan

- `tests/hoa_cli/test_personal.py` exercises the CLI and checks discovery against isolated scratch
  host trees. The wheel packaging test installs a built wheel offline and initializes from
  outside the checkout. Neither test invokes live host model routing.
- Baseline footprint captured before edits (36 visible skills / 10,013 description chars / 56
  trigger cases); final footprint and gate results are recorded in the evidence file.
- The repository's full gate is `uv run --locked python .harness/check.py`. The evidence report
  distinguishes checks observed for this change from the full gate run by CI.
- No live judge baseline is fabricated; `evals/baseline.json` is absent until an operator runs
  `evals/judge_trigger_evals.py --record`.

## Out of scope

Goals `0002`–`0007`, operator-installed skill roots, cloud/decision endpoints, and changing existing
skill behavior beyond the visibility flags/manifests/revisions required by Goal 0001.
