# Phase 2 — verify before believing anything

The agent's report is a claim, never evidence:

- Settle the tree before gating: sample `git status --porcelain` and the newest mtime under changed
  paths twice a few seconds apart, and run gates only when both samples match. Invalidate a gate run
  if the execution evidence shows it observed a different tree.
- **Resolve local gate concurrency from the project profile, not from CI's default.** Take the worker
  count from the profile or a `GDD_*` key with a conservative documented default; on a host smaller than
  the CI runner, the default parallelism triggers an OOM kill that reads like a code regression. Record
  the resolved value with the gate evidence, so two runs of one commit can be compared honestly.
- If an interrupted gate did not reach its `restore` step, the artifact directory is dirty (a half-built
  `dist/`); restore it before re-running.
- Read model and provider metadata from `state.json` (`observed_provider`, `observed_model`); when the
  run record says `model: null`, cite the CLI config's default as config default, never as the run's fact.
- Run the repo's gates yourself and read real exit codes.
- **Generated evidence stays outside the branch.** Mutation logs, coverage dumps and similar
  generated evidence are produced and verified by the gate authority — CI, or `gdd.py commit` when CI
  is only a light cross-OS check — and kept as CI artifacts or state under the gdd state root, not
  committed by default. The repository keeps the command and the verdict; retention — how long the
  artifacts live and where the verdict is recorded — is the project profile's evidence conventions.
- **Exit 0 means the process ended, not that the phase finished.** Require terminal gate results
  for the observed tree; `answer.md` can explain a missing result but cannot supply it. Reconcile
  partial work first (phase 7) and run the remaining gates yourself. A further `gdd.py stage`
  dispatch spends a round.
- **Verify prerequisites at the boundary that owns them.** For a missing build output, use a
  native filesystem check on the required artifact or the producer's typed result; repair the
  prerequisite and rerun without treating the diagnostic text as the failure classification.
- Map every contract clause to a test name or evidence row; a clause with no test is unfinished work.
- **Check proof order.** For each clause, the report must show the pre-change expected failure or
  characterization baseline that was observed and then the green command with its exit code; where
  that was not practical, the report names the replacement proof. A clause without that record is
  unfinished work.
- **A proof test is only proof if it fails when the feature is deleted.** A loop over a collection
  that is empty without the feature, an input that already declares the value the assertion demands,
  and an assertion that reads the same source the code reads all stay green with the change reverted.
  Vacuous coverage is the one defect that hides every other defect in the same file.
- **An assertion that only checks a count is not verification.** A clause "proven" by
  `assert(checks > 0)` stays green after the entire section it guards is deleted — read the
  assertion's substance, not its existence. Raise a weak proof test as its own increment and tell the
  operator; do not let it be absorbed silently into the current apply round.
- Diff the plan's file list against every path changed since the recorded base — committed
  (`git diff --name-status <base>`) and untracked (`git status --short`); missing tests or docs are
  the usual gap.
- **Check for silent drops, weakened assertions, and stray scratch plans.** Multi-item briefs can
  return `DONE` with `unmet_criteria: []` while omitting lower-priority items, replacing strict
  assertions with weaker checks, deleting an invariant's last end-to-end test during "consolidation",
  or leaving `.plans/` / `docs/plans/*` files. Verify every brief item and every removed or modified
  test assertion in the diff before accepting.
- **The worker's exit codes are claims.** Re-run the gates yourself on the settled implementation
  tree, even if they passed earlier — gdd's own author does not commit, so
  test the working tree, not a commit object that can miss uncommitted output. Phase 5 repeats the gates on the shipping commit. A
  resumed run keeps adding code and the counts move.
- Research-outcome increment: the deliverable is a decision, not a feature →
  [`references/evidence-fairness.md`](../evidence-fairness.md) before accepting any
  "faster/cheaper" claim.

## Frozen oracle: inspect or reopen the premise

