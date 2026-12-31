---
name: verification-probes
disable-model-invocation: true
description: >-
  Prove or falsify an engineering claim with a controlled hermetic probe: stub HTTP/CLI/filesystem
  boundaries, shadow dependencies, run negative proofs on new tests, check output equivalence
  against prior code, and verify teardown. Not for CI gate policy (mechanical-gate-design).
metadata:
  revision: "8"
  areas: "software-development,work-management"
  targets: "runtime-agnostic"
  summary: "verify claims with controlled hermetic probes: stub external world, shadow dependencies, negative-proof tests, prove restores and teardown"
  summary_zh: "用可控隔离探针证伪或证实主张：桩化外部边界、遮蔽依赖、负向验证测试、核验回滚与进程清理"
  kind: "entry"
---

# Verification probes

A claim is settled by a probe you control, not by a claimant's summary table. Use this playbook to
reproduce findings, test hermeticity claims, verify that new tests catch regressions, and prove that
restores, deploys, or process teardowns actually worked.

## When to Use

- Reproducing a reviewer or bot finding before dispatching a fix.
- Verifying a suite's hermeticity claim ("no network", "no tmux", "no docker").
- Checking whether a new regression test actually fails on pre-fix code or targeted mutations.
- Auditing destructive probes, config round trips, deployed artifacts, or process-group teardown.

Not for: grading prose drafts, deciding gate pass/fail policy (`mechanical-gate-design`), or
accepting a full subagent handoff (`accept-handoff`).

## Core probe disciplines

Read [native validation evidence](references/native-validation.md) when selecting the evidence a
probe will assert.

1. **Stub external boundaries and read the artifact, not the log.** Use stdlib `http.server` on
   `127.0.0.1`, argv-recording stubs on `PATH`, synthetic streams, fixed timestamps, and adversarial
   filesystem entries (dangling symlink, unreadable file, directory where a file is expected). Run
   both a valid and an invalid answer and require distinct outcomes. When a seam disables a guard for
   testing, add a shipped-default run asserting the guard still fires.
2. **Respect the validity window.** Take two `git status --porcelain` reads before grading a tree so
   you never grade a half-written directory. Use the runner's structured execution fields to
   establish whether a check ran. Anything that writes the tree after a gate ran (including your own
   probe) voids the earlier verdict.
3. **Separate launch failure from subject failure.** Require a typed launch result, process status,
   or a producer event before assigning failure to preflight or the subject. Time alone proves
   neither. Check liveness from the process and its events (`references/dispatched-run-liveness.md`)
   and establish ownership before teardown (`references/process-ownership-and-teardown.md`).
4. **Diff effective surfaces, not load messages.** Accepting a flag or config key is not binding it:
   diff resolved config or loaded inventories with and without the option. Rebuild fixtures from the
   contract rather than replaying only the author's own fixtures. Probe inherited platform
   constraints with a positive + negative control pair before letting them veto a design.
5. **Prove absence by shadowing.** Place exit-127 shims ahead of `PATH` (verifying the subject does
   not rebuild `PATH` itself) or intercept the module's exec helper directly. Probe fail-closed
   guards directly per refusal class so an earlier precheck does not mask the arm under test.
6. **Prove new tests negatively.** Load pre-fix bytes (`git show HEAD:<path>`) or apply a targeted
   mutation to the exact decision branch in an isolated worktree and confirm the new test fails on
   the right assertion (not collection/signature error). Use the cross-platform mutation helper:
   `uv run scripts/mutation_check.py --file <path> --anchor <old> --replacement <new> -- <test-cmd>`.
   Only if a script command fails (for example `uv` is not found), read
   [`references/troubleshooting.md`](references/troubleshooting.md).
7. **Prove equivalence, restores, and landed state.** Compare digests against the prior
   implementation across all input variants (`git worktree add <tmp> origin/main`). For destructive
   probes or live-state promotion (`references/live-state-promotion.md`), record before/after SHA-256
   digests and never run `git checkout --` over uncommitted work. Verify served origins, config round
   trips on copies, third-party read-backs, and real consumer surfaces rather than intermediate debug
   views.

## Reference library

| Reference | When to read |
|---|---|
| [`references/native-validation.md`](references/native-validation.md) | Selecting the authoritative evidence and control for a probe assertion |
| [`references/probe-patterns-and-pitfalls.md`](references/probe-patterns-and-pitfalls.md) | Detailed rules for negative proofs, output equivalence, destructive windows, config round trips, deployed-origin checks, and consumer surfaces |
| [`references/dispatched-run-liveness.md`](references/dispatched-run-liveness.md) | Checking whether a background/dispatched run is alive or hung from event streams, stats, and sockets |
| [`references/process-ownership-and-teardown.md`](references/process-ownership-and-teardown.md) | Proving process ownership (`pidfd_open`, `waitid`/`WNOWAIT`, `/proc`), safe teardown, and non-contradictory reporting |
| [`references/live-state-promotion.md`](references/live-state-promotion.md) | Atomic, digest-guarded promotion of reviewed candidates into live state with rollback receipts |
| [`references/headless-gui-probes.md`](references/headless-gui-probes.md) | Driving desktop GUI apps under Xvfb and reading state back through their bridge API |
| [`references/troubleshooting.md`](references/troubleshooting.md) | Only if `uv run scripts/mutation_check.py` fails (for example `uv` is missing) |
