# Detailed probe patterns and pitfalls

Deep operational rules behind the summary sections in `SKILL.md`.

## 1. Negative proofs and mutation windows

- **Read-side comparison first.** When the fix is uncommitted, never run `git stash push` or
  `git checkout --` against uncommitted work. Load pre-fix bytes from `git show HEAD:<path>` into a
  temporary directory and drive both copies through one probe.
- **Isolated worktree for in-tree mutations.** When a test suite imports the implementation by repo
  path, run mutations in a detached worktree (`git worktree add --detach <scratch>/<name> <sha>`) or
  through `scripts/mutation_check.py` with unconditional restore and SHA-256 verification.
- **Green -> Red -> Green.** Record a passing baseline with the exact command before mutating,
  verify the anchor string occurs exactly once and changed the file, require a positive test count
  from the runner, and verify post-restore bytes match pre-mutation SHA-256.
- **Read how it failed.** Collection errors (`ImportError`, `AttributeError`) or signature
  mismatches prove symbol presence, not assertion bite. Follow with a targeted mutation on the
  specific decision branch the test asserts.
- **Surviving mutation triage.** Confirm the mutation actually alters the branch exercised by the
  test before declaring the pin vacuous; disclose mis-aimed probes as probe errors.
- **Recurring claim sweeps.** When the same class recurs across review rounds, classify every row in
  the claim table as: *repaired* (with two-way probe), *claim corrected* (decision recorded),
  *declared* (split into product defect vs evidence gap), or *judged safe* (with reason).

## 2. Output equivalence and contract drift

- **Run the previous implementation on the same built input** across every branch variant (empty,
  populated, missing key) and compare canonical JSON digests.
- **Managed sections in shared files need three digests:** whole file, bytes outside managed
  markers, and the managed section itself. Run twice to prove idempotency, then run the peer writer
  and confirm outside bytes and managed section stay intact.
- **Adapt probes to logical contracts.** When a UI list becomes windowed, wait on logical counters
  (`aria-posinset` / runtime model count) rather than `childElementCount`, add a hard timeout, and
  pair timing checks with reachability gestures (scroll to top, focus, search).

## 3. Config round trips, served origins, and external integrations

- **Config editors on a throwaway copy (`--home <tmp>`).** Apply preset A -> B -> B (idempotent, 0
  changes) -> check byte stability across two consecutive runs -> capture rollback baseline
  immediately before A -> rollback and compare digest. When a formatter reorders keys, parse both
  sides to separate cosmetic normalization from real data loss.
- **Served origin identity.** Fetch the live entry HTML/JS chain from the origin and match its
  content-addressed asset hash against the local build output; test a deliberately wrong expected
  hash to confirm the check fails.
- **External integration read-back.** Read landed state through the third party's own API (folder,
  deck, label, recipient) rather than trusting the adapter's `pushed/ok` status. Issue one direct
  control call to separate adapter bugs from third-party drops; report mismatches instead of
  silently mutating external state.
- **Forwarding adapters.** If a probe uses a loopback reshaping adapter to talk to a real provider,
  name the adapter in the verdict and disclose that native shape compatibility remains unverified.
- **Consumer surfaces over intermediates.** Debug trees and proxy logs omit or fabricate properties
  compared to the real consumer (accessibility bus, downstream client). Probe the real consumer when
  available and quote exact versions; otherwise declare the intermediate boundary explicitly.

## 4. Common probe pitfalls

- **Hardlink copies (`cp -al`) share inodes** and can corrupt the source tree under in-place writes;
  use real copies or detached git worktrees.
- **Piped exit codes lie.** `cmd | tail -5` hides nonzero exits and discards the failing check name;
  capture exit status unpiped and inspect saved logs.
- **Ambient Python env leaks.** Scrub `PYTHONPATH`, `PYTHONHOME`, and `VIRTUAL_ENV` before calling a
  tool crash a product bug, and copy the exact runner invocation from the suite.
- **Silent setup no-ops.** Assert each setup precondition (`git log -1 --format=%s`, ref absence)
  immediately after creating a test scenario.
- **Suppressed read loops.** Any detection arm wrapped in broad exception suppression needs one
  positive-control input that *must* match so a permanently broken arm (e.g. reading `/proc/<pid>/cwd`
  symlink with `read_bytes()`) cannot masquerade as "nothing found".
- **Measure scratch deltas across your own run.** Count temp entries immediately before and after
  one run instead of blaming pre-existing residue on the subject.
- **Sweep twin sites.** When a finding cites one unguarded call site, grep the file for twin calls
  before declaring the class closed.
