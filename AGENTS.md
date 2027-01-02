# hoa — Project Agent Instructions

## Portability — configuration, not hard-coding

Every skill in the curated `skills/` catalog runs on someone else's machine. A change born in one
working environment is portable only when each environment-specific value can be supplied from
outside it.

- **No literals for environment.** No home paths, personal or assistant names, repository/bot/channel
  ids, model ids, hostnames or host sizing in a skill's behaviour. Resolution order: CLI flag → env
  var → `<repo>/.hoa/skills.*` (optional) → `${XDG_CONFIG_HOME:-~/.config}/hoa/skills.*` → default.
- **Skills may read the operator's configuration, and should.** That is the preferred mechanism, not
  a workaround: let an env var override one key, and read user config under
  `${XDG_CONFIG_HOME:-~/.config}/hoa/` — one consolidated `skills.toml` (preferred; also `.json`,
  `.yaml`, `.yml`) with a section per skill (`[gdd]`, `[spin-breaker]`, `[rubric-judge]`), plus
  `workspace.{toml,json,yaml,yml}` and `decision.{toml,json,yaml,yml}`. Multiple formats for the
  same stem in the same directory fail fast with `ConfigError`. Repo-level metadata lives under
  `<repo>/.hoa/` (`.hoa/hygiene-allow`, optional `.hoa/skills.{toml,json,yaml,yml}` for safe
  non-executable, repo-contained layout keys on a strict fail-closed allowlist — `goal_glob` for
  `gdd`, `parking_bundle` for `spin-breaker`; every other key is operator-only and rejected with
  `ConfigError`). Runtime state defaults under
  `${XDG_STATE_HOME:-~/.local/state}/hoa/` (e.g. `hoa/gdd/`). Zero `~/.config/<skill>/config.yaml`
  or `.hoa-hygiene-allow` shims. Document every key and its default inside the skill.
- **Prefer the capability to the tool.** When a step needs a launcher, a review bot or a scheduler,
  state the contract it must satisfy and ship one reference adapter; another install substitutes its
  own.
- **Per-project or per-install detail goes in a profile or overlay file**, never in the protocol body.
- **Promotion is a review gate, not a copy.** Take the method, then walk every new literal path, id
  and model: demote each to configuration, keep the defaults honest, and re-run the skill's own
  acceptance commands before opening the PR. A skill that only works here is not ready.

## Privacy red line — the whole repository

This repository is public, so no personal data may sit anywhere in it — not only inside `skills/`:
host user names, absolute home paths, personal handles or account IDs, e-mail addresses, phone
numbers, channel or bot snowflakes, model IDs, private repository names, employer or work-project
identifiers.

- **Desensitize every arrival, new or edited.** A skill that enters or is updated here gets the same
  review as a port (`hoa-skill-port`): each environment-specific or personal value becomes
  configuration — CLI flag → environment variable → config file → documented default — with the
  default stated inside the skill. An edit to an existing skill is the easiest way for a literal to
  slip back in.
- **Fixtures and worked examples may use invented identities** — the reserved `example.*` domains,
  invented user names, documented-reserved paths. Finding those is not a leak: sharpen the scan,
  never rewrite the fixture.
- **Know what CI covers.** `.harness/checks/check_public_privacy.py` scans tracked public files (plus
  introduced blobs on PRs) for private keys, tokens, corporate feeds, home paths, emails, and
  private IPs. Fixed-signature scans cannot catch private model IDs or repo names, so still review
  those manually before opening a PR.

## Engineering restraint

Use [native validation evidence](.harness/shared/native-validation.md) when authoring or migrating any
guard, checker, verification step, or lint rule.

Scripts and tests follow one bar: default to deletion. Keep a gate, check, or abstraction only when
removing it risks real, irreversible harm, or after the same pain has hit three times.

- Record verified dead-code candidates and dated maintenance tasks in [TODO.md](TODO.md).
- Stdlib first; no single-caller wrapper layers, custom verification envelopes, or lockfile ceremony
  on zero-dependency code. Diagnostics name the exact offending key, path, or value.
- **Type hints are the design model.** Annotate every Python function (Ruff `ANN`). Express domain
  shapes as dataclasses, `TypedDict`, `Literal`, enums, or `NewType`, and parse external JSON into
  them at the boundary instead of passing `dict[str, Any]` around. A type that is hard to write
  is a design smell: fix the shape. Files listed under `[lint.per-file-ignores]` in `ruff.toml`
  are annotation debt; annotate one and delete its line, never add one. `ty` checks the types
  (`type-check`); `.harness/ty-baseline.json` holds its existing errors and only shrinks.
- **C++ Zero-Overhead Principle.** HOA may offer rich capabilities, but any feature unused in a
  user's workflow must incur zero runtime cost, zero extra prompt/context tokens, and zero
  output-schema noise — keep optional analyses, telemetry, and runtime-specific extensions strictly
  opt-in so users pay only for what they enable.
- Tests target public contracts and CLI behaviour, not private functions. No tests that pin prose.
- No mutation harnesses or self-tests of test infrastructure unless they clear the irreversible-harm bar.
  The gdd merge-gate mutation harness clears it: a fail-open merge gate means an irreversible merge.
