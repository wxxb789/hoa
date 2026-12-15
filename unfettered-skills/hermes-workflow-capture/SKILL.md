---
name: hermes-workflow-capture
description: Capture a workflow the owner just taught into a durable, publishable skill.
metadata:
  summary: "turn a taught workflow into a draft, confirm it, publish it, then track its use"
  summary_zh: "把 owner 教的一次性流程固化成草案→确认→发布→跟踪使用的 skill"
  kind: entry
---

# workflow-capture

## Trigger

The owner teaches a repeatable workflow and wants it remembered:

- `/teach <what>` (config alias -> this skill)
- "记住这个流程 / 教一次就记住 / 以后都这么做 / 以后按这个来"

A direct request to capture one workflow is authorization for the local draft
edits. It is **not** authorization to publish: publication needs the owner's
explicit `批准` on the confirmation card.

## Flow

1. **Extract** from the owner's message: kebab `slug` (<=40 chars), one-line
   `description`, `trigger`, ordered `steps`, the output/evidence contract, and
   1-2 examples. Provenance is `user-provided` unless distilled from material.
2. **Write the draft** (never straight into the live tree):
   `scripts/taught.py new <slug> --description "<one line>" --trigger "<when>"
   --steps - < body.md`
   -> `$HERMES_HOME/skills_draft/<slug>/SKILL.md` + `draft.json`.
3. **Confirm** in the thread: name / trigger / steps / target category /
   provenance. Ask `批准 / 改 / 弃`.
4. **Publish on 批准**:
   `scripts/taught.py approve <slug> --category <cat>`
   moves the draft to `$HERMES_HOME/skills/<cat>/<slug>/` and records the ledger.
   The harvest cron (`skill-harvest-unfettered.py`, <=6h) then sanitizes and lands
   it in the skills repo as a raw candidate; `hoa-sync.sh` publishes it. Report the
   host path and say publication is pending the next harvest tick.
5. **Wire the entry point** so the workflow is reachable without being remembered. A prompt the
   owner types is a config **alias** (`quick_commands.<name>.type: alias`, `.target: <slug>`); a
   command the owner runs is a config **exec** entry whose value is the absolute path of the script
   kept in this skill's `scripts/` (placement rule below). Prove it read-only, twice:
   `hermes config get quick_commands.<name>` echoes the value, and
   `skill-harvest-unfettered.py --dry-run --only <slug> --verbose` prints
   `landed 1 candidate(s): <harvest-name>`. The config edit itself is backup -> set -> diff.
6. **Track use**: after each workflow that succeeded because of this skill, run
   `scripts/taught.py use <slug> --evidence "<ref>"`. At 3 verified uses the ledger
   marks it `verified` (eligible for promotion review).
7. **弃**: `scripts/taught.py discard <slug>`.

## Rules

- Never publish without an explicit owner `批准`. A draft is inert: it is outside
  `$HERMES_HOME/skills/`, so neither the loader nor the harvest can see it.
- A draft must be desensitized: no secrets, home paths, private repo/project names
  or personal identifiers. The repo gate and the harvest screens park a candidate
  that carries them, and a parked candidate is a silent stall.
- One workflow per skill. Shared activation boundary and completion contract stay
  together; split only for independently activatable outcomes.
- A workflow whose text needs the Hermes runtime/config/cron is coupled: the
  landing zone renames it `hermes-<slug>`. Write it anyway; the rename is automatic.
- **An entry point's script lives with the skill, never in `$HERMES_HOME/scripts/`.** That tree is
  chezmoi-managed from a private source repo, so a script written there is unmanaged *and* is
  overwritten on the next `chezmoi apply` — while the config entry pointing at it survives and starts
  failing. Point the config value at `<skill_dir>/scripts/<name>`; if the skill moves, repoint it.

## State

- Drafts: `$HERMES_HOME/skills_draft/<slug>/`
- Ledger: `$HERMES_HOME/state/taught-skills.json`
- Script: `scripts/taught.py` (`new | list | show | approve | discard | use`)
