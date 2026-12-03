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

When the answer is a **reduction** of the same goal — the verified core still lands — leaving the PR open and
unmerged is legitimate and keeps its findings readable. Post the same comment and add that it is superseded
and that no round runs on its branch again: what makes the close (or the open) honest is the recorded
disposition, not the state transition.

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

### Carrying the verified core: boundary, conservation check, dispositions

A reduction keeps whatever the increment verified **end to end** and drops the rest. Cut it on a new branch
from a freshly fetched `origin/main`; the stalled branch takes no further round.

- **Enumerate the boundary in the dispatch prompt as three lists**: files carried verbatim (named, with where
they come from), files rewritten and how, files **excluded**. The exclusion list is what a reviewer checks the
diff against.
- **Name one file that must be byte-identical to `origin/main`** and say so in the prompt. "I did not touch X"
is a claim; a named file with an empty diff is evidence. Pick the one the excluded surface would have
changed.
- **Require a disposition row per prior finding** in the report: *resolved by removal* (the surface left the
increment), *moved to the named successor goal*, or *relabelled* (the claim was overstated). A finding with no
row reopens next round.
- **State the successor goal's new scope where the evidence lives**, not only in chat — the ledger, the
decomposition note, and the increment's own record — because the moved-out surface now has no other owner.

Two things are easy to get wrong when only *part* of an increment is cut:

- A clause whose mechanism now lives in the successor states the **position**, names the **deferral**, and
names its **authority**. Never leave a clause asserting a mechanism the increment no longer contains — the
surviving clause is what a later reader cites.
- **Re-derive the evidence against the reduced tree.** Re-run the commands; do not transcribe the old
increment's counts and outputs for files that were removed, and drop evidence about the excluded surface.

## 6. Report the re-plan as a decision, not a story

Lead with the class, the bound, the numbers, and the revised chain with a budget per increment. Put only the
genuninely open choices to the owner (which layer a new rule lands in, which increment runs next), each with
one recommendation first and a one-clause trade-off. Dispatch the first re-cut **before** those answers
arrive — its shape does not depend on them, and waiting converts an async lane into an idle turn.

## 7. Re-entry: what the closed attempt still holds, and blocks the replacement with

A disposed attempt leaves two artifacts behind that its replacement collides with, and both produce a stop
that reads like a fresh defect. They are written down, not remembered: find them before relaunching, not
after a block.

- **Its rounds are still counted against that goal.** A driver that refuses a stage once N dispatches are
  recorded against `goal:stage` holds the closed attempt's rows on the same key, so the narrowed increment
  blocks on its very first dispatch. Do not raise the cap — the trip rule is *report and re-decompose, never a
  budget to raise*, and a re-cut's rounds start at zero because it is a new artifact. Write the supersession
  into the same append-only record the driver reads (one row, a terminal `blocked` stage, note opening with a
  fixed phrase and carrying the per-attempt cap), and have the dispatcher count only that goal's rows **after**
  the marker, appending the override itself under that cap and printing the count in the log line. No marker →
  behaviour unchanged, so a scoped authorization cannot leak to another goal. An env-var list of `goal:stage`
  pairs is the weaker fallback: unbounded per entry, and lost by the next session's relaunch.
- **Its remote branch, when the replacement reuses the branch name.** A push is commonly followed by a sync
  (`fetch`, then rebase onto `origin/<branch>`), so a leftover remote branch of the same name lands the
  replacement on top of the *superseded* attempt's history and the rebase conflicts on the very text being
  replaced — a stall hours in, on the increment's first stage, that reads as a contract defect. Delete the
  remote branch **after** its head is tagged and the tag is read back: the tag is the durable pointer, so
  nothing becomes unreachable, and this is the one case where "the branch may stay in place" does not hold,
  because the name is about to be reused. Make the relaunch's own preflight assert it (the name absent from
  `git ls-remote --heads origin`, local tree clean, on the replacement's branch), and let the relaunch's first
  log lines carry the override and its count — that launch line is what proves the scope took effect; learning
  it from the third round is a phase you already paid for.
