# Phase 4 — review, then fix

1. Dispatch `review` (report only) only after the simplify fixes are applied (or the pass was recorded as skipped), so the reviewer reads
   the tree that will ship. The stage range is `origin/main..HEAD`, so **commit the agent's stage
   output before dispatching the next stage** with
   `gdd.py commit --repo <path> --goal <id> -m "<subject>" --result <result.json> --no-push`.
   Uncommitted fixes are invisible to the reviewer's diff. Dispatch refuses pending output but
   allows unchanged baseline dirt. If main moved, reconcile and replay against a new baseline as
   described in [Phase 5](05-gates-pr.md). Confirm the `--dry-run` range covers the whole increment.
2. **Reuse the runtime's read-only reviewer first where it is installed.** The `review` stage
   template has the worker try `ce-code-review mode:agent` first, through its own runtime's skill
   discovery (on the built-in `omp` route, which defaults to `--no-skills` for zero-overhead isolation,
   enable discovery by setting `GDD_OMP_STAGE_SKILLS=review=ce-code-review` or passing `--skill` /
   `--with-skills`), on `${BASE_SHA}..${HEAD_SHA}` from a checkout clean at that head, with gdd's own
   report-only review as the fallback — and only when the invocation supports the declared no-peer
   boundary before it gets the diff. Let it settle and finish its documented recovery; accept the
   receipt only if it reports `status: complete` with an artifact path or run id, its reported base,
   head and scope cover the dispatched range, and no required coverage failed — an intentional
   depth/peer omission is not a failure. Retain the full receipt with the run and re-read every
   finding it produced. A missing skill, a failed or degraded run, an incomplete receipt, or a
   mismatched range is disclosed, and the fallback completes any materially missing coverage — a
   degraded receipt is not a clean review. No external or peer model receives the diff unless the
   project profile names that peer and the operator holds separate authority for that review run.
   This authoring-stage receipt never replaces the head-bound machine-review marker in Phase 6.
3. Grade by what is FALSE, not by the reviewer's severity label: a P2 that makes documentation state
   something untrue outranks every tidy-up. Gaps that pin a documented promise are real; gaps that
   mirror an internal shape are not.
4. Dispatch `fix` with a per-finding table requirement and an explicit reason for anything judged
   invalid. A silent skip reopens next round — that is why the table is mandatory.
5. **Reproduce every finding yourself before dispatching it**, inside the repo, and give the fixer the
   measured before/after rather than a description. Blocking findings must carry concrete reproduction
   steps or exact `file:line` evidence (matching `/interrogate`): a finding that is merely consistent
   with documented semantics is still unverified, and a plausible false positive costs a 20–40 minute
   agent round.
6. **Classify before dispatching (`implementation_defect` / `missing_contract` / `scope_expansion` /
   `inherited_debt`).** If this goal added or broke behavior (including one of two paths that now
   disagree about the same input), it is an `implementation_defect` and **never deferred**. If the
   contract is ambiguous or contradictory (`missing_contract`), pause and clarify before coding. If
   the request adds a distinct new capability (`scope_expansion`), split a new Goal. Pre-existing
   structural rot outside this contract (`inherited_debt`) is logged for evidence-triggered
   `gdd-consolidate` unless it blocks correctness. If a divergence was explicitly decided in a
   predecessor's completion record, say why instead of dispatching a fix.
7. **No reset via handoff at two failed rounds (or stricter nonconvergence stop).** Never reset round
   counters by changing agents, worktrees, or sessions. Analyze the failure family and root cause
   (separating repeated same-family defects from genuinely distinct defects), then choose redesign,
   reslice, clarify, justified retry (changing the mechanism — collapse to one uniform rule, cover
   sibling fields/shapes, and audit via `oracle-reopen` when oracle-bound), or abandon within
   authority.
   If operator plan budgets configure `escalate_finding_threshold` or `escalate_after_rounds` alongside
   `roles.fix.escalation_role`, `gdd.py stage --stage fix --findings <file>` switches to the escalation
   role automatically on dense findings or non-converging rounds and records `escalated=true`.
8. **A residual limit already recorded does not discharge a finding.** When the reviewer names exactly
   the case the goal record lists as a known limit, that limit is unpaid debt: implement the resolution
   or make the omission explicit in code, then rewrite the limit. "Documented, therefore out of scope"
   keeps a known-wrong value shipping.
9. **Review for semantic widening, not style.** Before merging two byte-identical call sites, write down
   per call site the grant it consumes, what it may touch, and its destination; if any differs, share
   only the mechanics (parsing, query) and keep two decisions. After splitting a predicate, re-assign a
   rule to every caller — any caller left on the old helper silently inherits whichever rule remained.
10. **Freeze the subject during review and check consumer-producer alignment.** Never spawn overlapping
    reviews against a moving draft; freeze the tree/draft and ask reviewers for quote-ready replacement
    text plus a prior disposition table (`Fixed / Dismissed / Known`) on repeat rounds. Verify that new
    consumers or parsers test against real producer output (never only fixtures hand-built from the
    consumer's own schema), and scan all-PASS or minor-only verdicts for hidden hard-rule breaches
    (deleted/weakened assertions, non-`ENOENT` error skips, missing vendored-package notices).
11. **Diff-triggered Probe Mandate (Pilot Classes C1, C2, C6).** Before dispatching read-only `review`,
    run `scripts/probe_mandate.py --repo <path> --base <base> --head <head> --output <report.json>`
    and pass `--probe-report <report.json>` to `gdd.py stage --stage review`. Unrelated diffs incur
    zero overhead (`triggered: false`, prompt unchanged), and `gdd.py stage` rejects stale probe
    reports whose `head_sha` does not match the review head. When triggered:
    - **C1 (Assertion / Oracle / Fixture Regression):** require old-guarantee mapping, valid input
      precondition, and a targeted predicate mutant proving a named test row turns red on the new bytes
      (verify mechanically with `scripts/probe_mandate.py --verify-c1 <proof.json>`).
    - **C2 (Parser / Config / Static Guard / Classifier):** require UTF-8 BOM (`\xef\xbb\xbf`),
      quoting/whitespace variants, and an explicit unknown/unclassified fail-closed check.
    - **C6 (Queue / Merge / Runner / Evidence State Machine):** require missing-precondition,
      bad-exit-code, head-drift, delayed-merge, and repeated-recovery state transition checks.
