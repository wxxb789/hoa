# Phase 7 — durable state (what makes the next session possible)

Every stage ends with one ledger row. This is the operator's job, not the agent's:

```text
uv run scripts/delivery-state.py append --repo <path> --goal <id> --stage <stage> [--base SHA] [--head SHA] [--pr N] [--gates "test rc=0"] [--rounds-review N] [--findings "real=3 rej=1"] [--next <stage>] [--note "…"]
uv run scripts/delivery-state.py show --repo <path> --goal <id>
uv run scripts/gdd.py close --repo <path> --goal <id> --pr <N>
```

A stage that was deliberately skipped still gets a completion row — same `--base` and `--head` as the
increment, `--next review`, and a note starting `exit=not-run skipped: <reason>`. Set all three:
`append` defaults them to missing and `show` can only print what was stored.

`gdd.py commit` appends one `commit` row for each attempt after resolving the repository, including
`--no-push` stage commits. The note starts with `exit=<n> code=<ERROR_CODE|ok>` and records the head,
scope hash and push outcome. The gates column records the commands run and their exit codes. The
`exit=` prefix marks a completion, not a dispatch round.

Every `gdd.py stage` dispatch records `run=<run_name>` in `note` (with or without a run plan) so
`delivery-state.py show` can still resolve `last_run` if `lineage.json` is absent, and public PR
bodies can carry optional `goal` + `scope_sha` correlation metadata without exposing local paths.

`gdd.py stage` counts the rows for this repo+goal+stage before dispatching and refuses the third
`implement`, `simplify` or `review` run; `--over-budget` is the explicit override, and every dispatch
writes its `rounds_simplify` / `rounds_review` value so the next session can read the count instead of
guessing it. A round cap that lives only in prose is not a cap.

The `close` row is not optional bookkeeping: without it the ledger's newest row for a shipped goal stays
`fix`, and the next session reads a merged increment as unfinished. Write it in the same breath as the
merge, not from memory later.

`show` prints the latest row, the stage history, live git/PR facts (including whether the branch is
**behind** `origin/main`, which the ahead-count alone cannot show), and rewrites
`<task_root>/<date>/<repo>-<goal>/state.md`. A new session resumes with `show` + `git status` +
`git log origin/main..HEAD` — three commands, no archaeology through prompt files.

A run whose runner and agent died is finalized as failed (`stale_recovered`) by the next `status`/`list`/`result`;
a `state.json` stuck at `running` is not evidence of a live run — read the `finalized` marker or the
`stale_recovered` flag.

A run that did not finish cleanly is reconciled by the operator, not resumed on the runner's advice:
record one `blocked` row carrying the archived result, the outer handle,
the recorded base and observed HEAD, and the recovery path when one exists. Inspect
and inventory partial writes before any recovery, and keep the original pre-dispatch scope
snapshot as the baseline. Do not auto-resume, force-dispatch, or advance
to verify from such a row. Read-only reconciliation does not spend a round; a further attempt is a new
`gdd.py stage` dispatch that spends a round (or `--over-budget` with the owner's approval).

### Managed resume

When the further attempt should continue the run instead of starting over, dispatch the same stage with
`--resume-run <run>` (the `run=` name in the ledger) and the stage's usual arguments, such as
`--findings`. It resumes the run's Host session in the same worktree, keeps its route, model, thinking
and profile (`--model`, `--thinking` and `--profile` override them), puts
[`resume.md`](../stage-templates/resume.md) and the uncommitted paths in front of the stage prompt,
records `resume_run=<run>` in the ledger and `lineage.json`, and spends a round. Only the latest
attempt can be resumed. An authoring stage accepts the dirt since the goal's baseline and a contract the
run had already completed; a path that was dirty before the baseline and changed since still stops it.
Without a baseline any dirt stops it: check that it is all the run's own work, then pass `--force`.

It launches nothing, prints `{"code", "run", "detail"}` and exits 3 when:

| `code` | Meaning |
|---|---|
| `unknown_run` | no run of that name records a state |
| `not_owned` | the ledger or `lineage.json` gives the run to another goal or stage |
| `unreadable_lineage` | `lineage.json` exists and is not a JSON object |
| `already_resumed` | a later dispatch continued it; resume that one |
| `superseded` | a later dispatch of this stage or of an authoring stage, or a `gates`, `pr`, `babysit`, `merge` or `done` row, follows it |
| `other_worktree` | it ran in another worktree |
| `external_owner` | an orchestrator adapter owns it |
| `not_resumable_state` | it is not `failed`, `killed` or `stale` |
| `agent_alive` | its agent process still runs; kill it first |
| `no_session` | no session id was recorded |
| `route_mismatch` | `--agent` names another route |
| `route_without_resume` | its route is not installed or does not declare `resume=True` |
| `custom_launcher` | `--launcher` or `GDD_LAUNCHER` is not the bundled runner |

## Phase 8 — reset before the next increment

Fresh run (never resume a previous increment's session); verify the agent build is current;
delete merged local and remote branches; fork from freshly fetched `origin/main`; report the base SHA.

## Reporting mid-flight

One status line first (state + head SHA + what is running), then evidence bullets with paths, then the
next step — never a narrative of tool calls. Keep the task dir's `state.md` current per phase via
`delivery-state.py` and name the watcher job and log path so the operator can re-check without you.
Derive the answer from evidence (`show`, `git log --oneline -2`, `git status --short`,
`gh pr list --state all`), never from the run you remember: hours pass between turns while other runs
advance the repo, so a remembered status is stale by construction. When a round contradicts what you
said earlier, say what changed and why.

Answering a bare "how is it going?" mid-flight: read live state, never reconstruct from the
conversation. `delivery-state.py show` (or `gdd.py status`) for the stage and next action,
`gh pr list --state open` for unlanded reviews, `git branch -r` (anything but `main` = unlanded work),
and the launcher's run list for the running stage. Report three bullets — landed / in flight / waiting
on the operator — plus the next stage and who executes it; run the probes yourself rather than handing
the operator commands.

## Pitfalls this phase answers

- **A stale completion notification is not a new event.** Re-read live state, then continue.
- **A late completion notification is not news.** Read `state.json`, the ledger and the repo first; it
  usually describes work you already landed.
- **A stalled increment with no ledger row is the expensive failure.** Work sits in a dirty worktree
  and the next session cannot tell "not started" from "implemented, awaiting review".
- **On handover, inventory uncommitted work across *every* worktree** (`git worktree list`), not only the
  main clone, before deciding which stage to re-dispatch.
- **When a PR is `CONFLICTING`, GitHub dispatches no workflows** — an empty `gh pr checks` set is a
  merge conflict, not "CI has not run yet".
- **Don't start the next increment while the previous branch is unmerged** — the review range stops
  meaning anything.
