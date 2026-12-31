<!-- index: areas=software-development; targets=repo-only; summary="choosing a skill's source category: six functional categories, each with a membership test, placed by the description's first sentence with a fixed tie-break order, no catch-all, blind re-classification after editing a test"; summary_zh="选择技能的源码分类：六个按功能划分的分类各有归属判据，按 description 首句归类并有固定的平手顺序，不设兜底类，改判据后须盲测复核" -->

# Skill categories

A standing constraint for placing a new skill, moving one, and editing the category set. Names are covered by
[skill-naming.md](skill-naming.md).

## Why the category matters

Each category is a plugin pack `hoa-<category>`. In a Claude Code install of that pack, the pack name is each
skill's namespace (`hoa-<category>:<skill>`), which the model sees in its skill listing for a visible skill
and on every invocation. A hidden skill (`disable-model-invocation: true`) stays out of the model's context
until it is invoked, and the pack description is what a person reads in `/plugin` when choosing packs. The
category is also a pi and Gemini install path and, when it holds a model-visible skill, an llms.txt section
heading. A wrong category therefore misdescribes a skill to the model and to the person installing it.

## The six categories

Listed in display order. Members are not listed here; the tree and the generated index hold them.
Each test is followed by examples that illustrate it and are not part of the test.

### `change-delivery`: Change Delivery

Its primary job moves one intended change along its path, whatever the change contains. Its know-how is that
path, not how the change's content should be built. That path covers: recording what the change is in a
decision document; dispatching the change to an executor the agent does not directly control and driving that
executor; keeping the current session or increment on course; revising a rejected candidate of the change from
review; or merging and releasing it. Any stack, tool or host. Not here: know-how about how a kind of code or
machinery should be designed or built (repo-engineering), or the verdict on work an executor returns
(verification).

*Examples:* a decision document can be a starting design doc, a spec or goal files. An executor can be staged
headless CLI runs, a live agent in a terminal pane, or a human operator on a host the agent cannot reach.

### `repo-engineering`: Repository Engineering

Its primary job is to design, write, build, test or restructure code or repository machinery correctly, and
its know-how is how that kind of thing should be built. That can be a particular stack or build step, a
repository mechanism, or a general method for writing or restructuring code. Its deliverable is the code or
machinery itself, including the gates it carries for itself. Not here: a skill whose main deliverable is a
gate, probe or rubric as such (verification).

*Examples:* a stack or build step can be .NET or a static-site image pipeline. A repository mechanism can be a
vendored upstream tree, check scripts and their runner, or a scheduled sync job. A general method can be
module deepening and consolidation, or a test-first loop.

### `verification`: Verification & Diagnosis

Its deliverable is a judgment on a question fixed before the work starts, about something that already exists
and that this skill did not itself produce in the same run. The judgment is one of: pass/fail, accept or send
back, a score or classification (advisory or binding), or a diagnosis of why a named behaviour or metric
occurred. A skill also qualifies when its main deliverable is the decision rule of an instrument that renders
such judgments (a gate, probe or rubric), designed or calibrated as such; a build, sync or vendoring pipeline
that carries its own gates stays in repo-engineering. Not here: subjects that are the agent's own equipment
(agent-equipment), and open questions about past practice (practice-reflection).

*Examples:* a controlled probe of an engineering claim, an audit of a report or a worker handoff, a benchmark
against a numeric threshold, a diagnosis of slow inference or a slow page, a secret-leak or SSH-access
investigation, or the tuning of a rubric.

### `research-writing`: Research & Writing

Its deliverable is source material or reader-facing text, and its know-how is about content: what sources say,
where they came from, and how text reads. Not here: a verdict on a text (verification), or a document whose
value is the decision it records (change-delivery).

*Examples:* it searches for sourced answers, extracts or structures a document corpus into records, merges
research runs with their provenance, or drafts, revises or assembles text against its sources, audience or
count rules. A document valued for the decision it records can be a design doc, spec or goal file.

### `practice-reflection`: Practice Reflection

