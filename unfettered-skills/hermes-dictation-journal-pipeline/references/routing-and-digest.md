# Routing and digest

## Classification contract

One model call per day, strict JSON, no prose and no code fences. Request exactly these keys and
state the rules next to them — an under-specified schema gets inventive output.

```
life            [#] entries about daily life, chronology, mood, reflection. Keep the meaning;
                    light typo/grammar repair is fine; merge restatements of one event.
work            [#] entries about the operator's job: projects, meetings, people, technical
                    decisions. One sentence each; name the project or person when stated.
tasks_personal  [#] one executable action each, verb-first.
tasks_work      [#] one executable action each.
links           [#] URLs exactly as spoken/written.
ideas           [#] reusable ideas worth keeping (not actions).
notes           ""  one sentence about uncertainty in the transcript, else empty.
```

Rules to include verbatim in the prompt:

- when unsure which bucket, put it in `life`;
- reorganize only what was said — never invent;
- prefer fewer, higher-quality items;
- empty array for an empty bucket.

Parse defensively: strip code fences if present, then take the first `{` to the last `}`. A missing
key must behave like an empty bucket, not a crash.

## Digest layout

Render the buckets in a fixed order, with bold labels (they are labels, not headings, so they do not
interfere with the section's heading structure) and an explicit empty marker:

```
**Life**          <-- one bullet per entry, or a single "—" when empty
**Tasks**         <-- checkbox bullets, each carrying the inbox tag
**Work** (→ work chronology)
**Links** (→ link intake)
**Ideas** (candidates only, never notes)
> Doubts: <notes value, only when non-empty>
```

Keep the label language consistent with the vault's own language; the labels are operator-facing
config, not part of the protocol.

## Routing targets

| Bucket | Destination | Mechanism |
|---|---|---|
| life | daily note, machine-owned section | digest rendered above the verbatim |
| tasks_personal | daily note, same section | `- [ ] … <inbox-tag>`; the vault's task views pick it up |
| work, tasks_work | work chronology note for that ISO week | marker-delimited block (below) |
| links | the vault's link-intake tool | one capture call per URL; a non-zero exit is reported, not fatal |
| ideas | digest only | **candidate list** — never auto-create a note |

Why personal tasks stay in the daily note: the vault's attention system is tag-driven, so a task in
the daily note costs no extra file and lands in the operator's inbox view. Why work items go to the
weekly chronology: that file is already the work task-state owner, so a second task system does not
appear.

## Work-chronology marker block

```
<!-- BEGIN <TAG> <YYYY-MM-DD> -->
### <label> <YYYY-MM-DD>

- <work bullet>
- [ ] <work task>
<!-- END <TAG> <YYYY-MM-DD> -->
```

Upsert rules, all idempotent:

1. Block already present → replace it in place (regex over the marker pair, DOTALL).
2. File present, no block → insert before the trailing navigation line if one exists, else append.
3. File missing and there is work content → create it from the vault's own weekly template, fill
   the frontmatter from the ISO week (Monday as the anchor date), then insert the block.
4. No work content → remove a stale block for that date and otherwise write nothing.

After creating a week note, point the week index's "current week" entry at it, and only forward:
never move the pointer backwards when an older week is backfilled.

## Desensitization checklist when adapting this

Every value the vault itself decides — section heading, inbox tag, marker tag, bucket labels,
weekly template path, chronology directory — is operator configuration. The protocol keeps only the
*shape*: buckets, ordering, marker pattern, upsert rules, and the "candidates are never notes" rule.