- New Python tests are `test_*.py` unittest or pytest files; `python -m pytest` collects them with no
  registration. Run the unified repo gate with `uv run --locked python .harness/check.py`; locally it
  runs only what changed, `--full` (and CI) runs everything (see [`.harness/README.md`](.harness/README.md)).

## Changesets and releases

Never edit `project.version`, `metadata.revision`, or a CHANGELOG version heading in a PR. A PR that
touches a shipped path (`skills/`, the plugin manifest folders, root `package.json`) adds
`changes/<slug>.md`: a first line `<patch|minor|major>: <changed skills>`, then the changelog text.
A manually started release consumes the fragments ([runbook](.harness/README.md#releasing),
[policy](docs/contributing.md#revisions-and-bilingual-policy)).

## Composition contracts

These contracts bind the curated catalog in `skills/`. Skills are grouped into six functional
categories — `change-delivery`, `repo-engineering`, `verification`, `research-writing`,
`practice-reflection`, `agent-equipment` — at `skills/<category>/<name>/`;
[`rules/skill-categories.md`](rules/skill-categories.md) holds each membership test and the
tie-break order. A category is also a plugin pack and an install path, but installed skill
directories stay flat at `<skills-root>/<name>/`, and a skill's name is its global identity across
categories.

Skills declare their role and artifacts in `metadata` as comma-separated strings:

- `kind`: one of four roles. `controller` routes a chain and produces only `chain-plan`; `stage` is
  one phase of a chain and is invoked by its controller; `mechanism` is invoked only by another skill
  and is never a routing target; `entry` is directly routable from a user request. Every skill
  declares a kind, and CI rejects a skill that does not.
- `consumes` / `produces`: artifact names; declaring either requires `kind`.

A mechanism is never a routing target, so it must not appear in `must_pick` in
`evals/trigger-cases.json` (it may be a distractor). A controller routes and produces only
`chain-plan`. Every consumed artifact must be produced by exactly one skill, or registered under
`external:`/`shared:` in `.harness/contract_graph_registry.yaml`; duplicate producers are errors
unless listed under `shared:`. Every produced artifact must be consumed by some skill or listed under
`terminal:` in that registry with a one-line reason (`R9`); `external:` artifacts are exempt. CI
enforces the graph via `uv run --locked python .harness/check.py`.

**Visibility.** Every curated skill ships hidden; that is the catalog default, not a rule of
`kind`. A hidden skill (not advertised to the model, still user-invocable) sets
`disable-model-invocation: true` and ships `agents/openai.yaml` with
`allow_implicit_invocation: false` for Codex; hiding is a per-skill choice, never implied by `kind`,
and never an authorization gate. A hidden skill must not appear in `must_pick`. A parent chains to
a sibling child in its own category by a Read link, one level deep, and keeps must-hold rules itself.
Every curated package declares `skill-dependencies.toml`, including explicit empty leaves.
Installation preserves the declared closure (packages are flat siblings). CI enforces the
flag/sidecar pair (`check_frontmatter.py`), hidden-not-`must_pick` (`R10`), and dependencies
(`check_skill_links.py`). `npx skills` has no dependency concept, so closure is delivered by the
generated `npx skills add` commands in `index.md` and retired names by its generated
`npx skills remove` line (`generate_index.py --check` keeps both current); hoa-skill-audit
diagnoses an installed set on a machine. Binding detail:
[`rules/skill-composition.md`](rules/skill-composition.md) and
[`rules/cross-platform-skills.md`](rules/cross-platform-skills.md).

**Naming.** A name is a global kebab-case identity, equal to its directory in any category, and
never carries its category. A family uses `<family>-<object>-<verb>` with one meaning per verb;
`hoa-` is only for the skill-library family: skills that act on skills or on the owner's usage
history. A prefix never decides a category. A rename goes through `.harness/retired_skills.toml` in
the same change; a category move keeps the name, creates no retired entry, and leaves the revision
alone unless the package is also edited, but it changes the skill's pack, so it needs a changeset.
Binding detail:
[`rules/skill-naming.md`](rules/skill-naming.md).

## External references

External references moved to
[`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills) (a curated `catalog.yaml`
manifest + `scripts/sync.py` clone/pin-sync repo with zero git submodules). Before brainstorming,
researching, or porting a pattern from an upstream listed there, clone the target repo via
`scripts/sync.py clone <name>` inside a `wxxb789/awesome-skills` checkout (into `.repos/<name>`)
or read upstream directly rather than recalling it.
Curated external skill dependencies installed alongside HOA live in `catalog/external-skills.yaml`
and are managed via `hoa deps list|status|install`.

## Generated Artifacts Output

Write all generated HTML reports, dashboards, screenshots, and backing assets into a self-contained
bundle subfolder under the configured `artifacts_dir` resolved by `.harness/shared/workspace_paths.py`
(default: `${XDG_CACHE_HOME:-~/.cache}/hoa/scratch/{repo}/{slug}/artifacts`, outside the git
working tree) — never in repo root, source directories, or repo-internal `.tmp-artifacts/`. Read
[`docs/generated-artifacts.md`](docs/generated-artifacts.md) and
[`docs/development-paradigm.md`](docs/development-paradigm.md) for the full 4-way path taxonomy
(`temp` / `scratch` / `worktree` / `state`) and hygiene rules.
