# Stage slots

Bind your own skill to a gdd stage. A binding only adds: `gdd.py stage` renders the stage template
as usual and appends each bound skill's `SKILL.md` after it. The stage contract (the exact
`base..head` range, report-only or write mode, gates, the stage result) stays in the prompt and, like
the run plan's owner notes, wins wherever a skill disagrees. Gates, commit, push, PR and merge are not slots: no skill replaces them.

## Slots

| Slot | Where its skill runs | Value |
|---|---|---|
| `implement`, `simplify`, `apply`, `review`, `fix` | that stage | one skill name |
| `land-fix` | a fix for a refused merge (`gdd.py stage --stage fix --land`); when unbound, such a run takes the `fix` skill. `--land` changes no round accounting | one skill name |
| `pre_review` | the review run, before its own review | a list of skill names |
| `pre_seal` | the end of every `review` and `fix` run: either can be the last run before a seal | a list of skill names |

A rebase alone re-seals without an agent run, so no hook runs for it.

## Bind a skill

Bindings are operator-only: repository `.hoa/skills.*` cannot bind a slot.

```toml
# ${XDG_CONFIG_HOME:-~/.config}/hoa/skills.toml
[gdd.stages]
review = "my-repo-review"
pre_seal = ["my-security-scan"]
```

Layers, lowest first:

1. user config `[gdd.stages]`, or `stages` as a JSON string (a YAML file takes only the string form,
   and so does a config shared with an older installed hoa skill or CLI, which refuses the table);
2. `GDD_STAGES`, a JSON object;
3. `stages` in the [run plan](phases/01-branch-dispatch.md#run-plan);
4. `gdd.py stage --bind SLOT=SKILL` (repeatable).

A higher layer replaces a stage slot's skill and adds to a hook's list. No layer can empty a slot.
Put a check that must always run in a hook, which no layer can drop.

A skill is installed when `<name>/SKILL.md` exists, flat or one category folder deep, under one of
these roots or its parent: `GDD_SKILLS_ROOT` (default: the folder that holds gdd), `~/.agents/skills`,
`~/.omp/agent/skills`. Link or copy a skill kept elsewhere, such as one another plugin ships, into
one of these roots.

## Refusals

`gdd.py setup` and `gdd.py stage` check every binding before they write or launch anything. An
unknown slot, a value of the wrong shape (`false`, `""` and `[]` included), a skill that is not
installed or not readable, a `stages` string that is not a JSON object or names a key twice, and
`stages` set both as a table and as a string refuse with exit 3 and one JSON object on stderr: `failure`
(`contract_invalid`), `key`, `reason`, `detail` and `source`. Three cases are refused like any other
setting, with exit 2 and a message that names the key or file: a wrong `stages` table inside a run
plan, a binding in repository config, and a config file that does not parse. Code that needs the same verdict
calls `goal_slots` in `scripts/gdd_slots.py`.

The `omp`, `copilot` and `opencode` routes pass the prompt as one command-line argument, which the OS
caps (Windows: 32,767 characters; Linux: 128 KiB): a longer prompt fails at launch. Bind a smaller
skill there, or use another route.

## Write a slot skill

A slot skill gets what the stage prompt carries:

- the goal id, and in `implement`, `simplify` and `review` runs its contract file;
- the repository worktree it runs in;
- the base and head commits;
- in `apply` and `fix` runs, the findings file, which is how the prior stage's result reaches them.

The run must still end with a valid stage result: one fenced `json` block that matches
[`stage-result.schema.json`](stage-result.schema.json), with the run's own `stage` (`fix` for a
refused-merge fix). A hook skill reports through that result, not a format of its own. Keep to the
stage's mode: a skill bound to a report-only stage edits, commits and pushes nothing. Bundled files
resolve from the skill folder, which the prompt names as `dir`.

The `omp` route runs a stage with `--no-skills`: a slot skill that invokes another skill needs that
one passed with `--skill` or `GDD_OMP_STAGE_SKILLS`.