Its primary job answers an open question about how work has been done: what to stop, what to change or codify,
and what the owner does not know. It answers from the accumulated record of completed work: past agent
sessions, memory stores, PR and commit history across repos, or a repository's accumulated practices. It
reports and applies nothing. Its subject is never the current session or the change in progress (steering
those is change-delivery), and its question is never fixed in advance (that is verification).

*Examples:* mining past sessions and memory for guardrails, a retro of engineering practice across repos, or a
review of one repository for work that should stop.

### `agent-equipment`: Skills & Agent Equipment

Its subject is the agent's own equipment, which it creates, changes, ports, curates or judges: a skill
package, the installed or offered skill set, the agent's standing instructions, persona and permissions, or
coding-CLI runtime settings (model, effort, compaction, approval). Not here: mining past records for rules to
propose (practice-reflection). A skill that applies an approved rule belongs here when the rule edits a skill
or the agent's standing instructions, and in repo-engineering when it edits a repository's code, lints or
tests.

*Examples:* porting a private skill into a shared repository, auditing the set of skills a session is offered,
rewriting standing instructions after a role change, or aligning settings across several coding CLIs.

## Placing a skill

Apply all six tests to the first sentence of the skill's description; exactly one should pass.
When it passes none or more than one, the deliverable stated in the body decides. A residual tie
takes the first match in the decision order: practice-reflection, agent-equipment, verification,
repo-engineering, change-delivery, research-writing. Among the last three the deliverable should
already have decided (code or machinery, a change's path, source material or text), so a tie
there means some wording needs a fix.

Fix the test when the description states the body's job accurately, and the description when it misstates that
job.

These are not criteria: visibility, invocation mode, `kind` (`entry`, `mechanism`, `controller`), stack or
tool, lifecycle mode. A secondary mode ("or audit", "and verify") never moves a skill. Routes, "Not for"
clauses and lifecycle-mode tables are not placement evidence. A check a skill runs on its own act does not
make it verification.

A naming prefix is not a category: `hoa-` spans agent-equipment and practice-reflection.

Declared dependencies and `../<skill>/` Read links stay within one category.

There is no catch-all. A new skill whose body passes no test, or whose order-decided answer
contradicts its first sentence, stops for an owner ruling or a wording fix.

## Keeping the set healthy

- Keep 4 to 8 categories. A category with fewer than 3 members needs a recorded reason.
- Split diagnostics out of verification only when it exceeds 14 members, or when a new diagnosis
  skill's description does not route against the verdict skills.
- After editing any membership test, re-run blind classification in two arms of 3 readers each.
  Every reader gets each skill's name, description and index summary, plus the placement
  procedure and decision order. The strict arm gets the tests without their examples and no pack
  descriptions; the full arm also gets the examples and the pack descriptions. Report the arms
  separately. Accept when, in each arm, every skill gets at least 2 of 3 intended votes and no
  vote contradicts the decision order for the tie its reader reports. List every skill for which
  2 or more readers needed the order; such a tie among the last three categories means some
  wording needs a fix.
- Known gap: know-how for operating hosts and services (hardening, upgrades, backups) passes no
  test today. Such a skill stops for an owner ruling, which decides whether to widen
  repo-engineering or add a category.

## Names, moves and packs

- A category name is kebab-case and reads correctly as `hoa-<name>`. It never equals an installed
  skill name or an external group label, is not a library verb of skill-naming.md rule 4, uses
  `engineering` only after a concrete object, and is a method brand only if every member uses it.
- A category move is not a rename: no `.harness/retired_skills.toml` entry, and `metadata.revision`
  changes only when the package is edited. It does change the skill's pack and Claude Code
  namespace, so bump `project.version` and note the move in the CHANGELOG. Update runtime path
  references to the moved package.
- The category set lives in three places that must agree: `CATEGORIES` in
  `.harness/lib/skill_metadata.py`, `CATALOG_CATEGORIES` in `src/hoa_cli/personal/graph.py`, and
  `CATEGORY_SPECS` in `.harness/generate_manifests.py`, which also holds the display order, titles
  and pack descriptions. A pack description names every member whose fit is not obvious.
- Renaming or splitting a pack appends to `PACK_RENAMES` in the same file; the Claude Code
  marketplace `renames` map is generated from it.
