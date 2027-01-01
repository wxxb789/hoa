# Restack a pull request branch

When the base moves, the branch's rebase conflicts in version bookkeeping and its bumps are stale.
`restack.py` rebases and redoes them:

```bash
uv run <skill>/scripts/restack.py <worktree> --gate "<gate command>" [--push]
```

It needs a git that has `--attr-source` and a clean worktree on a branch other than the base. Do not edit the
worktree while it runs. It runs the branch's generators and your gates, so restack only a branch you
would build locally.

1. Fetch, then rebase onto `<remote>/<base>` with rerere off, so a recorded resolution cannot
   replay a stale version, and with merge attributes read from the base.
2. Resolve only bookkeeping conflicts:
   - a union file (`CHANGELOG.md`) keeps both sides, the base's first;
   - `pyproject.toml`, `uv.lock` and `SKILL.md` are merged again with the version or
     `metadata.revision` made equal on every side, so only that field can be the difference;
   - any other file takes the base's side only if a generator, run without the file, rebuilds
     exactly what it wrote with it.
3. Raise `project.version` to the base's patch + 1 when the branch changes a shipped path or the
   version itself (a larger step the branch chose stays), in `pyproject.toml` and the root package of
   `uv.lock`. Raise each changed skill's `metadata.revision` to the base's + 1. New skills keep
   theirs.
4. Regenerate, commit `chore(release): restack onto <base>` (amended on reruns), run the gates with
   `GITHUB_EVENT_NAME=pull_request`, `PR_BASE_SHA` and `PR_HEAD_SHA`, and with `--push` push with
   `--force-with-lease --force-if-includes` to the remote branch of the same name.

The versions it knows are `pyproject.toml`'s `project.version` (with `uv.lock`) and each
skill's `metadata.revision`. What a repository does not have is skipped: without generators, shipped paths, a project version
or skills, it only rebases. With `uv.lock` present, discovered generators run in the locked project
environment (`uv run --locked`); set `GDD_GENERATORS` to run them another way.

| Exit | Meaning |
|---|---|
| 0 | restacked (and pushed, with `--push`) |
| 1 | refused, conflicting, or a generator, gate or push failed; the message names the path or command |
| 2 | usage, configuration or file error |

A branch whose changes the base already holds is refused: there is nothing to release. Where the
base moved a submodule, the checkout is stale after the rebase: gates do not run against it, so run
`git submodule update` and run restack again.

`--json` prints one object: `verdict` (`RESTACKED` or `REFUSED`), `reason` (`precondition`,
`merge-commit`, `conflict`, `rebase`, `version`, `command`, `generator`, `gate`, `push`, `git` or
`config`), `paths`, `branch`, `base`, `head` (set once the branch has moved), `version`, `revisions`
and `pushed`. Generator and gate output then goes to stderr.

A conflict, a generator failure or a merge commit carrying its own changes leaves the branch and
worktree as they were; resolve by hand and run it again. Untracked files a generator left behind are
named, not deleted. A gate or push failure leaves the branch restacked and not pushed. Conflicts
are never resolved by rerunning with weaker rules.

A restacked head is a new head: rerun the review and the [merge gate](merge-gate.md) on it.
