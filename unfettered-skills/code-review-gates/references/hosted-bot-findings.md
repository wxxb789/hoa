# Unpinned reviewers and their inline findings

Two review surfaces sit on the same PR: the pinned machine-review lane whose report you generate and post as
marker evidence, and any **hosted bot** the forge has wired in (a connector that leaves review findings inline).
Both are graded the same way; only the first is under your control.

## A hosted finding counts even when your own lane was clean

- The merge gate recounts **every** unresolved review thread, with no exemption for where it came from: a
  connector's inline finding left open blocks the gate while your own marker reads `has_any_findings: false`.
  Enumerate threads through GraphQL `reviewThreads` with `pageInfo` paging before declaring the review surface
  clean — the first page is not the total.
- Grade a hosted finding against the rule it cites, in the repository's own text, in the tree — never against
  your lane's verdict. A connector applying the repo's standing style policy (comments zero by default, no
  unconsumed doc-comment boilerplate, module intent and architecture in `docs/` rather than a source header,
  no excused hacks) is reporting a real violation. "Our review came back clean" is not a rebuttal, and neither
  is the finding's severity badge.
- Close it honestly: reply with the fixing SHA and the measured result, then resolve; the gate re-reads the
  thread. A dismissal needs evidence from the tree, not from your own lane's report.

## Give your own lane the axes that find this class

A reviewer judges what its brief names. A brief listing only numbers, contract wording and rule consistency
passes a diff whose new source file carries boilerplate the repo's comment policy forbids — several rounds can
run clean over exactly that file. Put the standing policies in the brief as an explicit checklist (comment
policy, docs-vs-source-header placement, artifact hygiene, naming, evidence conventions) and require a verdict
per axis.

## Dispatch corollary: never mandate prose the repository forbids

A clause that dictates *where* an explanation lives — "state the freeze in the test file's header" — collides
with the repo's style policy whenever that policy sends intent and architecture to `docs/`. The violation then
ships inside the diff the clause produced, and the reviewer that flags it is the hosted one rather than the
lane that was told to satisfy your clause. Write the clause as a pointer instead: the statement lives in
`docs/<record>.md`, and the touched code carries at most one line naming it.

## Sequencing when a finding is already in hand

A review round measures one head, and a fix push invalidates it. So when a valid unfixed finding is already in
hand (a hosted thread, a reproduced finding), fix **first**, then spend the authorized round on the head you
will actually merge. The opposite order burns the round and leaves the thread open anyway.
