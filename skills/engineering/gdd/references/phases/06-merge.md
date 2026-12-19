# Phase 6 — merge gate (mechanical, not remembered)

```bash
uv run <gdd-skill>/scripts/pr-merge-check.py <pr> --repo <path> --verified-head <sha> --gates-rc <rc> --auto [--marker TEXT]
```

Run the merge-time version precondition below first. Only pass `--auto` with merge authorization:
it can land immediately. Omit it for a read-only manual verdict. Exit 0 means `MERGE-QUEUED`
(request submitted) or `MERGE-OK` (manual gate passed); exit 1 blocks and exit 2 is an error.
`--verified-head` is the full SHA you actually ran
the gates on (usually `git rev-parse HEAD` in the worktree you verified), and `--gates-rc` without it
is `UNKNOWN`. A PR whose branch is not checked out reports `head not verified`, never a false mismatch;
a merged or draft PR reports `pr not open` / `pr is draft`. A repo with no machine-review lane reports
`marker: UNKNOWN` and stays blocked unless `--allow-no-machine-review` is passed explicitly, in which
case it prints `marker: none`. That opt-out applies only when no selected marker exists. Never merge
on any other basis:

1. For the manual path, every CI check green **on the head SHA** — unless the PR head tree has no
   `.github/workflows/*.yml|*.yaml` **and** zero registered workflows/check runs/statuses on that
   head SHA. Pass `--allow-no-checks` **only** after verifying that zero-workflow / zero-check state
   (confirmed by `checks: 0 total, 0 ok, 0 pending, 0 failing (no checks)` as the sole blocking
   reason, with `workflows: 0`, `checks: 0` recorded in the PR closeout note). Never pass
   `--allow-no-checks` to bypass pending or failing checks, or on a repo that *has* workflows but
   shows no checks on this head — those always stay blocked.
2. newest `machine-review-state:v1` evidence **from a trusted author** (repository `admin`,
   `maintain`, or `write` permission via GitHub collaborator check, or explicitly listed with
   `--allowed-review-authors`; untrusted commenters' marker comments — clean or malformed — are
   ignored and recorded in `--json`, while a 403/failed permission lookup fails closed with exit 2):
   `status: completed`, `has_any_findings: false`, **full 40-hex `commit_sha` exactly equal to
   that head**, nonempty operator-selected `model` and configured `provider`, full UTF-8 `report`,
   and matching `report_sha256`;
3. base-branch currency and mergeability: `mergeable != CONFLICTING`, `mergeStateStatus` not in
   `{DIRTY, CONFLICTING, BEHIND}`, and freshly fetched `origin/<baseRefName>` is an ancestor of
   `headRefOid` (pass `--allow-behind-base` only on repos that deliberately skip strict base
   currency; conflicts always block). When the base branch moves, rebase onto the latest base and
   re-verify gates, CI, and machine review on the new head;
4. unresolved review threads = 0;
5. local gate re-run recorded for this tree (no `--gates-rc` ⇒ `UNKNOWN` ⇒ blocked).

The manual gate requires structured output from `gh pr checks --json name,state,bucket`.
Upgrade gh if it cannot export these fields; the human table is never used as merge evidence.
Malformed JSON, a missing response, or a command error exits 2. A successful empty list or gh's
explicit zero-check result blocks as `no checks`; the CLI's `--allow-no-checks` is only for
repositories with no CI and never forgives pending or failed checks.

`--marker TEXT` changes only the token, not the required evidence schema. The newest malformed,
incomplete, stale, or hash-invalid marker blocks older clean evidence and cannot be overridden by
the no-review opt-out. Generate evidence from the actual completed report with
`uv run <gdd-skill>/scripts/review-evidence.py --report <file> --head <full-sha> --model <selected-model>
--provider <configured-provider> --findings false --output <comment-file>`; post via `--body-file`
and read back the exact comment before accepting it. Never turn a dirty report into a clean flag.

## Version precondition — after the rebase, before the merge

A version claim is only true for the main it was measured against. **After** any rebase onto
`origin/main` — never before it — run the gate the project **profile** declares for merge time:

