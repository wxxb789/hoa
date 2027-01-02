# Phase 6 — merge gate (mechanical, not remembered)

Open `SKILL.md` in the `gdd-pr-land` folder beside gdd's folder and follow it. Its verdict,
exact-head pin and red-main rule are the ones in the phase table of `SKILL.md`. Do not call the Skill
tool for it. The package is gdd's flat sibling: `<gdd-skill>/../gdd-pr-land`.

```bash
uv run <gdd-skill>/../gdd-pr-land/scripts/pr-merge-check.py <pr> --repo <path> --verified-head <sha> --gates-rc <rc> --auto
```

1. **Review lane.** For a pinned-model review follow
   `../../../gdd-pr-land/references/bot-review-loop.md` (relative to this file). The profile names
   the reviewer, or `none`.
2. **Merge-time version precondition.** After the rebase, run the gate the project **profile**
   declares for merge time. A repo whose profile declares none skips it: it is not generic protocol.
3. **More than one active lane:** land through `gdd-pr-land`'s `land-queue.py`. After a confirmed
   merge it records gdd's ledger close itself (`gdd.py close`). A configured post-land hook
   (`--post-land` at `enqueue`, or `GDD_POST_LAND`) replaces that close, so a hook that must keep
   the ledger runs `gdd.py close` itself.
4. **Base moved:** `gdd-pr-land`'s `restack.py` rebases the PR worktree and redoes its bumps; the
   new head needs new review and gates.

## Ledger and reset

On `MERGE-QUEUED`, record the PR, full verified head, and target branch in the ledger before waiting:

```bash
uv run scripts/delivery-state.py append --repo <path> --goal <id> --stage merge --head <full-sha> --pr <N> --next merge --note "merge queued; base=<target-branch>"
```

Keep the ledger at `merge queued` while the PR remains open with auto-merge enabled. On resume,
read the live state before doing anything else; do not resubmit a pending request or run a second
CI waiter. A failed required check blocks the goal: disable auto-merge, record it in the ledger, and
fix forward.

Once GitHub reports `MERGED` for the verified head, record the `mergeCommit.oid` and the ledger
close per Phase 7. Only then reset from the updated main, stopping on any failure:

```bash
git fetch --prune
git checkout -q main
git pull -q --ff-only
git checkout -q -b feat/<next-goal-slug>
```

**Done** is merged *and* the next goal branched off the merged head — an open PR is not done.
