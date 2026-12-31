<!-- index: areas=software-development; targets=repo-only; summary="choosing a skill's source category: six functional categories, each with a membership test, placed by the description's first clause with a fixed tie-break order, no catch-all, blind re-classification after editing a test"; summary_zh="选择技能的源码分类：六个按功能划分的分类各有归属判据，按 description 首句归类并有固定的平手顺序，不设兜底类，改判据后须盲测复核" -->

# Skill categories

A standing constraint for placing a new skill, moving one, and editing the category set. Names are covered by
[skill-naming.md](skill-naming.md).

## Why the category matters

Each category is a plugin pack `hoa-<category>`. In a Claude Code install of that pack, the pack name is each
skill's namespace (`hoa-<category>:<skill>`), which the model sees in its skill listing for a visible skill and
on every invocation. A hidden skill (`disable-model-invocation: true`) stays out of the model's context until it
is invoked, and the pack description is what a person reads in `/plugin` when choosing packs. The category is
also a pi and Gemini install path and, when it holds a model-visible skill, an llms.txt section heading. A wrong
category therefore misdescribes a skill to the model and to the person installing it.

## The six categories

Listed in display order. Members are not listed here: the tree and the generated index hold them, and a second
copy would contaminate blind re-classification.

### `change-delivery`: Change Delivery

Its primary job moves one intended change along its path, whatever the change contains. Its know-how is that
path, not how the change's content should be built. That path covers: recording what the change is in a decision
document (a starting design doc, a spec, goal files); dispatching the change to an executor the agent does not
directly control and driving that executor (staged headless CLI runs, a live agent in a terminal pane, a human
operator on a host the agent cannot reach); keeping the current session or increment on course; revising a
rejected candidate of the change from numbered review; or merging and releasing it. Any stack, tool or host. Not
here: know-how about how a kind of code or machinery should be designed or built (repo-engineering), or the
verdict on work an executor returns (verification).

### `repo-engineering`: Repository Engineering

Its primary job is to design, write, build, test or restructure code or repository machinery correctly, and its
know-how is how that kind of thing should be built. That can be a particular stack or build step (.NET, a
static-site image pipeline), a repository mechanism (a vendored upstream tree, check scripts and their runner, a
scheduled sync job), or a general method for writing or restructuring code (module deepening and consolidation,
a test-first loop). Its deliverable is the code or machinery itself. Not here: know-how whose subject is what
makes a pass/fail verdict sound (gates, probes, rubrics), which is verification.

### `verification`: Verification & Diagnosis

Its deliverable is a judgment on a question fixed before the work starts, about something that already exists
and that this skill did not itself produce in the same run. The judgment is one of: pass/fail, accept or send
back, a score or classification (advisory or binding), or a diagnosis of why a named behaviour or metric
occurred. A skill also qualifies if it designs or calibrates the decision rule of an instrument that renders
such judgments (a gate, probe or rubric). A check a skill runs on its own act does not count. Not here: subjects
that are the agent's own equipment (agent-equipment), and open questions about past practice
(practice-reflection).

### `research-writing`: Research & Writing

Its deliverable is source material or reader-facing text, and its know-how is about content: what sources say,
where they came from, and how text reads. It searches for sourced answers, extracts or structures a document
corpus into records, merges research runs with their provenance, or drafts, revises or assembles text against
its sources, audience or count rules. Not here: a verdict on a text (verification), or a document whose value is
the decision it records, such as a design doc, spec or goal file (change-delivery).

### `practice-reflection`: Practice Reflection

Its primary job answers an open question about how work has been done: what to stop, what to change or codify,
and what the owner does not know. It answers from the accumulated record of completed work: past agent sessions,
memory stores, PR and commit history across repos, or a repository's accumulated practices. It reports and
applies nothing. Its subject is never the current session or the change in progress (steering those is
change-delivery), and its question is never fixed in advance (that is verification).

### `agent-equipment`: Skills & Agent Equipment

Its subject is the agent's own equipment, which it creates, changes, ports, curates or judges: a skill package,
the installed or offered skill set, the agent's standing instructions, persona and permissions, or coding-CLI
runtime settings (model, effort, compaction, approval). Not here: mining past records for rules to propose
(practice-reflection). Once the owner approves such a rule, the edit itself lands here.

## Placing a skill

Apply all six tests to the first clause of the skill's description; exactly one should pass. When the
description is ambiguous, the deliverable stated in the body decides. A residual tie takes the first match in
the decision order: practice-reflection, agent-equipment, verification, repo-engineering, change-delivery,
research-writing. Among the last three the deliverable should already have decided (code or machinery, a
change's path, source material or text), so a tie there means some wording needs a fix.

Fix the test when the description states the body's job accurately, and the description when it misstates that
job.

These are not criteria: visibility, invocation mode, `kind` (`entry`, `mechanism`, `controller`), stack or tool,
lifecycle mode. A secondary mode ("or audit", "and verify") never moves a skill. Routes, "Not for" clauses and
lifecycle-mode tables are not placement evidence. A check a skill runs on its own act does not make it
verification.

A naming prefix is not a category: `hoa-` spans agent-equipment and practice-reflection, and `gdd-` spans
change-delivery and repo-engineering.

Declared dependencies and `../<skill>/` Read links stay within one category.

There is no catch-all. A new skill that fails every test, or passes two and gets an order-decided answer that
contradicts its first clause, stops for an owner ruling or a wording fix.

## Keeping the set healthy

- Keep 4 to 8 categories. A category with fewer than 3 members needs a recorded reason.
- Split diagnostics out of verification only when it exceeds 14 members, or when a new diagnosis
  skill's description does not route against the verdict skills.
- After editing any membership test, re-run blind classification: 3 readers, each given only the
  tests, the pack descriptions and each skill's name and description. Accept when every skill gets
  at least 2 of 3 intended votes and no tie among the last three categories of the decision order
  needs that order for 2 or more readers.

## Names, moves and packs

- A category name is kebab-case and reads correctly as `hoa-<name>`. It never equals an installed
  skill name or an external group label, is not a library verb of skill-naming.md rule 4, uses
  `engineering` only after a concrete object, and is a method brand only if every member uses it.
- A category move is not a rename: no `.harness/retired_skills.toml` entry, and `metadata.revision`
  changes only when the package is edited. Update runtime path references to the moved package.
- Display order, titles and pack descriptions live in `CATEGORY_SPECS` in
  `.harness/generate_manifests.py`. A pack description is at most 200 characters and names every
  member whose fit is not obvious.
- Renaming or splitting a pack appends to `PACK_RENAMES` in the same file; the Claude Code
  marketplace `renames` map is generated from it.
