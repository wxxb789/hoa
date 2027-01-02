---
name: gdd-pr-land
disable-model-invocation: true
description: >-
  Land one pull request at its exact head: a mechanical merge verdict (CI, machine-review
  evidence, base currency, threads, local gates), hash-bound review evidence, PR status and check
  watching, a serial landing queue with a post-land hook, and a restack that rebases a PR branch
  and redoes its version and revision bookkeeping. The gdd skill calls it at its merge phase; it
  works on any GitHub PR. Not for writing or fixing the change.
metadata:
  revision: "4"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "exact-head PR merge verdict, review evidence, check watching, serial landing queue and branch restack"
  summary_zh: "按确切 head 给出 PR 合并裁决、评审证据、检查观察、串行合入队列与分支 restack"
  kind: "mechanism"
  produces: "merge-verdict"
---

# Land a pull request at its exact head

A mechanism: it reports verdicts, evidence and queue state, and does not decide what to fix. The
caller keeps merge authority.

## Rules before any command

- No merge without `pr-merge-check.py` exit 0 for the head the local gates ran on, and every merge is
  pinned to that full SHA with `--match-head-commit`.
- A red base branch stops the line: merge nothing and do not drain the queue.
- Review evidence is complete and names the exact head. Never edit, restamp or hand-write a report
  to make it pass.
- `--auto`, `land-queue.py drain` and `restack.py --push` change the remote. Run them only with the
  caller's authorization to merge or push.

## Commands

Run each with `uv run <skill>/scripts/<name>`, where `<skill>` is this package's directory.

| Need | Command | Detail |
|---|---|---|
| merge verdict | `pr-merge-check.py <pr> --repo <path> --verified-head <sha> --gates-rc <rc> [--auto] [--json]` | [merge gate](references/merge-gate.md) |
| review evidence | `review-receipt.py`, `review-evidence.py` | [model-pinned review loop](references/bot-review-loop.md) |
| PR snapshot, CI wait | `pr-status.py <owner/repo#N>`, `watch-pr-checks.py <pr>` | [merge gate](references/merge-gate.md#status-and-check-watching) |
| several PRs, one base | `land-queue.py enqueue`, `status`, `drain` | [landing queue](references/landing-queue.md) |
| branch behind its base | `restack.py <worktree> [--push]` | [restack](references/restack.md) |

**Verdict contract.** `pr-merge-check.py` exits 0 with `MERGE-OK` or `MERGE-QUEUED`, 1 with
`BLOCKED`, and 2 on a usage, `gh` or git error. `--json` prints one object with `verdict`, `reasons`
and the facts behind each clause; treat a missing or malformed object as no verdict.

## Configuration

All keys are operator-only: a flag, then the environment, then the `[gdd]` section of the user
`hoa/skills.*` ([references/configuration.md](references/configuration.md)). A repository cannot
set them.

| Variable | Resolves | Default |
|---|---|---|
| `GDD_BOT_REVIEW_AUTHORS` | review-bot logins whose exact-head review counts as machine review ([review-bot evidence](references/bot-review-loop.md#review-bot-evidence)) | none (bot source off) |
| `GDD_GATES` | JSON array of local gate commands for `land-queue.py` and `restack.py` (`--gate`) | none |
| `GDD_LAND_QUEUE` | landing queue file (`--queue`) | `${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/land-queue.json` |
| `GDD_POST_LAND` | command the queue runs after a confirmed merge (`--post-land`) | `gdd.py close` of the `gdd` package beside this one; nothing without it |
| `GDD_BASE_BRANCH` | base branch `restack.py` rebases onto (`--base`) | remote `HEAD`, else `main` |
| `GDD_GENERATORS` | JSON array of commands `restack.py` regenerates with (`--generate`) | the tracked `.harness/generate_*.py` |
| `GDD_SHIPPED_PATHS` | JSON array of pathspecs whose change raises `project.version` (`--shipped`) | `SHIPPED_PATHS` in `.harness/version.py` |
| `GDD_UNION_PATHS` | JSON array of files whose conflicts keep both sides (`--union`) | `["CHANGELOG.md"]` |
| `GH_BIN`, `WATCH_POLL_SECONDS` | `gh` executable and poll spacing of `watch-pr-checks.py` (environment only) | `gh`, `30` |

Commands use POSIX quoting and forward slashes on every OS and run without a shell. Only when a
script command fails, read [references/troubleshooting.md](references/troubleshooting.md).
