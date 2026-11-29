# What a verdict does to the landing path

## A findings verdict leaves that head with no merge path at all

A merge gate's evidence clause normally reads *newest review marker: `status: completed`,
`has_any_findings: false`, `commit_sha` equal to the head you verified*. The consequences are mechanical
and belong in the open before anyone prices a route to landing:

- The evidence generator **records** a findings verdict; it does not license a merge. Its own acceptance
  list is the cheapest place to learn that — one call (`review-evidence.py --help` → "`--findings true`
  records evidence but blocks merge") costs less than the owner's round.
- A broad "accept when no marker exists" opt-out accepts only the **absence** of a marker. It is not a
  repair for a dirty one, so it cannot rescue a head whose review reported findings.
- `commit_sha` is the reviewed head. Re-pointing an older marker at a newer head to freshen it is the
  fabrication the gate is built to reject (the newest stale or malformed marker blocks by design), so the
  only legal route to landing after a findings verdict is **a new review on the final head that comes back
  clean**.
- When a round cap or a contractive instrument says stop reviewing, the honest landing options are exactly
  two: land with the owner's explicit authorization, recorded as an exception with the gate's own `BLOCKED`
  verdict kept verbatim, or do not land. Never describe an exception as a pass, and never put an
  "authorized findings-carrying marker merge" on a pickable list before reading the gate — it is not an
  executable option, and the round is spent on a choice the tool refuses.

## The two documentation classes that keep a round from going clean

An increment whose product and verification surfaces have stopped moving can still fail review after
review on artifacts a human wrote by hand. Both classes are cheap to remove at authoring time and
expensive to find late:

1. **Hand-transcribed measurements.** Every diff/LOC/count block must be the verbatim output of the command
   it names, pasted whole, with that command on the line above it (`git diff --numstat <base>`). Rows that
   were summed, re-typed, or carried over from an earlier round are the most likely next round's finding,
   and a block that quotes a per-round delta under a base→head heading is untrue even when every number in
   it is real. Read any such table as *re-derivable from the named command, or it is not evidence*.
2. **A rule restated in more than one document.** When an increment introduces or changes a rule (a lock, a
   trigger, a boundary), define it in the document that owns the mechanism and make every other document a
   one-line pointer carrying that path. Copies drift, and a reviewer reading the older wording beside the
   new definition reports a contradiction the increment never intended. Before sealing, grep the new rule's
   own wording: each earlier statement of it is a place the next round can find disagreeing.

The repair for a round whose findings are all of these is **not** another wording pass — make the artifact
machine-produced (paste the command's output) and give the rule one home, or the same class returns.
