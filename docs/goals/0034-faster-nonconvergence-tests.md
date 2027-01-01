# Goal 0034 — The GDD nonconvergence tests run faster

Status: provisional — revalidate before activation
Cycle Budget: 4-8h (justified: the saving may need fewer git calls in the evidence code, which needs its own review; max 24h full cycle)
Prerequisite: 0031
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

`tests/test_gdd_nonconvergence.py` is slow. Measured at `8234ed9e` on a shared Windows workstation:
249 s with four workers, no result after 590 s in one process, and 85 s for the slowest case.

The time goes into child processes. Running the two cases of
`test_configured_gate_repeats_only_with_matching_executor_records`, the test process itself starts
596 of them, 532 being `git` (what those children start is not counted). The test file makes 33 of
the `git` calls. Product code makes the rest: `nonconvergence.py` 243, `repo_identity.py` 76,
`gdd_commit.py` 72, `gdd.py` 55, `freeze_gate.py` 42 and `gdd_plan.py` 11. So faster fixtures alone
would not remove most of them.

## Provisional Acceptance Basis

- The four-worker wall time of the suite is at most half the base value, both run back to back on one
  machine. The factor is a proposal, not a measured possibility.
- No covered line or branch arc is lost, and no assertion is weakened.
- Must-fail controls: the two faults of Goal 0031 still turn the suite red.

## Revalidate before activation

- The wall time and per-case durations after Goal 0031, and whether the file is still slow enough to
  pay for this. Check the Linux CI job, where process start is cheaper.
- Whether test-side changes reach the target. If product code has to make fewer `git` calls, that is
  a change to merge-gate evidence: cut it into its own goal with its own faults.
- The wall-time target.