With a frozen oracle, an inspection stage needs a passing receipt for its exact clean `HEAD`.
After a manual implementation with no prior dispatch, run `gdd.py oracle-verify --repo <repo>
--goal <goal>` before review. An explicit `stage --head` must resolve to the worktree's `HEAD`.

Linked worktrees share the same frozen oracle and attempt history. Use checkout-relative paths in
the verifier and invariant commands so they run against the active worktree. GDD moves an
unambiguous legacy oracle and its receipts before resuming; it refuses conflicting records.

Nonconvergence attributes failures to the executor, not the worker. Each frozen verifier or
invariant command has a stable slot ID within the oracle. `gdd.py commit` and `gdd.py freeze`
assign gate IDs from the producer and parsed argv, not the displayed command. Each executor
records argv, exit status, and execution worktree. A failed gate may write a JSON object to stdout with
`"schema": "gdd-gate-diagnostics:v1"` and a nonempty `"failure_ids"` array of unique, stable
strings. Use stderr for human diagnostics. Changed argv or another slot does not inherit a gate's
identity. The executor binds the observation to the run, oracle and unchanged candidate. Failure
evidence must come from the worktree recorded at dispatch. The recorded path remains usable
after that worktree is removed.

A failed gate without matching typed diagnostics is still failed, but its defect is unavailable.
That slot cannot establish improvement or churn; independent typed slots and reviewer findings
remain comparable. Only pre-schema executor observations are legacy/unattributed. Worker gate
summaries and sidecars are display only and cannot change executor coverage.

Commit and freeze store their gate records outside the worktree when the latest dispatched run
has finished there and its candidate remains unchanged during the checks. Only matching producer,
run, worktree, oracle and candidate records can affect nonconvergence. Missing evidence, unexecuted
gates and unclassified failures are not passes. A retained gate defect repeats by identity even
if other defects disappear. Successive replacements stop a fix loop when the number of affected
units does not drop: one unit per finding or comparable failing gate. A gate replacing its own
defects still contributes to churn even if other units are resolved. Commit and freeze do not
migrate legacy oracles or emit unbound evidence. Their pass requirements, the exact-head verifier
receipt, and merge authority do not change.

When GDD reports `NONCONVERGENT`, use the persisted `premise-reopen-*.json` to decide what
assumption to change instead of dispatching the same fix again. Commit a genuinely different
candidate, then record that decision with:

```sh
gdd.py oracle-reopen --repo <repo> --goal <goal> --stop-receipt <receipt> --reason '<revised premise>'
gdd.py oracle-verify --repo <repo> --goal <goal>
```

The new commit must change the candidate recorded at the stop, including any uncommitted tracked
and nonignored untracked files. Committing that same candidate does not reopen the premise.

Reopening starts a fresh comparison run without erasing prior attempts or changing the frozen
oracle, scope, invariants, or merge gates. It does not issue a passing receipt or resolve any
findings; verify the new candidate and review it before considering a merge.

## Challenge pytest comparisons

Challenge uses its own pytest configuration and scratch cache. Repository pytest settings do not
apply. Pass test paths or node IDs, selection filters, and any needed plugins explicitly in
`--old-cmd` and `--new-cmd`; use `{junit}` for explicit JUnit output. If those commands cannot
run comparable, nonempty tests without repository configuration, treat the result as inconclusive.

## When a gate is red for a reason the change did not cause

Gate red for a reason the change did not cause, on a branch that must ship: fix it as its own
commit and disclose it — decide, don't silently absorb.

## Pitfalls this phase answers

- **A non-zero gate exit does not say why.** Before dispatching a `fix` round, use
  [native validation evidence](../native-validation.md): distinguish a launch error, a signal, and a
  reported failed check using the runner's structured results or the underlying process API. If
  the wrapper provides only a combined exit code and human output, the attribution is unproved;
  keep the gate failed. Set the project's toolchain environment in the same process as the gate.
- **A self-reported "done" with no gate output is unverified.** Ask for exit codes, then run them.
- **Put the project's own toolchain first on `PATH` before running its gates.** An ambient interpreter
  below the project's floor fails in a way that reads like a code defect.