```text
git fetch origin main
uv run --project . --locked python .harness/version.py check-revisions
```

A repo whose profile declares no merge-time version gate skips this step. It is not part of the
generic protocol: `version.py` exists in `hoa` only, and writing it as universal made every consumer
repo silently skip Phase 6.

A non-zero exit blocks the merge. The fetch comes first so a sibling PR that merged after your last
fetch cannot hide behind a stale `origin/main`. The fix is always a rebase onto `origin/main` plus
raising each `metadata.revision` the gate names above the rebased base.

## Submit and confirm landing

- **Auto:** The script reads `allow_auto_merge` on the target repo and confirms **both** required
  status checks **and** required review-thread resolution (`required_review_thread_resolution: true`
  in branch rulesets, or `required_conversation_resolution.enabled: true` in classic branch
  protection) on the actual PR base. If all three are confirmed, it delegates the CI clause to
  GitHub (required checks only) and still enforces items 2–4. After those pass, it runs
  `gh pr merge <N> --auto --squash --match-head-commit <sha>` with the full `headRefOid` read from
  GitHub by `gh pr view`, not a typed or abbreviated SHA. Branch deletion is left to the repository
  setting. If submission fails, stop and inspect the PR; never treat it as permission to merge
  manually.
- **Manual:** If capability is absent or unreadable, the same invocation runs the existing manual
  gate. On `MERGE-OK` (or the explicit no-CI exception above), recheck that
  `gh pr view <N> --json headRefOid` still equals the verified head, then run
  `gh pr merge <N> --squash --delete-branch --match-head-commit <full-sha>`.

### Single-query PR status snapshot (`scripts/pr-status.py`) & billing-blocked CI override

- **PR status snapshot:** Run `uv run <gdd-skill>/scripts/pr-status.py <owner/repo#N> [--table]`
  (or `--repo <owner/repo> --pr <N>`) for a single GraphQL read of PR state, `mergeable`,
  `headRefOid`, check-run/status rollup, and unresolved review threads. By default `comments` are
  not fetched and no bot fields are emitted (zero overhead); pass `--bot-login <login>` only when
  you also want to inspect a review bot's comment state / quota-limit notice.
- **Opt-in `--billing-blocked-local-verified`:** On the manual path of `pr-merge-check.py`, pass
  `--billing-blocked-local-verified` **only** when GitHub Actions rejects jobs before startup due
  to account billing or spending limits and local gates have already passed on that exact commit.
  It requires `--verified-head <40-hex>` matching `headRefOid`, `--gates-rc 0`, zero pending
  checks, zero non-passing `StatusContext` entries, exact count parity with failing check-runs, and
  structured GitHub API proof that every non-passing check-run on `head` belongs to
  `github-actions`, ran `<= 15s` with `runner_id in {None, 0}` and empty `steps`, and carries only
  platform annotations (`.github`/empty) with an explicit billing/spending-limit message. Any real
  test/code failure, `startup_failure`, pending run, or non-Actions failure stays blocked.

On `MERGE-QUEUED`, record the PR, full verified head, and target branch in the ledger before waiting:

```bash
uv run scripts/delivery-state.py append --repo <path> --goal <id> --stage merge --head <full-sha> --pr <N> --next merge --note "merge queued; base=<target-branch>"
gh pr view <N> --json state,baseRefName,headRefOid,mergeCommit,autoMergeRequest
```

Keep the ledger at `merge queued` while the PR remains open with auto-merge enabled. On resume,
read the live state before doing anything else; do not resubmit a pending request or run a second
CI waiter. While queued, read the check conclusions with `gh pr checks <N>`: GitHub does not merge
past a failed required check, and it does not report that as a failure either. A required check
that died on an infra step (<60 s, download/setup) gets `gh run rerun <run-id> --failed` once, and
the queue stays as is. Any other failed required check blocks the goal: disable auto-merge
(`gh pr merge <N> --disable-auto`), record it in the ledger, and fix forward as on the manual path. Do not push or retarget while queued: the match flag applies at submission, not as a
permanent lock. Disable auto-merge and verify it is off before changing the head or base. If the
queue disappears or head/base drifts, stop, disable any remaining auto-merge request, and
re-verify before proceeding.

