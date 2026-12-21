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
  [--json]`; `route --dest <skills-root> --prompt <text> [--host claude|omp|pi|codex] [--json]`;
  `propose` / `validate` use `--file <proposal.json> [--dest <root>] [--name <slug>]`; `apply`
  repeats those flags and requires `--apply` to write.
- **Manifest:** `<skill>/.hoa-skill-manifest.json` (`schema_version: hoa.personal-skill.v1`) tracks
  `base_refs`, user preferences/triggers, block ownership + sha256, snapshots, proposal adoptions,
  and recurrence counts.
- **Ownership markers:** `<!-- hoa:block:begin <id> owner=user|managed sha256=<hex> -->` body
  `<!-- hoa:block:end <id> -->`; user edits are preserved and rolled forward, managed edits require
  `--adopt` when their hash differs from the manifest.
- **Proposal schema:** exact `hoa.proposal.v1` fixture in `tests/hoa_cli/fixtures/`; `weakens_gate`
  is rejected unless boolean `false`; borrowed blocks are rejected in `proposed_markdown`.
- **Visibility:** exactly five curated skills stay model-visible; all others carry
  `disable-model-invocation: true` plus `agents/openai.yaml` with
  `policy.allow_implicit_invocation: false`. `index.md`/`index.zh-CN.md` add a Visibility column.

## Edge-case semantics

- **Discover copies, never mutates source.** Enabling a skill copies its flat closure to the
  destination and un-hides only the enabled skill (flag removed, Codex policy set to `true`);
  dependency closure stays hidden unless also enabled. Source files are byte-identical after.
- **Closure checks are lexical and physical.** `discover_skill_dirs` follows directory links so a
  linked skill is checked; lexical and physical `../<sibling>/SKILL.md` resolutions must both exist
  and hold identical content; mismatches report both paths. Self-references are cycles.
- **Snapshots store pre-change state.** `update --apply` and `proposal apply` snapshot tracked files
  and manifest state before writing; rollback restores byte-identical files, manifest fields, and
  removes the consumed snapshot directory. Re-running an unchanged update is a no-op (no snapshot,
  no write).
- **Block collision controls.** `propose` appends after preserved ownership blocks when the target
  section contains them; overwriting a user-edited block without `--adopt` fails closed with the
  exact block id and path. `apply` without `--apply` prints the diff and fails without writing.
- **Trigger validation.** Positive prompts must match terms extracted from description,
  `Triggers`/`When to Use` sections, and `proposed_markdown`; hard negatives must not match either.

## Evidence plan

- `tests/hoa_cli/test_personal.py` covers every Done-when clause through the CLI entrypoint and
  independent checks (PyYAML frontmatter, repo harness checkers on a temp copy, byte comparisons,
  hashes, independent fixture JSON).
- Baseline footprint captured before edits (36 visible skills / 10,013 description chars / 56
  trigger cases); final footprint and gate results are recorded in the evidence file.
- Full gate: `uv run --locked python .harness/check.py` (default `core` + `evals`; verified with
  the repository venv Python on Windows).
- No live judge baseline is fabricated; `evals/baseline.json` is absent until an operator runs
  `evals/judge_trigger_evals.py --record`.

## Out of scope

Goals `0002`–`0007`, operator-installed skill roots, cloud/decision endpoints, and changing existing
skill behavior beyond the visibility flags/manifests/revisions required by Goal 0001.
