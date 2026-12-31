# Pure guard testing, stopping rules, and oracle freezes

Detailed discipline for §6 of `mechanical-gate-design`.

## 1. Pure guards and mutation proof

- Extract the decision into a pure function returning refusal reasons
  (`problems(stage, contract, dirty, base, head, force) -> list[str]`), and test every refusal,
  the explicit override, and the legitimate pass.
- When a new guard breaks an existing fixture suite, provide an explicit test-only escape
  (`<AREA>_GUARDS=off`) rather than weakening the guard or deleting the scenarios the fixtures cover.
- **Prove each rule by mutating the implementation.** Apply a single mutation that breaks one
  documented rule (counting, trimming, delimiter pairing, rounding, classification) and require the
  suite to FAIL. A surviving mutation means the fixture does not pin the rule.
- **A mutation that did not apply is not a mutation.** Assert that the target literal occurred
  exactly once and that the mutated bytes differ from the original before running the suite.
- **Require a positive test count from the verifying runner.** A filter typo (`go test -run <typo>`,
  `pytest -k <typo>`) exits 0 on zero executed tests; require a positive executed-test count before
  recording either verdict.
- **Run mutations in an isolated detached worktree** (`git worktree add --detach <scratch> <sha>`)
  or serialize them with unconditional restore (`try/finally` + pre/post SHA-256 verification) so no
  concurrent gate grades a mutated tree and no `git restore` wipes uncommitted work.

## 2. Stopping rules and corpus calibration

- **Prove a stopping rule on both classes.** Replay the failing historical run that motivated the
  rule (asserting it trips at the intended round) AND replay converging series, empty artifacts, and
  single-round controls (asserting no trip). Handle the degenerate first round explicitly when a
  comparator references a predecessor.
- **Pair relative growth thresholds with an absolute floor.** A pure percentage threshold (`+25%`)
  false-fires on small healthy increments (e.g. a 30 KB doc + test) while missing large drift.
  Require both a relative ratio and an absolute floor in artifact units (bytes, lines, files).
- **Calibrate against every historical run of both classes.** Scalar sizes often interleave
  converging and divergent runs; prefer shape signals (severity trend, whether new findings land
  inside files modified by the previous repair, shrinking open-finding count). If every mechanical
  predicate false-fires on at least one landed run, keep the mechanical stop at the stage cap and
  make class-level escalation an operator judgment, recording the rejected rules and their counter-
  examples beside the code.
- **Eliminate overlapping dead caps.** If an unconditional rule blocks at round 6 while a constant
  says `MAX_ROUNDS = 12`, either make the upper tier reachable or remove the dead constant and its
  branches.

## 3. Freezing the oracle and avoiding vacuous assertions

- **Land and freeze the checker before the implementation it judges.** Ship the checker with its
  own mutation-proved fixtures first; block implementation rounds from editing the checker.
- **Put baseline regeneration behind an explicit opt-in flag.** A default run that rewrites golden
  baselines turns verification into self-certification. Prove both halves: default run leaves frozen
  files byte-identical; opt-in flag reproduces committed files byte-for-byte. Re-prove if a refactor
  splits or duplicates the writer.
- **Never derive the expected value from the subject under test.** Avoid tautologies like
  `assert len(set(d)) == len(d)`, asserting against the writer's own internal constant instead of
  the external contract literal, or passing the expected exit status into the helper being tested.
- **Avoid fixtures where two opposing implementations produce the same answer.** Use exact expected
  values instead of loose inequalities, choose sample sizes where `ceil`/`floor` quantile ranks
  differ, and split multi-condition totals into one rejecting fixture per rejected form so errors
  cannot cancel out.
- **Assert live invariants after every mutating step, not only at the end.** A ceiling checked only
  after the final write misses intermediate overshoots.
- **Generate binary fixtures at test time.** Build docx/xlsx/pdf/image fixtures from code or text
  instead of committing opaque binary blobs.
- **Assert observable outcomes, not log wording.** Verify the artifact, exit code, or OS state
  rather than grepping prose log lines. When reading structured producer output, import the
  producer's exported marker/parser, extract the typed field, require a non-empty selection where a
  record must exist, and still compare against the contract's expected value.
- **Keep agreement sources independent.** Comparing a record's field against a probe computed by the
  same production helper compares the helper with itself; parse the underlying OS/protocol source
  independently in the probe.
- **Pin specific fields strictly.** Index dedicated fields (`entry["teardown"]["refused"]`) rather
  than reading a shared free-text `notes` list or forgiving `.get(..., ())`, so renames fail loudly.
- **Write multi-state predicates as explicit case analyses.** Never collapse `green / red / unknown`
  into `(a) == (b)` where `False == False` silently maps `unknown` onto the approving branch.