On either path, require GitHub to report `MERGED`, confirm `headRefOid` still equals the verified
head and `baseRefName` still names the intended target, and record the `mergeCommit.oid` and the
ledger close per Phase 7. Only then reset from the updated main, stopping on any failure:

```bash
git fetch --prune
git checkout -q main
git pull -q --ff-only
git checkout -q -b feat/<next-goal-slug>
```

A PR that reads `MERGED` while `origin/main` still shows the old head means main had not been fetched,
not that the merge failed. **Done** is merged *and* the next goal branched off the merged head — an
open PR is not done.

Bounded CI watching (manual path): `uv run scripts/watch-pr-checks.py <PR> [max_reruns] [max_polls] [logfile]` waits for a
settled verdict — checks done *and* the PR `MERGEABLE CLEAN` at the head it started on — reruns only
jobs that died on an infra step (<60 s fail), and logs every poll. A download step failing in under a
minute is infra — `gh run rerun <run-id> --failed` first, then look at the code.

CI green does not run or finish the machine-review lane. Invoke the configured headless reviewer
with explicit provider/model flags; GPT-family endpoints require the configured Responses API route,
not Chat Completions. Do not change runtime configuration or substitute a model to obtain a verdict.
After every push/rebase, rerun review, generate full report evidence, and match the exact NEW head;
an old review can look finished while no longer applying. A running marker never passes, even if its
SHA matches. Recheck the head after review, after posting/readback, and immediately before merge.
Invocation/evidence/readback commands, finding dispositions, thread ids, and infra-flake handling:
[`references/bot-review-loop.md`](../bot-review-loop.md).

### Optional hosted GitHub Codex review quota exhaustion fallback

This fallback applies **only** to an optional repository-level hosted `chatgpt-codex-connector` PR
review check. It **never** replaces or weakens the required Phase 6 model-pinned, head-bound
`machine-review-state:v1` evidence or [`references/bot-review-loop.md`](../bot-review-loop.md)
rules, which remain mandatory unchanged.

When a repository expects a hosted `chatgpt-codex-connector` PR review and the bot posts an explicit
code-review usage-limit failure (`You have reached your Codex usage limits for code reviews`), do
**not** block merge indefinitely waiting for a quota reset. Instead, satisfy that optional hosted
review expectation using the project profile's independent read-only review lane (`REVIEW_PROVIDER` /
`REVIEW_MODEL`, respecting Phase 4 peer-model authority rules) under all of the following conditions:

1. **Exact frozen subject**: the local checkout matches the exact PR `headRefOid` (full 40-hex SHA)
   with `git status --porcelain` empty, and `headRefOid` is re-verified immediately before merge.
2. **Existing clean bar**: the independent read-only review completes on that exact SHA with **0
   unresolved findings** and every finding reproduced/dispositioned per Phase 4 and
   [`references/bot-review-loop.md`](../bot-review-loop.md).
3. **Audit trail**: record the verified full `headRefOid`, the independent reviewer
   `REVIEW_PROVIDER` / `REVIEW_MODEL` verdict, and the exact `chatgpt-codex-connector`
   quota-exhaustion comment URL in both the merge message/PR closeout record and the GDD ledger.

This fallback applies **exclusively** to an explicit Codex code-review quota-exhaustion comment.
Genuine review findings, still-running reviews, missing reviews, or transient/unexplained connector
errors never qualify and must continue to block merge.

## Serial landing queue (`scripts/land-queue.py`)

When multiple PRs are ready to land against the same base branch, serialize them through
`scripts/land-queue.py` (`enqueue`, `status`, `drain [--once] [--dry-run] [--auto]`) instead of
racing parallel merges:

- `enqueue` validates preconditions up front (`--worktree` matches a registered root in
  `git worktree list --porcelain`, review report is non-empty and free of raw `\uXXXX` escapes,
  `model`/`provider`, full 40-hex `--reviewed-head`, and explicit `--findings true|false` when a
  report is attached, plus `--gate` / `GDD_GATES` or pre-verified `--gates-rc` bound to
  `--verified-head` — silent `HEAD` inference is forbidden).
