# Superseding an increment instead of buying a round

Trigger: the repo's contractive review bound trips — a fix round grows the reviewed diff past about a
quarter, the finding count fails to strictly decrease across about three rounds, or ordinary rounds pass
the cap. A trip is an abstraction-boundary failure to report and re-decompose, never a budget to raise.

## 1. Decide the re-cut's scope by checking what actually landed

An unmerged branch's net additions **do not exist on `main`**. Before writing "delete the abandoned
machinery" into the re-cut, prove it is there to delete: `git log --diff-filter=A -- <suspect path>` on a
clean `main` checkout and a `grep -rn '<a symbol only that branch introduced>'`. The frequent answer is
zero — the artifact disappears with the PR, and the re-cut starts from a clean base. Assuming otherwise
inflates the re-cut into deletion work that cannot be dispatched, and hides the fact that the increment is
now *small*.

## 2. Freeze the head before closing

Tag the head (`archive/<goal>-<attempt>`) and push it, then read the tag back. A head that exists only in a
rebased or force-pushed history becomes unreachable when the branch is closed, and step 3's corpus is only
citable while the tree is still fetchable.

## 3. Archive the failed rounds as a compact corpus

Keep, per round: the review report, the review prompt, the receipt/state record, and the aggregated findings
file; plus the consult answer and its adjudication table. **Exclude the per-round event logs and the rendered
diffs** — they are the bulk of the bytes and the tag pins the tree they describe. One archive beside the new
increment's evidence directory; record its file count, size and digest in the report. The corpus has one
job: stop the next lane from rebuilding the shapes that failed.

## 4. Close the PR with the evidence, not silently

Post the closure comment *before* closing. It carries: the quoted trip conditions from the repo's own
contract, the measured per-round series (reviewed-diff bytes, finding counts, clean rounds), how many
attempts on this goal have already closed unmerged, what is preserved (tag, corpus), what replaces the
increment, and the branch the re-cut will use. A PR closed with no comment reads as a flaky-CI close and
gets re-attempted by the next session; a closure carrying the series is the citation the re-plan needs.

## 5. Re-cut the contract, and name what must not come back

- Keep the prerequisite/context sections; **replace** the held clauses with the live contract instead of
  reactivating them.
- Name the closed head as "a tag, not a base", and list the shapes not to rebuild **by name** (the private
  dialect, the mutation DSL, the host-contract module, the nested self-run, the prose ledger).
- Put the budget in the contract: net-new lines, the language the diff must move (a verification artifact
  whose only consumer is itself is not an increment), and the review cap. A re-cut with no budget recreates
  the unbounded bound at half the size.
- Move the machinery that kept cascading out of the feature increment into its own tiny increment — one
  platform or portability concern per PR — and freeze the judge (read-only) so a fix round cannot move the
  thing that judges it.

## 6. Report the re-plan as a decision, not a story

Lead with the class, the bound, the numbers, and the revised chain with a budget per increment. Put only the
genuninely open choices to the owner (which layer a new rule lands in, which increment runs next), each with
one recommendation first and a one-clause trade-off. Dispatch the first re-cut **before** those answers
arrive — its shape does not depend on them, and waiting converts an async lane into an idle turn.
