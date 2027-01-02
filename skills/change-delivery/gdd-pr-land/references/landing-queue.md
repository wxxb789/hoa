# Serial landing queue

More than one active lane makes the landing queue the default, not an option: PRs ready to land
against the same base go through `uv run <skill>/scripts/land-queue.py` (`enqueue`, `status`,
`drain [--once] [--dry-run] [--auto]`) instead of racing parallel merges.

- `enqueue` validates preconditions up front (`--worktree` matches a registered root in
  `git worktree list --porcelain`, review report is non-empty and free of raw `\uXXXX` escapes,
  `model`/`provider`, full 40-hex `--reviewed-head`, and explicit `--findings true|false` plus
  `--blocking-findings true|false` when a report is attached, plus `--gate` / `GDD_GATES` or
  pre-verified `--gates-rc` bound to `--verified-head` — silent `HEAD` inference is forbidden).
  `--goal` is the caller's own name for the change; the queue only records it and passes it on.
- `drain` catches up a behind PR onto `origin/<base>` only when the PR's own non-blank diff lines
  per touched file remain identical, refuses to stamp an attached report onto a moved HEAD
  (marking `manual` for fresh review), runs the configured local gates on the final HEAD (never
  fabricating `--gates-rc 0`, caching passing receipts per `(head_sha, gate_config_hash, context)`
  so CI poll retries do not re-run gates on the same head), verifies `pr-merge-check.py --json`
  (failing closed unless exit 0 AND a valid JSON verdict `MERGE-OK`/`MERGE-QUEUED` are returned),
  squash-merges pinned to the verified head, and runs the [post-land step](#post-land-hook). On
  merge error or catch-up diff mismatch, it re-queries `gh pr view --json state,mergeCommit` with
  bounded backoff. Under `--auto`, `queued_auto` entries poll live PR state to confirm `MERGED`.
  `--dry-run` skips remote/worktree mutations (`catchup_worktree`, comments, merges, and queue
  writes) while still executing local read-only gate and merge-check probes; queue updates are
  lock-serialized and reconciled against the latest queue file.
- Only genuine `checks pending` holds the lane exclusively after 3 attempts (bounded by
  `--no-progress-deadline`, which resets whenever `HEAD` changes and releases the lane hold without
  false-blocking long CI); `no checks` and `base behind` (and pure retryable combinations) stay
  retryable without claiming the starvation lock, with a one-pass grace for `no checks` right after
  a `HEAD` change. Hard-blocked PRs increment `blocked_attempts` without resetting and escalate to
  `blocked` after 3 attempts.

## Post-land hook

After GitHub confirms `MERGED`, the queue runs one command in the entry's worktree as

```text
<command> --repo <worktree> --goal <goal> --pr <N> --head <full-sha>
```

and only then removes the merged branch and linked worktree. The command is the first that exists:

1. The operator's hook: `--post-land "<command>"` at `enqueue`, else `GDD_POST_LAND`. The value at
   `enqueue` is stored with the entry; an entry without one looks it up again when it lands. Give it
   absolute paths. The hook is operator-only: a repository cannot set it.
2. `gdd.py close` of the `gdd` package installed beside this one, which records the landing in gdd's
   ledger. This default alone also gets `--base <sha>`: the merge base of the head and the entry's
   `refs/remotes/<remote>/<base_branch>`. A hook replaces it.
3. Neither: nothing runs, the entry lands and its line says `(no post-land hook; gdd not found)`.

A command that fails, cannot start or cannot be parsed leaves the entry `close_pending`: later
passes retry that command only, never the merge, bounded by `--max-blocked-attempts` and then
`failed`.