- `drain` catches up a behind PR onto `origin/<base>` only when the PR's own non-blank diff lines
  per touched file remain identical, refuses to stamp an attached report onto a moved HEAD
  (marking `manual` for fresh review), runs the configured local gates on the final HEAD (never
  fabricating `--gates-rc 0`, caching passing receipts per `(head_sha, gate_config_hash, context)`
  so CI poll retries do not re-run gates on the same head), verifies `pr-merge-check.py --json`
  (failing closed unless exit 0 AND a valid JSON verdict `MERGE-OK`/`MERGE-QUEUED` are returned),
  squash-merges pinned to the verified head, and runs `gdd.py close`. On merge error or catch-up
  diff mismatch, it re-queries `gh pr view --json state,mergeCommit` with bounded backoff; if GitHub
  confirmed `MERGED` but `gdd.py close` fails, it persists `close_pending` so subsequent passes retry
  close/cleanup only without re-merging (bounded by `--max-blocked-attempts`, escalating to `failed`
  when exhausted). Under `--auto`, `queued_auto` entries poll live PR state to confirm `MERGED` and
  close the goal. `--dry-run` skips remote/worktree mutations (`catchup_worktree`, comments, merges,
  and queue writes) while still executing local read-only gate and merge-check probes; queue updates
  are lock-serialized and reconciled against the latest queue file.
- Only genuine `checks pending` holds the lane exclusively after 3 attempts (bounded by
  `--no-progress-deadline`, which resets whenever `HEAD` changes and releases the lane hold without
  false-blocking long CI); `no checks` and `base behind` (and pure retryable combinations) stay
  retryable without claiming the starvation lock, with a one-pass grace for `no checks` right after
  a `HEAD` change. Hard-blocked PRs increment `blocked_attempts` without resetting and escalate to
  `blocked` after 3 attempts.

## Pitfalls this phase answers

- **CI green is not merge permission.** PRs have been squashed with unresolved P2 findings under green
  checks; the findings were real. That is why Phase 6 is a script.
- **The machine-review loop repeats after a fix.** A fix needs a NEW review on the new head with its
  own findings; budget a second round instead of assuming one fix closes the PR.
- **A release job that bumps after the merge invalidates every other open branch.** If the repo mirrors
  a new version into artifacts on each main push, a branch cut before that bump passes the version check
  on its own head and fails it on the pull-request *merge ref*. Either the repo has each pull request
  bump its own patch (then a rebase onto a newer main means bumping again) or you rebase and re-sync
  before merging — never after CI goes red.
- **The marker string is read out of *any* comment, so a comment that quotes it blocks the merge.**
  The merge gate takes the newest comment that *contains* the marker string as the newest evidence. An
  operator's own acceptance or closeout comment is a trusted author's comment, so quoting the literal
  marker text inside it reads as a malformed marker: it shadows older clean evidence and blocks — and
  the no-review opt-out cannot override it. Refer to the marker in prose ("the machine-review evidence
  comment") and never reproduce its literal text in a comment on the PR.
- **`git apply -3` and union merges can silently drop reviewed hunks.** When `main` advances,
  `git apply -3` can report conflicts resolved while leaving `main`'s bytes intact and dropping
  reviewed changes. Always inspect and verify the exact `git diff` against the base before committing
  and pushing any catch-up or conflict resolution.
- **`CONFLICTING` PRs get zero CI merge-ref runs.** GitHub skips `pull_request` merge-ref workflows
  while a PR has conflicts, so an unmonitored PR sits silently unchecked. After every landing, run
  `gh pr list --json number,mergeable` and rebase any `CONFLICTING` PR immediately.
- **Verify tree identity across squash merges.** When checking that a squash merge preserved the
  verified head, compare `git diff <verified-head> <merge-commit>` against the exact diffs of the
  intervening landings on `main` (tree identity modulo intervening landings' diffs) — never assume
  identical content from commit subjects or a clean merge exit code.
