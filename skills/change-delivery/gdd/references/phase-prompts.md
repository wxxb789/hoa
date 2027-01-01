# Stage prompt variables

Prompt text lives in `references/stage-templates/<stage>.md` — **that is the only copy.** `gdd.py`
renders a template with the variables below, refuses to emit a template with an unresolved `${…}`,
archives the rendered prompt under `<task_root>/<date>/<repo>-<goal>/prompts/`, and launches it.

Do not paste prompt bodies into this file, a profile, or a chat message: a second copy is how the
last generation of prompts drifted from the transport it was written for.

## Templates

| Stage | Template | Dispatches an agent | Notes |
|---|---|---|---|
| implement | `implement.md` | yes | full contract + gates + goal-close ritual |
| simplify | `simplify.md` | yes | report only, standalone mode |
| apply | `apply.md` | yes | needs `--findings FILE` (accepted/rejected table) |
| review | `review.md` | yes | report only; start after apply or a recorded skip |
| fix | `fix.md` | yes | needs `--findings FILE` |
| verify, gates, pr, babysit, merge | — | no | mechanical; the operator runs them |

`resume.md` is not a stage. With `--resume-run`, `gdd.py stage` renders it (`${REPO_PATH}`,
`${RESUMED_RUN}`, `${RESUMED_STATE}`), lists the uncommitted paths under it, and puts both in front of
the stage prompt.

## Variables

| Variable | Source |
|---|---|
| `${REPO_PATH}` | `git -C <repo> rev-parse --show-toplevel` |
| `${REPO_NAME}` | basename of the repo path |
| `${GOAL}` | `--goal` (e.g. `0041`) |
| `${GOAL_FILE}` | the profile's contract glob (`GDD_GOAL_GLOB`, default `docs/goals/*<goal>*.md`), else `-` |
| `${BASE_SHA}` | `--base`, default `git merge-base origin/main HEAD` |
| `${HEAD_SHA}` | `--head`, default `git rev-parse HEAD` |
| `${GATES}` | `--gates`, else commands from `GDD_GATES` (legacy plain-text environment value accepted for stage prompts), else `-` |
| `${FINDINGS_FILE}` | `--findings` (absolute path) |
| `${DATE}` | local date of dispatch |

When `GDD_WORKER_GUIDANCE_FILE` (or `--guidance-file`) is set, `gdd.py stage` validates that the
file exists and is readable, and injects a `Read first` pointer to its canonical path into
authoring prompts (`implement`, `apply`, `fix`). Relative paths in `GDD_WORKER_GUIDANCE_FILE`
resolve against the repo root (`--guidance-file` resolves against the caller's cwd). Read-only
stages (`review`, `simplify`) ignore ambient `GDD_WORKER_GUIDANCE_FILE` and reject explicit
`--guidance-file`. When unset, rendered prompts are unchanged.

A bound [stage slot](stage-slots.md) appends that skill's `SKILL.md` after the rendered template;
unbound slots leave the prompt unchanged. A fix for a refused merge is `gdd.py stage --stage fix
--land`, which applies the `land-fix` slot.

`${GATES}` is free-form text substituted verbatim, not a command object: when the repo supports it,
pass one runnable command with an explicit working directory through `--gates`; otherwise the worker
runs each gate as given.

## Findings files (apply / fix)

One row per finding, machine-readable enough to survive a re-read:

```text
1 | ACCEPT | src/Foo.cs:42   | duplicated fixture                       | …
2 | SKIP   | tests/Bar.cs:88 | pins contract clause 4; overlap is fine  | reason
```

`ACCEPT`/`FIX` rows must name the file and the change; `SKIP` rows must carry the reason, because a
silently dropped finding reopens in the next review round.

## Add a stage

Add the template file, add the stage to the `gdd.py` allow-list, and add one row to the table above.
Nothing else should need to change — if it does, the protocol is leaking into the tooling.
